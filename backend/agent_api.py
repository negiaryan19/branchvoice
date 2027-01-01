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
from typing import Any, Literal

from anyio import to_thread
from fastapi import APIRouter, Cookie, Header, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from . import storage
from .cloud.agent_engine import AgentEngine
from .cloud.agent_store import AgentStore, AgentStoreError
from .cloud.agent_tasks import CloudAgentBackendUnavailableError
from .cloud.health import probe_cloud_dependencies
from .cloud.migrations_meta import EXPECTED_MIGRATION_LABEL

router = APIRouter()
SESSION_COOKIE = "bv_owner_session"
WORKSPACE_DIST = storage.ROOT / "frontend" / "dist" / "workspace.html"
LEGACY_UI = Path(__file__).with_name("task_ui.html")

_CACHE_KEY: str | None = None
_STORE: Any = None
_ENGINE: AgentEngine | None = None


def _is_postgres_url(value: str) -> bool:
    lowered = value.strip().casefold()
    return lowered.startswith("postgresql://") or lowered.startswith("postgresql+psycopg://")


def _backend_label(store: Any) -> str:
    return getattr(store, "backend_name", "local-durable-sqlite")


def _cookie_secure() -> bool:
    return os.getenv("BRANCHVOICE_COOKIE_SECURE", "").strip().lower() in ("1", "true", "yes")


def _set_session_cookie(response: Response, raw_token: str) -> None:
    response.set_cookie(
        SESSION_COOKIE,
        raw_token,
        httponly=True,
        samesite="strict",
        secure=_cookie_secure(),
        path="/",
        max_age=86400 * 7,
    )


def get_default_store():
    global _CACHE_KEY, _STORE, _ENGINE
    db_url = os.getenv("DATABASE_URL", "").strip()
    exec_mode = os.getenv("BRANCHVOICE_AGENT_EXECUTION_MODE", "inline").strip().casefold()
    require_pg = os.getenv("BRANCHVOICE_REQUIRE_POSTGRES", "").strip().lower() in ("1", "true", "yes")
    if _is_postgres_url(db_url):
        cache_key = f"pg:{db_url}"
        if _STORE is None or _CACHE_KEY != cache_key:
            from .cloud.postgres_agent_store import PostgresAgentStore

            # Construct replacement locally so a failed switch preserves the existing cache.
            new_store = PostgresAgentStore(db_url)
            new_engine = AgentEngine(new_store)
            old_store = _STORE
            _CACHE_KEY = cache_key
            _STORE = new_store
            _ENGINE = new_engine
            if old_store is not None and hasattr(old_store, "dispose"):
                old_store.dispose()
        return _STORE
    if db_url:
        raise CloudAgentBackendUnavailableError(
            "DATABASE_URL is set to a non-PostgreSQL scheme; refusing silent fallback to SQLite."
        )
    if exec_mode == "celery" or require_pg:
        raise CloudAgentBackendUnavailableError(
            "PostgreSQL DATABASE_URL is required in durable/celery mode; refusing fallback to SQLite."
        )
    db_path = storage.current_data() / "agent.sqlite3"
    cache_key = f"sqlite:{db_path}"
    if _STORE is None or _CACHE_KEY != cache_key:
        new_store = AgentStore(db_path)
        new_engine = AgentEngine(new_store)
        old_store = _STORE
        _CACHE_KEY = cache_key
        _STORE = new_store
        _ENGINE = new_engine
        if old_store is not None and hasattr(old_store, "dispose"):
            old_store.dispose()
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
    deadline_seconds: int | None = Field(default=None, ge=5, le=3600)
    max_attempts: int = Field(default=3, ge=1, le=10)
    idempotency_key: str | None = Field(default=None, min_length=8, max_length=128, pattern=r"^[A-Za-z0-9._:-]+$")
    conversation_id: str | None = Field(default=None, min_length=8, max_length=64)


class AgentApprovalDecision(StrictBody):
    token: str = Field(min_length=20, max_length=128)
    decision: Literal["APPROVED", "REJECTED"]
    idempotency_key: str | None = Field(default=None, min_length=8, max_length=128, pattern=r"^[A-Za-z0-9._:-]+$")


class CreateConversationRequest(StrictBody):
    title: str = Field(min_length=1, max_length=160)


class AppendMessageRequest(StrictBody):
    role: Literal["user", "assistant", "system", "tool"]
    content: str = Field(min_length=1, max_length=4000)
    run_id: str | None = Field(default=None, min_length=8, max_length=64)


class ReconcileRequest(StrictBody):
    intent_id: str = Field(min_length=8, max_length=64)
    provider_confirmed: bool
    provider_ref: str = Field(default="", max_length=128)


class RetryRunRequest(StrictBody):
    deadline_seconds: int | None = Field(default=None, ge=5, le=3600)


