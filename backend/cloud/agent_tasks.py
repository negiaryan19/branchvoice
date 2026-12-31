"""Celery task registration and fail-closed contract for Phase 4 cloud agent runs.

The default Celery worker (`backend.cloud.celery_app:app`) explicitly registers
`branchvoice.agent.execute_run` on startup via `register_agent_task()`.

PostgreSQL `AgentStore` execution is intentionally NOT implemented in PR #15;
it is tracked for PR #16 and live multi-container Celery integration for PR #17.
Until PR #16 lands, executing this task fails closed with a typed
`CloudAgentBackendUnavailableError` rather than falling back to worker-local SQLite.
"""
from __future__ import annotations

import logging
import os
from typing import Any

logger = logging.getLogger(__name__)

AGENT_TASK_NAME = "branchvoice.agent.execute_run"
_CELERY_TASK: Any = None


class CloudAgentBackendUnavailableError(RuntimeError):
    """Raised when cloud Celery execution lacks a supported PostgreSQL AgentStore."""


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


def execute_agent_run_impl(target_run_id: str, target_owner_id: str) -> None:
    """Fail-closed entrypoint for Celery worker execution (PR #16 provides Postgres store)."""
    _validate_postgres_url(os.getenv("DATABASE_URL", ""))
    raise CloudAgentBackendUnavailableError(
        f"PostgreSQL AgentStore adapter for run {target_run_id} (owner {target_owner_id}) "
        "is not yet implemented; tracked for PR #16 (Postgres store) and PR #17 (Celery E2E)."
    )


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
    )
    registered = decorator(execute_agent_run_impl)
    _CELERY_TASK = registered
    return registered


def is_agent_task_registered(celery_app: Any | None = None) -> bool:
    if celery_app is not None:
        return AGENT_TASK_NAME in getattr(celery_app, "tasks", {})
    return _CELERY_TASK is not None


try:
    from sqlalchemy.exc import OperationalError as _SQLAlchemyOperationalError

    from .celery_app import app as _default_app

    register_agent_task(_default_app, autoretry_for=(_SQLAlchemyOperationalError,))
except Exception:  # pragma: no cover - local SQLite mode without Celery/Redis/DATABASE_URL
    logger.debug("Celery cloud app unavailable; agent execution stays on local transactional outbox")


def dispatch_agent_run_celery(run_id: str, owner_id: str) -> bool:
    """Enqueue the registered task only when Celery + PostgreSQL DATABASE_URL are present.

    Returns False when Celery is unavailable or DATABASE_URL is empty so callers
    keep local-outbox recovery; raises on explicit non-PostgreSQL DATABASE_URL.
    """
    db_url = os.getenv("DATABASE_URL", "").strip()
    if _CELERY_TASK is None or not db_url:
        return False
    _validate_postgres_url(db_url)
    _CELERY_TASK.apply_async(args=[run_id, owner_id], retry=False)
    return True
