import logging
import os
from uuid import UUID, uuid4

from celery import Celery
from redis import Redis, RedisError
from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from .db import DEFAULT_CHECK_COMMAND, append_event, engine
from .states import JobState

logger = logging.getLogger(__name__)
broker_url = os.environ["REDIS_URL"]
app = Celery("branchvoice", broker=broker_url, include=("backend.cloud.agent_tasks",))
app.conf.update(
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1,
    task_ignore_result=True,
    broker_connection_retry_on_startup=True,
)
notifications = Redis.from_url(broker_url, socket_connect_timeout=2, socket_timeout=2)

# Explicitly ensure the Phase 4 agent execution task is registered on the default worker app.
from .agent_tasks import register_agent_task  # noqa: E402

register_agent_task(app, autoretry_for=(OperationalError,))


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