class CreateAgentTaskRequest(StrictBody):
    title: str = Field(min_length=1, max_length=160)


@router.get("/agent")
def agent_page():
    target = WORKSPACE_DIST if WORKSPACE_DIST.is_file() else LEGACY_UI
    if not target.is_file():
        return JSONResponse(
            {
                "detail": (
                    "Workspace UI assets are not bundled in this API runtime image. "
                    "Open the dedicated frontend service (e.g. http://127.0.0.1:8080/agent) "
                    "or build frontend/dist."
                )
            },
            status_code=503,
            headers={"Cache-Control": "no-store"},
        )
    return FileResponse(target, headers={"X-Frame-Options": "DENY", "Cache-Control": "no-store"})


def _is_async_celery_mode(store: Any) -> bool:
    return (
        _backend_label(store) == "postgres-durable"
        and os.getenv("BRANCHVOICE_AGENT_EXECUTION_MODE", "inline").strip().casefold() == "celery"
    )


@router.get("/api/agent/status")
def agent_status():
    engine = get_default_engine()
    deps = probe_cloud_dependencies()
    return {
        "backend": _backend_label(engine.store),
        "execution_mode": "celery" if _is_async_celery_mode(engine.store) else "inline",
        "postgres_migration": EXPECTED_MIGRATION_LABEL,
        "cloud_stack": deps["status"],
        "execution_ready": deps["execution_ready"],
        "cloud_reasons": deps["reasons"],
        "dependencies": deps,
        "anthropic_key_configured": deps["anthropic_key_configured"],
        "tools": engine.registry.list_public(),
    }


@router.get("/api/agent/health")
def agent_health():
    return probe_cloud_dependencies()


@router.get("/api/agent/ready")
def agent_ready(response: Response):
    deps = probe_cloud_dependencies()
    if not deps["execution_ready"]:
        response.status_code = 503
    return deps


@router.get("/api/agent/session")
def read_session(
    authorization: str | None = Header(default=None),
    bv_owner_session: str | None = Cookie(default=None),
):
    owner = _require_owner(authorization, bv_owner_session)
    store = get_default_store()
    return {"owner_id": owner["owner_id"], "username": owner["username"], "backend": _backend_label(store)}


@router.post("/api/agent/session")
def ensure_local_session(
    response: Response,
    authorization: str | None = Header(default=None),
    bv_owner_session: str | None = Cookie(default=None),
):
    store = get_default_store()
    bearer_supplied = bool(authorization and authorization.strip())
    raw_token = _extract_token(authorization, bv_owner_session)
    existing = store.authenticate_session(raw_token)
    if existing:
        if bearer_supplied and raw_token:
            _set_session_cookie(response, raw_token)
        return {"owner_id": existing["owner_id"], "username": existing["username"], "backend": _backend_label(store)}
    if bearer_supplied:
        raise HTTPException(401, "Invalid, expired, or revoked session token.")
    if (
        _backend_label(store) == "postgres-durable"
        and os.getenv("BRANCHVOICE_ALLOW_OPEN_OWNER_REGISTRATION", "").lower() != "true"
    ):
        raise HTTPException(403, "Anonymous local-owner session bootstrap is disabled in PostgreSQL mode.")
    owner_id, new_token = store.ensure_owner("local-owner")
    _set_session_cookie(response, new_token)
    return {"owner_id": owner_id, "username": "local-owner", "backend": _backend_label(store)}


@router.post("/api/agent/logout")
def logout_session(
    response: Response,
    authorization: str | None = Header(default=None),
    bv_owner_session: str | None = Cookie(default=None),
):
    store = get_default_store()
    raw_token = _extract_token(authorization, bv_owner_session)
    revoked = bool(store.revoke_session(raw_token)) if raw_token else False
    response.delete_cookie(
        SESSION_COOKIE,
        path="/",
        samesite="strict",
        httponly=True,
        secure=_cookie_secure(),
    )
    return {"logged_out": True, "revoked": revoked}


@router.post("/api/agent/owners")
def register_owner(body: CreateOwnerRequest):
    """Create an isolated owner principal. Disabled on PostgreSQL unless explicitly enabled."""
    store = get_default_store()
    if _backend_label(store) == "postgres-durable" and os.getenv("BRANCHVOICE_ALLOW_OPEN_OWNER_REGISTRATION", "").lower() != "true":
        raise HTTPException(403, "Open owner registration is disabled in PostgreSQL mode.")
    try:
        return store.create_owner(body.username)
    except AgentStoreError as exc:
        raise _map_error(exc) from exc


