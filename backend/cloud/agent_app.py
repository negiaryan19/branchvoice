"""Dedicated FastAPI entrypoint for the Phase 4.2B PostgreSQL + Celery agent API service.

Unlike `backend/main.py` (which intentionally enforces loopback-only access for local desktop
mode), this entrypoint runs inside the Docker Compose `agent-api` service, uses PostgreSQL
as the authoritative store, and enforces strict owner-session auth and CSRF protections.
"""
from __future__ import annotations

import os
from contextlib import asynccontextmanager
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from .. import agent_api
from .agent_tasks import _validate_postgres_url

DEFAULT_ALLOWED_ORIGINS = (
    "http://127.0.0.1:8080",
    "http://localhost:8080",
    "http://[::1]:8080",
    "http://127.0.0.1:5173",
    "http://localhost:5173",
    "http://[::1]:5173",
)


def _format_origin(scheme: str, hostname: str, port: int | None) -> str:
    host = f"[{hostname}]" if ":" in hostname else hostname
    default_port = 443 if scheme == "https" else 80
    if port is None or port == default_port:
        return f"{scheme}://{host}"
    return f"{scheme}://{host}:{port}"


def _allowed_origins() -> set[str]:
    raw = os.getenv("BRANCHVOICE_ALLOWED_ORIGINS")
    candidates = DEFAULT_ALLOWED_ORIGINS if raw is None else tuple(
        item.strip() for item in raw.split(",") if item.strip()
    )
    allowed: set[str] = set()
    for item in candidates:
        try:
            parsed = urlsplit(item)
            port = parsed.port
        except ValueError:
            continue
        if (
            parsed.scheme in ("http", "https")
            and parsed.hostname
            and parsed.path in ("", "/")
            and not parsed.query
            and not parsed.fragment
        ):
            allowed.add(_format_origin(parsed.scheme, parsed.hostname, port))
    return allowed


def _normalize_origin_header(origin: str) -> str | None:
    try:
        parsed = urlsplit(origin.strip())
        port = parsed.port
    except ValueError:
        return None
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return None
    if parsed.path not in ("", "/") or parsed.query or parsed.fragment:
        return None
    return _format_origin(parsed.scheme, parsed.hostname, port)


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


@app.middleware("http")
async def security_and_csrf(request: Request, call_next):
    own_host = request.url.hostname or ""
    own_origin = _format_origin(request.url.scheme or "http", own_host, request.url.port) if own_host else ""
    allowed = ({own_origin} if own_origin else set()) | _allowed_origins()
    origin_raw = request.headers.get("origin")
    if origin_raw:
        normalized = _normalize_origin_header(origin_raw)
        if not normalized or normalized not in allowed:
            return JSONResponse({"detail": "Cross-origin requests are disabled."}, status_code=403)
    if request.headers.get("sec-fetch-site") == "cross-site":
        return JSONResponse({"detail": "Cross-site requests are disabled."}, status_code=403)
    if request.method in ("POST", "PUT", "PATCH", "DELETE"):
        media_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        if media_type != "application/json":
            return JSONResponse({"detail": "Use a JSON request."}, status_code=415)
    response = await call_next(request)
    if request.url.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    return response


app.include_router(agent_api.router)
