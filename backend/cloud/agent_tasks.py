"""PostgreSQL-backed Celery task execution for Phase 4.2B durable agent runs.

Every task carries only minimal execution identifiers (`run_id`, `owner_id`, `topic`) —
never prompts, credentials, or sensitive tool arguments. Workers fail closed when
`DATABASE_URL` is absent or non-PostgreSQL (refusing worker-local SQLite fallback).
"""
from __future__ import annotations

import logging
import os
import socket
import threading
import time
import uuid
from typing import Any

from .agent_store import DEFAULT_LEASE_SECONDS, AgentStoreError
from .logging_utils import log_event

logger = logging.getLogger("branchvoice.agent.worker")

AGENT_TASK_NAME = "branchvoice.agent.execute_run"
AGENT_RECOVERY_TASK_NAME = "branchvoice.agent.recovery_sweep"

_CELERY_TASK: Any = None
_RECOVERY_TASK: Any = None
_WORKER_STORE: Any = None
_WORKER_STORE_URL: str | None = None
_WORKER_STORE_LOCK = threading.Lock()


class CloudAgentBackendUnavailableError(RuntimeError):
    """Raised when cloud Celery execution lacks a valid PostgreSQL DATABASE_URL."""


def _validate_postgres_url(url_value: str) -> str:
    clean = url_value.strip()
    if not clean:
        raise CloudAgentBackendUnavailableError(
            "DATABASE_URL is not configured; refusing to fall back to worker-local SQLite."
        )
    lowered = clean.casefold()
    if not (lowered.startswith("postgresql://") or lowered.startswith("postgresql+psycopg://")):
        raise CloudAgentBackendUnavailableError(
            "DATABASE_URL must use PostgreSQL (postgresql:// or postgresql+psycopg://) "
            "for multi-worker Celery execution."
        )
    return clean


def _validate_uuid_arg(value: str, label: str) -> str:
    try:
        return str(uuid.UUID(str(value)))
    except (ValueError, TypeError, AttributeError) as exc:
        raise ValueError(f"Invalid {label} in queue message.") from exc


def get_worker_store() -> Any:
    """Return a process-local PostgresAgentStore using NullPool-safe lifecycle."""
    global _WORKER_STORE, _WORKER_STORE_URL
    db_url = _validate_postgres_url(os.getenv("DATABASE_URL", ""))
    with _WORKER_STORE_LOCK:
        if _WORKER_STORE is None or _WORKER_STORE_URL != db_url:
            from .postgres_agent_store import PostgresAgentStore

            old = _WORKER_STORE
            new_store = PostgresAgentStore(db_url, use_null_pool=True)
            _WORKER_STORE = new_store
            _WORKER_STORE_URL = db_url
            if old is not None:
                old.dispose()
        return _WORKER_STORE


def dispose_worker_store() -> None:
    global _WORKER_STORE, _WORKER_STORE_URL
    with _WORKER_STORE_LOCK:
        if _WORKER_STORE is not None:
            try:
                _WORKER_STORE.dispose()
            finally:
                _WORKER_STORE = None
                _WORKER_STORE_URL = None


def reset_worker_store_after_fork() -> None:
    """Safely reinitialize store lock/state in forked prefork children without acquiring parent locks."""
    global _WORKER_STORE, _WORKER_STORE_URL, _WORKER_STORE_LOCK
    _WORKER_STORE_LOCK = threading.Lock()
    _WORKER_STORE = None
    _WORKER_STORE_URL = None


def _publish_agent_wakeup(run_id: str, status: str) -> None:
    raw_redis = os.getenv("REDIS_URL", "").strip()
    if not raw_redis:
        return
    try:
        from redis import Redis

        with Redis.from_url(raw_redis, socket_connect_timeout=1.5, socket_timeout=1.5) as client:
            client.publish(f"agent:{run_id}", status)
    except Exception:
        # PostgreSQL commit already succeeded; SSE subscribers catch up from agent_events.
        logger.debug("Best-effort Redis wake-up publish failed for run %s", run_id)


