"""Celery worker application for BranchVoice cloud jobs and durable agent execution.

PostgreSQL remains the authoritative execution database; Redis is transport + best-effort
wake-up notification only (`task_ignore_result=True`). Late acknowledgement improves
crash durability but does NOT imply exactly-once execution — lease tokens, state versions,
and idempotent checkpoints enforce safe recovery on redelivery.
"""
import logging
import os
import socket
import threading
import time
from uuid import UUID, uuid4

from celery import Celery, signals
from kombu import Queue
from redis import Redis, RedisError
from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from .db import DEFAULT_CHECK_COMMAND, append_event, engine
from .states import JobState

logger = logging.getLogger(__name__)


def _validate_redis_url(value: str) -> str:
    clean = value.strip()
    lowered = clean.casefold()
    if not (lowered.startswith("redis://") or lowered.startswith("rediss://")):
        raise ValueError("REDIS_URL must use redis:// or rediss:// scheme.")
    return clean


broker_url = _validate_redis_url(os.environ["REDIS_URL"])
WORKER_INSTANCE_ID = os.getenv(
    "BRANCHVOICE_WORKER_ID",
    f"celery-{socket.gethostname()}-{os.getpid()}",
)

# Reliability contract (visibility_timeout > task_time_limit > task_soft_time_limit > lease_seconds):
# - DEFAULT_LEASE_SECONDS = 30s (renewed every 10s by worker heartbeat thread)
# - task_soft_time_limit = 90s (raises SoftTimeLimitExceeded for clean persistence)
# - task_time_limit = 120s (hard SIGKILL ceiling for stuck worker processes)
# - visibility_timeout = 300s (prevents premature Redis redelivery during valid runs)
TASK_SOFT_TIME_LIMIT = 90
TASK_TIME_LIMIT = 120
REDIS_VISIBILITY_TIMEOUT = 300

app = Celery("branchvoice", broker=broker_url, include=("backend.cloud.agent_tasks",))
app.conf.update(
    # Security: forbid pickle deserialization across the broker.
    task_serializer="json",
    accept_content=["json"],
    result_serializer="json",
    # Durability & crash handling (at-least-once; fenced by PostgreSQL leases).
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1,
    task_ignore_result=True,
    worker_cancel_long_running_tasks_on_connection_loss=True,
    worker_max_tasks_per_child=200,
    # Broker resilience & bounded timeouts.
    broker_connection_retry_on_startup=True,
    broker_connection_max_retries=None,
    broker_transport_options={
        "visibility_timeout": REDIS_VISIBILITY_TIMEOUT,
        "socket_connect_timeout": 5,
        "socket_timeout": 5,
        "health_check_interval": 15,
    },
    # Explicit execution deadlines.
    task_soft_time_limit=TASK_SOFT_TIME_LIMIT,
    task_time_limit=TASK_TIME_LIMIT,
    # Explicit queue routing keeping legacy job tasks on default 'celery' queue.
    task_default_queue="celery",
    task_queues=(
        Queue("celery"),
        Queue("agent"),
        Queue("recovery"),
    ),
    task_routes={
        "branchvoice.agent.execute_run": {"queue": "agent"},
        "branchvoice.agent.recovery_sweep": {"queue": "recovery"},
    },
    # Infrastructure recovery timezone normalization.
    timezone="UTC",
    enable_utc=True,
)
notifications = Redis.from_url(broker_url, socket_connect_timeout=2, socket_timeout=2)

# Explicitly ensure Phase 4.2B agent & recovery tasks are registered on worker startup.
from .agent_tasks import (  # noqa: E402
    AGENT_RECOVERY_TASK_NAME,
    AGENT_TASK_NAME,
    dispose_worker_store,
    get_worker_store,
    register_agent_task,
    register_recovery_task,
    reset_worker_store_after_fork,
)

register_agent_task(app, autoretry_for=(OperationalError,))
register_recovery_task(app)

_HEARTBEAT_STOP = threading.Event()
_HEARTBEAT_THREAD: threading.Thread | None = None
_CONSUMED_QUEUES: list[str] = []


def _write_celery_heartbeat(status: str = "ONLINE") -> None:
    db_url = os.getenv("DATABASE_URL", "").strip()
    if not db_url:
        return
    try:
        store = get_worker_store()
        tasks = sorted(
            name for name in app.tasks.keys()
            if name in (AGENT_TASK_NAME, AGENT_RECOVERY_TASK_NAME) or not name.startswith("celery.")
        )
        queues = sorted(_CONSUMED_QUEUES) if _CONSUMED_QUEUES else sorted(
            q.strip() for q in os.getenv("BRANCHVOICE_CELERY_QUEUES", "celery,agent,recovery").split(",") if q.strip()
        )
        store.record_worker_heartbeat(
            WORKER_INSTANCE_ID,
            "celery",
            status=status,
            registered_tasks=tasks,
            metadata={"hostname": socket.gethostname(), "pid": os.getpid(), "queues": queues},
        )
    except Exception:
        logger.debug("Unable to write Celery worker heartbeat", exc_info=True)


