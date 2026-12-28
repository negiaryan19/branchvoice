"""Optional Celery task wrapper for Phase 4 durable agent runs.

Tasks are registered at module import time when Celery/Redis are installed so a
separate worker process recognizes `branchvoice.agent.execute_run` on startup.
The wrapper refuses to run unless a shared `DATABASE_URL` is configured, never
falling back to a worker-local SQLite file.
"""
from __future__ import annotations

import logging
import os

logger = logging.getLogger(__name__)

_CELERY_TASK = None

try:
    from sqlalchemy.exc import OperationalError

    from .celery_app import app as _celery_app

    @_celery_app.task(
        name="branchvoice.agent.execute_run",
        autoretry_for=(OperationalError,),
        retry_backoff=True,
        max_retries=2,
    )
    def execute_agent_run_task(target_run_id: str, target_owner_id: str) -> None:
        if not os.getenv("DATABASE_URL", "").strip():
            raise RuntimeError(
                "DATABASE_URL must point to the shared PostgreSQL database for Celery agent execution; "
                "refusing to use worker-local SQLite."
            )
        raise NotImplementedError(
            "PostgreSQL AgentStore adapter requires the Docker Postgres/Redis stack (blocked in local mode)."
        )

    _CELERY_TASK = execute_agent_run_task
except Exception:  # pragma: no cover - local mode without Celery/Redis
    logger.debug("Celery unavailable; agent runs stay on the local transactional outbox")


def dispatch_agent_run_celery(run_id: str, owner_id: str) -> bool:
    """Enqueue an already-registered agent run via Celery when shared DB + broker exist."""
    if _CELERY_TASK is None or not os.getenv("DATABASE_URL", "").strip():
        return False
    _CELERY_TASK.apply_async(args=[run_id, owner_id], retry=False)
    return True