def _worker_id() -> str:
    return os.getenv("BRANCHVOICE_WORKER_ID", f"celery-{socket.gethostname()}-{os.getpid()}")


def execute_agent_run_impl(
    target_run_id: str,
    target_owner_id: str,
    topic: str = "agent.execute_run",
) -> dict[str, Any]:
    """Execute or resume a persisted PostgreSQL agent run under a renewable lease."""
    store = get_worker_store()
    run_id = _validate_uuid_arg(target_run_id, "run_id")
    owner_id = _validate_uuid_arg(target_owner_id, "owner_id")
    worker_id = _worker_id()

    from .agent_engine import AgentEngine

    engine = AgentEngine(store)
    lease_seconds = int(os.getenv("BRANCHVOICE_AGENT_LEASE_SECONDS", str(DEFAULT_LEASE_SECONDS)))
    lease_seconds = max(10, min(120, lease_seconds))
    renew_interval = max(2.0, lease_seconds / 3.0)

    stop_heartbeat = threading.Event()
    active_lease: dict[str, str | None] = {"token": None}
    hb_thread: threading.Thread | None = None

    def _on_lease(token: str) -> None:
        nonlocal hb_thread
        active_lease["token"] = token

        def _beat() -> None:
            while not stop_heartbeat.wait(renew_interval):
                tok = active_lease["token"]
                if not tok:
                    continue
                try:
                    ok = store.renew_run_lease(owner_id, run_id, tok, lease_seconds)
                    if not ok:
                        log_event(
                            logger, logging.WARNING, "agent_lease_renewal_lost",
                            run_id=run_id, owner_id=owner_id, worker_id=worker_id,
                        )
                        return
                except Exception:
                    logger.warning("Transient error renewing lease for run %s", run_id, exc_info=True)

        hb_thread = threading.Thread(target=_beat, name=f"bv-lease-{run_id[:8]}", daemon=True)
        hb_thread.start()

    started = time.monotonic()
    log_event(
        logger, logging.INFO, "agent_worker_received",
        run_id=run_id, owner_id=owner_id, worker_id=worker_id, topic=topic,
    )
    try:
        try:
            bundle = engine.execute_run(
                owner_id,
                run_id,
                worker_id=worker_id,
                lease_seconds=lease_seconds,
                on_lease_acquired=_on_lease,
            )
            status = bundle["run"]["status"]
            duration_ms = round((time.monotonic() - started) * 1000, 2)
            log_event(
                logger, logging.INFO, "agent_worker_finished",
                run_id=run_id, owner_id=owner_id, worker_id=worker_id,
                status=status, duration_ms=duration_ms,
            )
            _publish_agent_wakeup(run_id, status)
            return {"run_id": run_id, "status": status, "duration_ms": duration_ms}
        except AgentStoreError as exc:
            # Duplicate delivery, active lease held by another worker, or missing/cancelled run:
            # treat 404/409 as idempotent ack rather than blind Celery retry storm.
            if exc.status_code in (404, 409):
                log_event(
                    logger, logging.INFO, "agent_worker_skipped",
                    run_id=run_id, owner_id=owner_id, worker_id=worker_id,
                    status_code=exc.status_code, reason=exc.detail,
                )
                return {"run_id": run_id, "status": "SKIPPED", "reason": exc.detail}
            raise
        except BaseException as exc:
            is_soft_timeout = exc.__class__.__name__ == "SoftTimeLimitExceeded"
            tok = active_lease["token"]
            if is_soft_timeout:
                log_event(
                    logger, logging.ERROR, "agent_worker_soft_timeout",
                    run_id=run_id, owner_id=owner_id, worker_id=worker_id,
                )
                if tok:
                    store.schedule_retry_tx(
                        owner_id, run_id, "Worker soft time limit exceeded.",
                        lease_token=tok, classification="TIMEOUT", error_type="SoftTimeLimitExceeded",
                    )
                _publish_agent_wakeup(run_id, "RETRY_SCHEDULED")
                return {"run_id": run_id, "status": "SOFT_TIMEOUT"}
            if isinstance(exc, (TimeoutError, ConnectionError, OSError)) and tok:
                new_status = store.schedule_retry_tx(
                    owner_id, run_id, f"{type(exc).__name__}: {exc}",
                    lease_token=tok, classification="TRANSIENT", error_type=type(exc).__name__,
                )
                _publish_agent_wakeup(run_id, new_status)
                return {"run_id": run_id, "status": new_status}
            raise
    finally:
        stop_heartbeat.set()
        if hb_thread is not None:
            hb_thread.join(timeout=2.0)


