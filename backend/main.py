from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Annotated
from urllib.parse import urlsplit
import json
import os

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

from . import agent_api, checks, pr_review, task_eval_api, tasks
from .drafts import draft
from .repository import Problem, Repository
from .storage import DEMO, ROOT, connect, initialize, saved_command, demo_command

LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1"}
DEFAULT_DEV_ORIGINS = (
    "http://127.0.0.1:5173",
    "http://localhost:5173",
    "http://[::1]:5173",
)


def _format_origin(scheme: str, hostname: str, port: int | None) -> str:
    host = f"[{hostname}]" if ":" in hostname else hostname
    return f"{scheme}://{host}:{port}" if port is not None else f"{scheme}://{host}"


def _configured_dev_origins() -> set[str]:
    raw = os.environ.get("BRANCHVOICE_DEV_ORIGINS")
    candidates = DEFAULT_DEV_ORIGINS if raw is None else tuple(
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
            parsed.scheme == "http"
            and parsed.hostname in LOOPBACK_HOSTS
            and parsed.path in ("", "/")
            and not parsed.query
            and not parsed.fragment
        ):
            allowed.add(_format_origin(parsed.scheme, parsed.hostname, port))
    return allowed


@asynccontextmanager
async def lifespan(app):
    initialize()
    tasks.initialize_tasks()
    agent_api.get_default_store().mark_restarted()
    # Single local worker; never replay an approval after a service restart.
    with connect() as db:
        db.execute("""UPDATE runs SET status='interrupted', finished_at=?, detail='Backend restarted.'
                      WHERE status IN ('preparing','running')""", (datetime.now(timezone.utc).isoformat(),))
    yield


app = FastAPI(title="BranchVoice", lifespan=lifespan, docs_url=None, redoc_url=None)
app.include_router(tasks.router)
app.include_router(task_eval_api.router)
app.include_router(agent_api.router)
app.include_router(pr_review.router)


@app.middleware("http")
async def local_only(request: Request, call_next):
    if request.url.hostname not in LOOPBACK_HOSTS:
        return JSONResponse({"detail": "Local requests only."}, status_code=403)
    own_origin = _format_origin("http", request.url.hostname, request.url.port)
    allowed_origins = {own_origin} | _configured_dev_origins()
    origin = request.headers.get("origin")
    if origin and origin not in allowed_origins:
        return JSONResponse({"detail": "Cross-origin requests are disabled."}, status_code=403)
    if request.headers.get("sec-fetch-site") == "cross-site":
        return JSONResponse({"detail": "Cross-site requests are disabled."}, status_code=403)
    if request.method == "POST":
        media_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        if media_type != "application/json":
            return JSONResponse({"detail": "Use a JSON request."}, status_code=415)
    response = await call_next(request)
    if request.url.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
    return response


@app.exception_handler(Problem)
async def problem_response(request, exc):
    return JSONResponse({"detail": str(exc)}, status_code=exc.status)


class RepoPath(BaseModel):
    model_config = ConfigDict(extra="forbid")
    path: str = Field(min_length=1, max_length=8192)


class Comparison(RepoPath):
    base: str | None = Field(default=None, max_length=512)
    include_working: bool = True


class CheckSetting(RepoPath):
    executable: str = Field(min_length=1, max_length=2048)
    args: list[Annotated[str, Field(max_length=8192)]] = Field(max_length=128)


class DraftRequest(Comparison):
    run_id: str | None = Field(default=None, max_length=64)


@app.get("/api/info")
def info():
    return {"demo_path": str(DEMO), "demo_ready": (DEMO / ".git").is_dir()}


@app.post("/api/repository")
def inspect_repo(body: Comparison):
    repo = Repository(body.path)
    state = repo.inspect(body.base, body.include_working)
    argv = saved_command(repo.root)
    return {**state, "argv": argv, "runner": checks.runner_for(repo.root, argv),
            "history": checks.history(repo.root), "demo_argv": demo_command() if repo.root == DEMO else None}


@app.post("/api/settings")
def save_setting(body: CheckSetting):
    repo = Repository(body.path)
    if not body.executable.strip() or any("\0" in x for x in [body.executable, *body.args]):
        raise Problem("Provide an executable and arguments without NUL characters.")
    with connect() as db:
        db.execute("""INSERT INTO settings(repo, executable, args) VALUES(?,?,?)
                      ON CONFLICT(repo) DO UPDATE SET executable=excluded.executable, args=excluded.args""",
                   (str(repo.root), body.executable, json.dumps(body.args)))
    return {"saved": True}


@app.post("/api/checks/preview")
def preview(body: RepoPath):
    return checks.preview(Repository(body.path))


@app.post("/api/checks/{run_id}/approve")
def approve(run_id: str):
    return checks.approve(run_id)


@app.post("/api/checks/{run_id}/cancel")
def cancel(run_id: str):
    with connect() as db:
        db.execute("UPDATE runs SET status='cancelled' WHERE id=? AND status='awaiting_approval'", (run_id,))
    return {"cancelled": True}


@app.get("/api/checks/{run_id}")
def output(run_id: str):
    return checks.present(checks.record(run_id), logs=True)


@app.get("/api/checks/{run_id}/logs/{stream}")
def raw_log(run_id: str, stream: str):
    if stream not in {"stdout", "stderr"}:
        raise Problem("Unknown output stream.", 404)
    row = checks.record(run_id)
    return Response(checks.log_bytes(row[stream]), media_type="application/octet-stream", headers={
        "Content-Disposition": f'attachment; filename="{row["id"]}.{stream}"',
        "X-Content-Type-Options": "nosniff",
    })


@app.post("/api/drafts")
def make_draft(body: DraftRequest):
    repo = Repository(body.path)
    state = repo.inspect(body.base, body.include_working)
    return draft(repo, state, body.run_id)


if (ROOT / "frontend/dist").is_dir():
    app.mount("/", StaticFiles(directory=ROOT / "frontend/dist", html=True), name="frontend")