@router.get("/api/agent/conversations")
def list_conversations(
    authorization: str | None = Header(default=None),
    bv_owner_session: str | None = Cookie(default=None),
):
    owner = _require_owner(authorization, bv_owner_session)
    store = get_default_store()
    if not hasattr(store, "list_conversations"):
        raise HTTPException(501, "Conversation persistence requires PostgreSQL AgentStore.")
    return {"conversations": store.list_conversations(owner["owner_id"])}


@router.post("/api/agent/conversations")
def create_conversation(
    body: CreateConversationRequest,
    authorization: str | None = Header(default=None),
    bv_owner_session: str | None = Cookie(default=None),
):
    owner = _require_owner(authorization, bv_owner_session)
    store = get_default_store()
    if not hasattr(store, "create_conversation"):
        raise HTTPException(501, "Conversation persistence requires PostgreSQL AgentStore.")
    try:
        return {"conversation": store.create_conversation(owner["owner_id"], body.title)}
    except AgentStoreError as exc:
        raise _map_error(exc) from exc


@router.get("/api/agent/conversations/{conversation_id}/messages")
def list_conversation_messages(
    conversation_id: str,
    after_id: int = Query(default=0, ge=0),
    limit: int = Query(default=200, ge=1, le=500),
    authorization: str | None = Header(default=None),
    bv_owner_session: str | None = Cookie(default=None),
):
    owner = _require_owner(authorization, bv_owner_session)
    store = get_default_store()
    if not hasattr(store, "list_messages"):
        raise HTTPException(501, "Conversation persistence requires PostgreSQL AgentStore.")
    try:
        messages = store.list_messages(owner["owner_id"], conversation_id, after_id=after_id, limit=limit)
        next_cursor = messages[-1]["id"] if len(messages) == limit else None
        return {"messages": messages, "next_cursor": next_cursor}
    except AgentStoreError as exc:
        raise _map_error(exc) from exc


@router.post("/api/agent/conversations/{conversation_id}/messages")
def append_conversation_message(
    conversation_id: str,
    body: AppendMessageRequest,
    authorization: str | None = Header(default=None),
    bv_owner_session: str | None = Cookie(default=None),
):
    owner = _require_owner(authorization, bv_owner_session)
    store = get_default_store()
    if not hasattr(store, "append_message"):
        raise HTTPException(501, "Conversation persistence requires PostgreSQL AgentStore.")
    try:
        return {"message": store.append_message(owner["owner_id"], conversation_id, body.role, body.content, run_id=body.run_id)}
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
    limit: int = Query(default=30, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    authorization: str | None = Header(default=None),
    bv_owner_session: str | None = Cookie(default=None),
):
    owner = _require_owner(authorization, bv_owner_session)
    store = get_default_store()
    if hasattr(store, "run_recovery_sweep"):
        return {"runs": store.list_runs(owner["owner_id"], limit=limit, offset=offset), "limit": limit, "offset": offset}
    return {"runs": store.list_runs(owner["owner_id"], limit=limit), "limit": limit, "offset": 0}


@router.get("/api/agent/approvals/pending")
def list_pending_approvals(
    limit: int = Query(default=50, ge=1, le=200),
    authorization: str | None = Header(default=None),
    bv_owner_session: str | None = Cookie(default=None),
):
    owner = _require_owner(authorization, bv_owner_session)
    store = get_default_store()
    if not hasattr(store, "list_pending_approvals"):
        raise HTTPException(501, "Pending approval listing requires PostgreSQL AgentStore.")
    return {"approvals": store.list_pending_approvals(owner["owner_id"], limit=limit)}


@router.get("/api/agent/outbox/failed")
def list_failed_outbox(
    limit: int = Query(default=50, ge=1, le=200),
    authorization: str | None = Header(default=None),
    bv_owner_session: str | None = Cookie(default=None),
):
    owner = _require_owner(authorization, bv_owner_session)
    store = get_default_store()
    if not hasattr(store, "list_failed_outbox"):
        raise HTTPException(501, "Outbox inspection requires PostgreSQL AgentStore.")
    return {"failed": store.list_failed_outbox(owner_id=owner["owner_id"], limit=limit)}


@router.post("/api/agent/runs")
def create_run(
    body: CreateRunRequest,
    response: Response,
    authorization: str | None = Header(default=None),
    bv_owner_session: str | None = Cookie(default=None),
):
    owner = _require_owner(authorization, bv_owner_session)
    engine = get_default_engine()
    enqueue_only = _is_async_celery_mode(engine.store)
    try:
        bundle = engine.submit_and_run(
            owner_id=owner["owner_id"],
            prompt=body.prompt,
            input_source=body.input_source,
            speech_provenance=body.speech_provenance,
            router_mode=body.router_mode,
            budget_cap_usd=body.budget_cap_usd,
            max_steps=body.max_steps,
            deadline_seconds=body.deadline_seconds,
            max_attempts=body.max_attempts,
            idempotency_key=body.idempotency_key,
            conversation_id=body.conversation_id,
            enqueue_only=enqueue_only,
        )
        if enqueue_only:
            response.status_code = 202
        return bundle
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


