"""Dedicated FastAPI entrypoint for the Phase 4.2B PostgreSQL + Celery agent API service.

Unlike `backend/main.py` (which intentionally enforces loopback-only access for local desktop
mode), this entrypoint runs inside the Docker Compose `agent-api` service, uses PostgreSQL
as the authoritative store, and enforces strict owner-session auth on every route.
"""
from __future__ import annotations

import os
from contextlib import asynccontextmanager

from fastapi import FastAPI

from .. import agent_api
from .agent_tasks import _validate_postgres_url


@asynccontextmanager
async def lifespan(_app: FastAPI):
    # Fail closed: never allow the network-exposed cloud entrypoint to fall back to SQLite.
    _validate_postgres_url(os.getenv("DATABASE_URL", ""))
    store = agent_api.get_default_store()
    # Multi-process safe: never revoke live approvals or active worker leases on API restart.
    store.mark_restarted()
    yield
    if hasattr(store, "dispose"):
        store.dispose()


app = FastAPI(title="BranchVoice Agent Cloud API", lifespan=lifespan)
app.include_router(agent_api.router)