@signals.worker_process_init.connect
def _on_worker_process_init(**_kwargs) -> None:
    # Replace inherited lock & clear engine handle without locking a possibly-held parent mutex.
    reset_worker_store_after_fork()


@signals.worker_ready.connect
def _on_worker_ready(sender=None, **_kwargs) -> None:
    global _HEARTBEAT_THREAD, _CONSUMED_QUEUES
    try:
        consumer = getattr(sender, "consumer", None)
        task_consumer = getattr(consumer, "task_consumer", None)
        raw_queues = getattr(task_consumer, "queues", None) or []
        _CONSUMED_QUEUES = [str(q.name) for q in raw_queues if getattr(q, "name", None)]
    except Exception:
        _CONSUMED_QUEUES = []
    _HEARTBEAT_STOP.clear()
    _write_celery_heartbeat("ONLINE")

    def _loop() -> None:
        while not _HEARTBEAT_STOP.wait(10.0):
            _write_celery_heartbeat("ONLINE")

    _HEARTBEAT_THREAD = threading.Thread(target=_loop, name="bv-celery-heartbeat", daemon=True)
    _HEARTBEAT_THREAD.start()


@signals.worker_shutting_down.connect
def _on_worker_shutting_down(**_kwargs) -> None:
    _HEARTBEAT_STOP.set()
    _write_celery_heartbeat("DRAINING")
    dispose_worker_store()


def advance(job_id, previous, following):
    with engine.begin() as conn:
        row = conn.execute(text("""
            UPDATE jobs SET status = :following WHERE id = :id AND status = :previous
            RETURNING repo_context_json
        """), {"id": job_id, "previous": previous, "following": following}).first()
        if row is None:
            return
        payload = {}
        if following == JobState.AWAITING_APPROVAL:
            repo_ctx = row[0] or {}
            repo = str(repo_ctx.get("repo") or "").strip()
            branch = str(repo_ctx.get("branch") or "").strip()
            commit_sha = str(repo_ctx.get("commit_sha") or "").strip()
            command = DEFAULT_CHECK_COMMAND

            step_id = conn.scalar(text("""
                INSERT INTO job_steps (job_id, step_index, tool_name, status, risk_level)
                VALUES (:id, 0, 'pytest', 'AWAITING_APPROVAL', 'WRITE')
                ON CONFLICT (job_id, step_index) DO NOTHING
                RETURNING id
            """), {"id": job_id})
            if step_id is None:
                step_id = conn.scalar(text("""
                    SELECT id FROM job_steps WHERE job_id = :id AND step_index = 0
                """), {"id": job_id})

            conn.execute(text("""
                INSERT INTO approvals (id, job_id, step_id, repo, branch, commit_sha, command, decision)
                VALUES (:approval_id, :job_id, :step_id, :repo, :branch, :commit_sha, :command, 'PENDING')
                ON CONFLICT (step_id) DO NOTHING
            """), {
                "approval_id": uuid4(),
                "job_id": job_id,
                "step_id": step_id,
                "repo": repo,
                "branch": branch,
                "commit_sha": commit_sha,
                "command": command,
            })
            payload = {"command": command, "commit_sha": commit_sha}
        append_event(conn, job_id, following, payload)
    try:
        notifications.publish(f"job:{job_id}", following)
    except RedisError:
        logger.warning("Event committed for %s; subscribers will catch up from PostgreSQL", job_id)


@app.task(autoretry_for=(OperationalError,), retry_backoff=True, max_retries=2)
def plan_job(job_id):
    job_id = UUID(job_id)
    advance(job_id, JobState.QUEUED, JobState.PLANNING)
    advance(job_id, JobState.PLANNING, JobState.AWAITING_APPROVAL)


@app.task(autoretry_for=(OperationalError,), retry_backoff=True, max_retries=2)
def execute_approved_job(job_id):
    from .execution import run_approved_execution

    job_id = UUID(job_id)
    result = run_approved_execution(job_id)
    if result is not None:
        try:
            notifications.publish(f"job:{job_id}", result["status"])
        except RedisError:
            logger.warning("Execution event committed for %s; subscribers will catch up from PostgreSQL", job_id)