def recovery_sweep_impl() -> dict[str, Any]:
    store = get_worker_store()
    summary = store.run_recovery_sweep()
    log_event(logger, logging.INFO, "agent_recovery_sweep", **summary)
    return summary


def register_agent_task(celery_app: Any, autoretry_for: tuple[type[BaseException], ...] = ()) -> Any:
    """Register `branchvoice.agent.execute_run` on the provided Celery app (idempotent)."""
    global _CELERY_TASK
    existing = getattr(celery_app, "tasks", {}).get(AGENT_TASK_NAME)
    if existing is not None:
        _CELERY_TASK = existing
        return existing

    decorator = celery_app.task(
        name=AGENT_TASK_NAME,
        autoretry_for=autoretry_for,
        retry_backoff=True,
        max_retries=2,
        serializer="json",
    )
    registered = decorator(execute_agent_run_impl)
    _CELERY_TASK = registered
    return registered


def register_recovery_task(celery_app: Any) -> Any:
    """Register `branchvoice.agent.recovery_sweep` on the provided Celery app (idempotent)."""
    global _RECOVERY_TASK
    existing = getattr(celery_app, "tasks", {}).get(AGENT_RECOVERY_TASK_NAME)
    if existing is not None:
        _RECOVERY_TASK = existing
        return existing

    decorator = celery_app.task(
        name=AGENT_RECOVERY_TASK_NAME,
        max_retries=0,
        serializer="json",
    )
    registered = decorator(recovery_sweep_impl)
    _RECOVERY_TASK = registered
    return registered


def is_agent_task_registered(celery_app: Any | None = None) -> bool:
    if celery_app is not None:
        return AGENT_TASK_NAME in getattr(celery_app, "tasks", {})
    return _CELERY_TASK is not None


try:
    from sqlalchemy.exc import OperationalError as _SQLAlchemyOperationalError

    from .celery_app import app as _default_app

    register_agent_task(_default_app, autoretry_for=(_SQLAlchemyOperationalError,))
    register_recovery_task(_default_app)
except Exception:  # pragma: no cover - local SQLite mode without Celery/Redis/DATABASE_URL
    logger.debug("Celery cloud app unavailable; agent execution stays on local transactional outbox")


def dispatch_agent_run_celery(run_id: str, owner_id: str, *, topic: str = "agent.execute_run") -> bool:
    """Enqueue minimal execution identifiers only when Celery + PostgreSQL are configured.

    Returns False when Celery is unavailable or DATABASE_URL is empty so callers
    keep local-outbox recovery; raises on explicit non-PostgreSQL DATABASE_URL.
    """
    db_url = os.getenv("DATABASE_URL", "").strip()
    if _CELERY_TASK is None or not db_url:
        return False
    _validate_postgres_url(db_url)
    clean_run_id = _validate_uuid_arg(run_id, "run_id")
    clean_owner_id = _validate_uuid_arg(owner_id, "owner_id")
    _CELERY_TASK.apply_async(
        args=[clean_run_id, clean_owner_id, topic],
        queue="agent",
        retry=False,
    )
    return True
