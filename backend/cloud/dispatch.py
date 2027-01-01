"""Transactional outbox dispatcher for legacy cloud jobs and Phase 4.2B agent runs.

Crucial invariant: NEVER hold a PostgreSQL transaction open while publishing to Redis.
If the dispatcher crashes after Redis publish and before recording `DELIVERED`, the
expired claim is safely republished and fenced idempotently by PostgreSQL run leases.
"""
from __future__ import annotations

import logging
import os
import signal
import socket
import threading
import time
import uuid

from kombu.exceptions import OperationalError as BrokerError
from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from .agent_tasks import dispatch_agent_run_celery
from .celery_app import execute_approved_job, plan_job
from .db import engine
from .logging_utils import log_event
from .postgres_agent_store import PostgresAgentStore

logger = logging.getLogger("branchvoice.cloud.dispatcher")

_AGENT_STORE: PostgresAgentStore | None = None
_AGENT_STORE_URL: str | None = None


def _get_agent_store() -> PostgresAgentStore | None:
    global _AGENT_STORE, _AGENT_STORE_URL
    db_url = os.getenv("DATABASE_URL", "").strip()
    lowered = db_url.casefold()
    if not (lowered.startswith("postgresql://") or lowered.startswith("postgresql+psycopg://")):
        return None
    if _AGENT_STORE is None or _AGENT_STORE_URL != db_url:
        old = _AGENT_STORE
        _AGENT_STORE = PostgresAgentStore(db_url, use_null_pool=True)
        _AGENT_STORE_URL = db_url
        if old is not None:
            old.dispose()
    return _AGENT_STORE


def _validate_outbox_identifiers(row: dict) -> tuple[str, str, str]:
    run_id = str(uuid.UUID(str(row["run_id"])))
    owner_id = str(uuid.UUID(str(row["owner_id"])))
    topic = str(row.get("topic") or "agent.execute_run")
    if topic not in ("agent.plan_and_run", "agent.execute_run"):
        raise ValueError(f"Unsupported outbox topic: {topic}")
    return run_id, owner_id, topic


def dispatch_one_agent_outbox(
    *,
    worker_id: str | None = None,
    store: PostgresAgentStore | None = None,
    publisher=None,
    lease_seconds: int = 30,
) -> bool:
    """Claim one committed agent_outbox intent, publish outside any DB tx, then finalize."""
    active_store = store or _get_agent_store()
    if active_store is None:
        return False
    wid = worker_id or f"dispatcher-{socket.gethostname()}-{os.getpid()}"
    intent = active_store.claim_next_outbox(wid, lease_seconds=lease_seconds)
    if intent is None:
        return False

    outbox_id = int(intent["id"])
    try:
        run_id, owner_id, topic = _validate_outbox_identifiers(intent)
        publish_fn = publisher or dispatch_agent_run_celery
        # Network publish happens strictly outside any open PostgreSQL transaction.
        sent = publish_fn(run_id, owner_id, topic=topic)
        if not sent:
            raise BrokerError("Celery agent task is unavailable.")
    except Exception as exc:
        outcome = active_store.fail_outbox_attempt(
            outbox_id, wid, f"{type(exc).__name__}: {exc}",
        )
        log_event(
            logger, logging.WARNING, "outbox_dispatch_failed",
            outbox_id=outbox_id, run_id=intent.get("run_id"), owner_id=intent.get("owner_id"),
            worker_id=wid, topic=intent.get("topic"), attempt=int(intent.get("attempts") or 1),
            outcome=outcome, error_type=type(exc).__name__, error=str(exc),
        )
        return True

    active_store.mark_outbox_published(outbox_id, wid)
    log_event(
        logger, logging.INFO, "outbox_dispatch_published",
        outbox_id=outbox_id, run_id=run_id, owner_id=owner_id, worker_id=wid,
        topic=topic, attempt=int(intent.get("attempts") or 1),
    )
    return True


def dispatch_one() -> bool:
    """Deliver one pending legacy job first, otherwise one committed agent_outbox intent."""
    with engine.begin() as conn:
        job_id = conn.scalar(text("""
            SELECT id FROM jobs WHERE dispatch_pending ORDER BY created_at
            LIMIT 1 FOR UPDATE SKIP LOCKED
        """))
        if job_id is not None:
            plan_job.apply_async(args=[str(job_id)], retry=False)
            conn.execute(text("UPDATE jobs SET dispatch_pending = false WHERE id = :id"), {"id": job_id})
            return True

        if os.environ.get("BRANCHVOICE_EXECUTION_MODE", "native") == "celery":
            job_id = conn.scalar(text("""
                SELECT id FROM jobs WHERE execution_dispatch_pending ORDER BY created_at
                LIMIT 1 FOR UPDATE SKIP LOCKED
            """))
            if job_id is not None:
                execute_approved_job.apply_async(args=[str(job_id)], retry=False)
                conn.execute(text("""
                    UPDATE jobs SET execution_dispatch_pending = false WHERE id = :id
                """), {"id": job_id})
                return True

    return dispatch_one_agent_outbox()


def run_dispatcher_loop() -> None:
    wid = os.getenv("BRANCHVOICE_DISPATCHER_ID", f"dispatcher-{socket.gethostname()}-{os.getpid()}")
    stop = threading.Event()

    def _handle_stop(_signum, _frame) -> None:
        stop.set()

    signal.signal(signal.SIGTERM, _handle_stop)
    signal.signal(signal.SIGINT, _handle_stop)

    poll_interval = max(0.05, float(os.getenv("BRANCHVOICE_DISPATCH_POLL_SECONDS", "0.1")))
    last_hb = 0.0
    log_event(logger, logging.INFO, "dispatcher_started", worker_id=wid)
    try:
        while not stop.is_set():
            now = time.monotonic()
            try:
                store = _get_agent_store()
                if store is not None and now - last_hb >= 10.0:
                    backlog = store.outbox_backlog_stats()
                    store.record_worker_heartbeat(
                        wid, "dispatcher", status="ONLINE", metadata=backlog,
                    )
                    last_hb = now
                did_work = dispatch_one()
                if not did_work:
                    stop.wait(poll_interval)
            except (OperationalError, BrokerError) as exc:
                log_event(
                    logger, logging.ERROR, "dispatcher_dependency_unavailable",
                    worker_id=wid, error_type=type(exc).__name__, error=str(exc),
                    retry_after_seconds=1.0,
                )
                stop.wait(1.0)
            except Exception as exc:
                log_event(
                    logger, logging.ERROR, "dispatcher_loop_error",
                    worker_id=wid, error_type=type(exc).__name__, error=str(exc),
                    retry_after_seconds=1.0,
                )
                stop.wait(1.0)
    finally:
        if _AGENT_STORE is not None:
            try:
                _AGENT_STORE.record_worker_heartbeat(wid, "dispatcher", status="DRAINING")
            except Exception:
                pass
            _AGENT_STORE.dispose()
        log_event(logger, logging.INFO, "dispatcher_stopped", worker_id=wid)


if __name__ == "__main__":
    level_name = os.getenv("LOG_LEVEL", "INFO").strip().upper()
    level = getattr(logging, level_name, logging.INFO)
    if not isinstance(level, int):
        level = logging.INFO
    logging.basicConfig(level=level)
    run_dispatcher_loop()
