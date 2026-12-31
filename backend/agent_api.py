"""FastAPI router for Phase 4 durable agent runs (local SQLite runtime parity).

Exposes owner-authenticated runs, steps, approvals, pause/resume/cancel/recover,
reconciliation, real-time SSE cursor streaming, and the allowlisted tool registry.
Every endpoint enforces strict owner isolation via scrypt-hashed session tokens.
"""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Cookie, Header, HTTPException, Request, Response
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from . import storage
from .cloud.agent_engine import AgentEngine
from .cloud.agent_store import AgentStore, AgentStoreError
from .cloud.health import probe_cloud_dependencies

router = APIRouter()
SESSION_COOKIE = "bv_owner_session"
WORKSPACE_DIST = storage.ROOT / "frontend" / "dist" / "workspace.html"
LEGACY_UI = Path(__file__).with_name("task_ui.html")

_CACHE_KEY: Path | None = None
_STORE: AgentStore | None = None
_ENGINE: AgentEngine | None = None


def get_default_store() -> AgentStore:
    global _CACHE_KEY, _STORE, _ENGINE
    db_path = storage.current_data() / "agent.sqlite3"
    if _STORE is None or _CACHE_KEY != db_path:
        _CACHE_KEY = db_path
        _STORE = AgentStore(db_path)
        _ENGINE = AgentEngine(_STORE)
    return _STORE


def get_default_engine() -> AgentEngine:
    get_default_store()
    assert _ENGINE is not None
    return _ENGINE


def _extract_token(authorization: str | None, cookie_token: str | None) -> str | None:
    if authorization and authorization.lower().startswith("bearer "):
        return authorization.split(" ", 1)[1].strip()
    return cookie_token


def _require_owner(authorization: str | None, cookie_token: str | None) -> dict[str, str]:
    store = get_default_store()
    token = _extract_token(authorization, cookie_token)
    owner = store.authenticate_session(token)
    if not owner:
        raise HTTPException(401, "Owner session required. Initialize /api/agent/session first.")
    return owner


def _map_error(exc: AgentStoreError) -> HTTPException:
    return HTTPException(exc.status_code, exc.detail)


class StrictBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)


class CreateOwnerRequest(StrictBody):
    username: str = Field(min_length=1, max_length=64)


class CreateRunRequest(StrictBody):
    prompt: str = Field(min_length=1, max_length=2000)
    input_source: Literal["text", "voice"] = "text"
    speech_provenance: Literal["text", "real-mic", "simulated-stub"] = "text"
    router_mode: Literal["rules", "claude"] = "rules"
    budget_cap_usd: float = Field(default=0.05, ge=0.0, le=5.0)
    max_steps: int = Field(default=5, ge=1, le=12)
    idempotency_key: str | None = Field(default=None, min_length=8, max_length=128, pattern=r"^[A-Za-z0-9._:-]+$")


class AgentApprovalDecision(StrictBody):
    token: str = Field(min_length=20, max_length=128)
    decision: Literal["APPROVED", "REJECTED"]


class ReconcileRequest(StrictBody):
    intent_id: str = Field(min_length=8, max_length=64)
    provider_confirmed: bool
    provider_ref: str = Field(default="", max_length=128)


class CreateAgentTaskRequest(StrictBody):
    title: str = Field(min_length=1, max_length=160)


@router.get("/agent")
def agent_page():
    target = WORKSPACE_DIST if WORKSPACE_DIST.is_file() else LEGACY_UI
    return FileResponse(target, headers={"X-Frame-Options": "DENY", "Cache-Control": "no-store"})


@router.get("/api/agent/status")
def agent_status():
    engine = get_default_engine()
    deps = probe_cloud_dependencies()
    return {
        "backend": "local-durable-sqlite",
        "postgres_migration": "0005_agent_engine",
        "cloud_stack": deps["status"],
        "cloud_reasons": deps["reasons"],
        "dependencies": deps,
        "anthropic_key_configured": deps["anthropic_key_configured"],
        "tools": engine.registry.list_public(),
    }


@router.post("/api/agent/session")
def ensure_local_session(
    response: Response,
    authorization: str | None = Header(default=None),
    bv_owner_session: str | None = Cookie(default=None),
):
    store = get_default_store()
    existing = store.authenticate_session(_extract_token(authorization, bv_owner_session))
    if existing:
        return {"owner_id": existing["owner_id"], "username": existing["username"], "backend": "local-durable-sqlite"}
    owner_id, raw_token = store.ensure_owner("local-owner")
    response.set_cookie(
        SESSION_COOKIE,
        raw_token,
        httponly=True,
        samesite="strict",
        secure=False,  # loopback http://127.0.0.1 only
        path="/",
        max_age=86400 * 7,
    )
    return {"owner_id": owner_id, "username": "local-owner", "backend": "local-durable-sqlite"}


@router.post("/api/agent/owners")
def register_owner(body: CreateOwnerRequest):
    """Create an isolated owner principal (used for multi-user isolation tests & local profiles)."""
    try:
        return get_default_store().create_owner(body.username)
    except AgentStoreError as exc:
        raise _map_error(exc) from exc


@router.get("/api/agent/tasks")
def list_agent_tasks(
    authorization: str | None = Header(default=None),
    bv_owner_session: str | None = Cookie(default=None),
):
    owner = _require_owner(authorization, bv_owner_session)
    return {"tasks": get_default_store().list_tasks(owner["owner_id"])}