@router.get("/api/agent/runs/{run_id}/checkpoints")
def get_run_checkpoints(
    run_id: str,
    authorization: str | None = Header(default=None),
    bv_owner_session: str | None = Cookie(default=None),
):
    owner = _require_owner(authorization, bv_owner_session)
    store = get_default_store()
    try:
        if hasattr(store, "list_checkpoints"):
            return {"checkpoints": store.list_checkpoints(owner["owner_id"], run_id)}
        return {"checkpoints": store.get_run_bundle(owner["owner_id"], run_id).get("checkpoints", [])}
    except AgentStoreError as exc:
        raise _map_error(exc) from exc


@router.get("/api/agent/runs/{run_id}/receipts")
def get_run_receipts(
    run_id: str,
    authorization: str | None = Header(default=None),
    bv_owner_session: str | None = Cookie(default=None),
):
    owner = _require_owner(authorization, bv_owner_session)
    store = get_default_store()
    try:
        if hasattr(store, "list_receipts"):
            return {"receipts": store.list_receipts(owner["owner_id"], run_id)}
        return {"receipts": store.get_run_bundle(owner["owner_id"], run_id).get("receipts", [])}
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
    engine = get_default_engine()
    try:
        return engine.decide_approval(
            owner["owner_id"],
            run_id,
            body.token,
            body.decision,
            idempotency_key=body.idempotency_key,
            enqueue_continuation=_is_async_celery_mode(engine.store),
        )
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
    engine = get_default_engine()
    try:
        return engine.resume_run(
            owner["owner_id"], run_id, enqueue_continuation=_is_async_celery_mode(engine.store)
        )
    except AgentStoreError as exc:
        raise _map_error(exc) from exc


@router.post("/api/agent/runs/{run_id}/retry")
def retry_run(
    run_id: str,
    response: Response,
    body: RetryRunRequest | None = None,
    authorization: str | None = Header(default=None),
    bv_owner_session: str | None = Cookie(default=None),
):
    owner = _require_owner(authorization, bv_owner_session)
    engine = get_default_engine()
    enqueue = _is_async_celery_mode(engine.store)
    try:
        bundle = engine.retry_run(
            owner["owner_id"],
            run_id,
            enqueue_continuation=enqueue,
            deadline_seconds=body.deadline_seconds if body else None,
        )
        if enqueue:
            response.status_code = 202
        return bundle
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
    cursor: int | None = Query(default=None, ge=0),
    authorization: str | None = Header(default=None),
    bv_owner_session: str | None = Cookie(default=None),
):
    raw_token = _extract_token(authorization, bv_owner_session)
    owner = await to_thread.run_sync(_require_owner, authorization, bv_owner_session)
    store = get_default_store()
    try:
        initial_status = await to_thread.run_sync(
            lambda: store.get_run_status(owner["owner_id"], run_id)
            if hasattr(store, "get_run_status")
            else store.get_run_bundle(owner["owner_id"], run_id)["run"]["status"]
        )
    except AgentStoreError as exc:
        raise _map_error(exc) from exc
    if initial_status is None:
        raise HTTPException(404, "Run not found.")

    start_cursor = max(cursor or 0, last_event_id)

    async def gen():
        cur = start_cursor
        rolled_over = True
        for _ in range(45):
            if await request.is_disconnected():
                rolled_over = False
                break
            valid = await to_thread.run_sync(store.authenticate_session, raw_token)
            if not valid:
                rolled_over = False
                yield f"event: end\ndata: {json.dumps({'status': 'UNAUTHENTICATED'})}\n\n"
                break
            batch = await to_thread.run_sync(store.events_after, owner["owner_id"], run_id, cur)
            for ev in batch:
                cur = ev["event_id"]
                yield f"id: {cur}\nevent: agent\ndata: {json.dumps(ev)}\n\n"
            status = await to_thread.run_sync(
                lambda: store.get_run_status(owner["owner_id"], run_id)
                if hasattr(store, "get_run_status")
                else store.get_run_bundle(owner["owner_id"], run_id)["run"]["status"]
            )
            if status in ("VERIFIED", "FAILED", "CANCELLED", "TIMED_OUT") and not batch:
                rolled_over = False
                yield f"event: end\ndata: {json.dumps({'status': status})}\n\n"
                break
            if not batch:
                yield ": keep-alive\n\n"
                await asyncio.sleep(0.35)
            else:
                await asyncio.sleep(0.05)
        if rolled_over:
            yield f"event: rollover\ndata: {json.dumps({'cursor': cur})}\n\n"

    return StreamingResponse(
        gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