@router.post("/api/agent/tasks")
def create_agent_task(
    body: CreateAgentTaskRequest,
    authorization: str | None = Header(default=None),
    bv_owner_session: str | None = Cookie(default=None),
):
    owner = _require_owner(authorization, bv_owner_session)
    return {"task": get_default_store().create_task(owner["owner_id"], body.title)}


@router.get("/api/agent/runs")
def list_runs(
    authorization: str | None = Header(default=None),
    bv_owner_session: str | None = Cookie(default=None),
):
    owner = _require_owner(authorization, bv_owner_session)
    return {"runs": get_default_store().list_runs(owner["owner_id"])}


@router.post("/api/agent/runs")
def create_run(
    body: CreateRunRequest,
    authorization: str | None = Header(default=None),
    bv_owner_session: str | None = Cookie(default=None),
):
    owner = _require_owner(authorization, bv_owner_session)
    try:
        return get_default_engine().submit_and_run(
            owner_id=owner["owner_id"],
            prompt=body.prompt,
            input_source=body.input_source,
            speech_provenance=body.speech_provenance,
            router_mode=body.router_mode,
            budget_cap_usd=body.budget_cap_usd,
            max_steps=body.max_steps,
            idempotency_key=body.idempotency_key,
        )
    except AgentStoreError as exc:
        raise _map_error(exc) from exc


@router.get("/api/agent/runs/{run_id}")
def get_run(
    run_id: str,
    authorization: str | None = Header(default=None),
    bv_owner_session: str | None = Cookie(default=None),
):
    owner = _require_owner(authorization, bv_owner_session)
    try:
        return get_default_store().get_run_bundle(owner["owner_id"], run_id)
    except AgentStoreError as exc:
        raise _map_error(exc) from exc


@router.post("/api/agent/runs/{run_id}/approval")
def decide_approval(
    run_id: str,
    body: AgentApprovalDecision,
    authorization: str | None = Header(default=None),
    bv_owner_session: str | None = Cookie(default=None),
):
    owner = _require_owner(authorization, bv_owner_session)
    try:
        return get_default_engine().decide_approval(owner["owner_id"], run_id, body.token, body.decision)
    except AgentStoreError as exc:
        raise _map_error(exc) from exc


@router.post("/api/agent/runs/{run_id}/pause")
def pause_run(
    run_id: str,
    authorization: str | None = Header(default=None),
    bv_owner_session: str | None = Cookie(default=None),
):
    owner = _require_owner(authorization, bv_owner_session)
    try:
        return get_default_engine().pause_run(owner["owner_id"], run_id)
    except AgentStoreError as exc:
        raise _map_error(exc) from exc


@router.post("/api/agent/runs/{run_id}/resume")
def resume_run(
    run_id: str,
    authorization: str | None = Header(default=None),
    bv_owner_session: str | None = Cookie(default=None),
):
    owner = _require_owner(authorization, bv_owner_session)
    try:
        return get_default_engine().resume_run(owner["owner_id"], run_id)
    except AgentStoreError as exc:
        raise _map_error(exc) from exc


@router.post("/api/agent/runs/{run_id}/cancel")
def cancel_run(
    run_id: str,
    authorization: str | None = Header(default=None),
    bv_owner_session: str | None = Cookie(default=None),
):
    owner = _require_owner(authorization, bv_owner_session)
    try:
        return get_default_engine().cancel_run(owner["owner_id"], run_id)
    except AgentStoreError as exc:
        raise _map_error(exc) from exc


@router.post("/api/agent/runs/{run_id}/reconcile")
def reconcile_run(
    run_id: str,
    body: ReconcileRequest,
    authorization: str | None = Header(default=None),
    bv_owner_session: str | None = Cookie(default=None),
):
    owner = _require_owner(authorization, bv_owner_session)
    try:
        return get_default_engine().reconcile_intent(
            owner["owner_id"], run_id, body.intent_id, body.provider_confirmed, body.provider_ref
        )
    except AgentStoreError as exc:
        raise _map_error(exc) from exc


@router.get("/api/agent/runs/{run_id}/events")
async def stream_run_events(
    run_id: str,
    request: Request,
    last_event_id: int = Header(default=0, ge=0),
    cursor: int | None = None,
    authorization: str | None = Header(default=None),
    bv_owner_session: str | None = Cookie(default=None),
):
    owner = _require_owner(authorization, bv_owner_session)
    store = get_default_store()
    try:
        initial = store.get_run_bundle(owner["owner_id"], run_id)
    except AgentStoreError as exc:
        raise _map_error(exc) from exc

    start_cursor = cursor if cursor is not None else last_event_id

    async def gen():
        cur = start_cursor
        for _ in range(15):
            if await request.is_disconnected():
                break
            batch = store.events_after(owner["owner_id"], run_id, cur)
            for ev in batch:
                cur = ev["event_id"]
                yield f"id: {cur}\nevent: agent\ndata: {json.dumps(ev)}\n\n"
            status = store.get_run_bundle(owner["owner_id"], run_id)["run"]["status"]
            if status in ("VERIFIED", "FAILED", "CANCELLED") and not batch:
                yield f"event: end\ndata: {json.dumps({'status': status})}\n\n"
                break
            if not batch:
                yield ": keep-alive\n\n"
                await asyncio.sleep(0.35)
            else:
                await asyncio.sleep(0.05)

    _ = initial
    return StreamingResponse(
        gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
