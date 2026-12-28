"""Single-owner local task ledger. Only a separate approval request can close a task."""
import hashlib
import json
import os
import secrets
import time
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import FileResponse, JSONResponse
from pydantic import Field

from . import task_agent as agent
from .storage import ROOT, connect

router = APIRouter()

REQUEST_ID_PATTERN = r"^[A-Za-z0-9._:-]{8,128}$"
WORKSPACE_DIST = ROOT / "frontend" / "dist" / "workspace.html"
PR_DIST = ROOT / "frontend" / "dist" / "index.html"
LEGACY_UI = Path(__file__).with_name("task_ui.html")


def initialize_tasks():
    with connect() as db:
        db.executescript("""
        CREATE TABLE IF NOT EXISTS tasks (
            id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'open' CHECK(status IN ('open','completed')),
            version INTEGER NOT NULL DEFAULT 1
        );
        CREATE TABLE IF NOT EXISTS task_approvals (
            token TEXT PRIMARY KEY, task_id INTEGER NOT NULL, title TEXT NOT NULL,
            version INTEGER NOT NULL, expires INTEGER NOT NULL, source TEXT NOT NULL,
            decision TEXT
        );
        CREATE TABLE IF NOT EXISTS task_receipts (
            id INTEGER PRIMARY KEY AUTOINCREMENT, action TEXT NOT NULL,
            source TEXT NOT NULL, result TEXT NOT NULL, recorded INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS task_requests (
            request_id TEXT PRIMARY KEY, payload_hash TEXT NOT NULL,
            status TEXT NOT NULL CHECK(status IN ('pending','committed','abandoned')),
            status_code INTEGER, response_json TEXT,
            created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL
        );
        UPDATE task_approvals SET decision='restart' WHERE decision IS NULL;
        UPDATE task_requests SET status='abandoned', updated_at=strftime('%s','now')
            WHERE status='pending';
        """)


class Command(agent.Input):
    text: str = Field(min_length=1, max_length=500)
    source: Literal["text", "voice"] = "text"
    request_id: str | None = Field(default=None, pattern=REQUEST_ID_PATTERN)


class Decision(agent.Input):
    token: str = Field(min_length=32, max_length=100)
    decision: Literal["confirm", "cancel"]


def rows(db, status="all"):
    return [dict(r) for r in db.execute(
        "SELECT * FROM tasks WHERE ?='all' OR status=? ORDER BY id", (status, status))]


def active_pending(db, now: int | None = None):
    cutoff = int(time.time()) if now is None else now
    found = db.execute(
        """SELECT token, task_id, title, version, expires, source
           FROM task_approvals
           WHERE decision IS NULL AND expires > ?
           ORDER BY expires ASC""",
        (cutoff,),
    ).fetchall()
    return [
        {
            "token": r["token"],
            "expires": r["expires"],
            "source": r["source"],
            "task": {
                "id": r["task_id"],
                "title": r["title"],
                "status": "open",
                "version": r["version"],
            },
        }
        for r in found
    ]


def record(db, action, source, result):
    now = int(time.time())
    key = db.execute("INSERT INTO task_receipts(action,source,result,recorded) VALUES(?,?,?,?)",
                     (action, source, json.dumps(result, ensure_ascii=False), now)).lastrowid
    return {"receipt": {"id": key, "action": action, "source": source,
                        "result": result, "recorded": now}}


def verify(db, expected, action, source):
    row = db.execute("SELECT * FROM tasks WHERE id=?", (expected["id"],)).fetchone()
    if not row or dict(row) != expected:
        raise HTTPException(409, "Task verification failed. Changes rolled back.")
    return record(db, action, source, dict(row))


def _payload_hash(text: str, source: str, active_mode: str) -> str:
    encoded = json.dumps(
        {"text": text, "source": source, "mode": active_mode},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _finalize_request(db, request_id: str | None, status_code: int, body: dict):
    if request_id is None:
        return
    db.execute(
        """UPDATE task_requests
           SET status='committed', status_code=?, response_json=?, updated_at=?
           WHERE request_id=?""",
        (status_code, json.dumps(body, ensure_ascii=False), int(time.time()), request_id),
    )


def _serve_shell(path: Path):
    return FileResponse(path, headers={"X-Frame-Options": "DENY", "Cache-Control": "no-store"})


def _workspace_or_fallback():
    return _serve_shell(WORKSPACE_DIST if WORKSPACE_DIST.is_file() else LEGACY_UI)


@router.get("/tasks")
@router.get("/today")
@router.get("/approvals")
@router.get("/history")
@router.get("/settings")
@router.get("/eval")
def page():
    return _workspace_or_fallback()


@router.get("/tasks/lite")
def lite_page():
    return _serve_shell(LEGACY_UI)


@router.get("/pr")
def pr_page():
    if PR_DIST.is_file():
        return _serve_shell(PR_DIST)
    raise HTTPException(404, "Build frontend/ first to open the PR workspace.")


def _runtime_config():
    active_mode = agent.mode()
    key_present = bool(os.getenv("ANTHROPIC_API_KEY"))
    model = os.getenv("BRANCHVOICE_CLAUDE_MODEL", "claude-haiku-4-5")
    return {
        "mode": active_mode,
        "provider": "claude" if active_mode == "claude" else "local-rules",
        "model": model if active_mode == "claude" else None,
        "anthropic_key_configured": key_present,
        "cost_label": "₹0 · local rules" if active_mode == "rules" else f"API billed · {model}",
        "voice_mode": "browser-speech",
        "lite_url": "/tasks/lite",
        "pr_url": "/" if PR_DIST.is_file() else None,
    }


@router.get("/api/tasks")
def state():
    with connect() as db:
        db.execute("BEGIN")
        receipts = [{**r, "result": json.loads(r["result"])} for r in db.execute(
            "SELECT * FROM task_receipts ORDER BY id DESC LIMIT 20")]
        all_tasks = rows(db)
        pending = active_pending(db)
        total_receipts = db.execute("SELECT COUNT(*) FROM task_receipts").fetchone()[0]
        return {
            "mode": agent.mode(),
            "tasks": all_tasks,
            "receipts": receipts,
            "pending": pending,
            "total_receipts": total_receipts,
            "config": _runtime_config(),
        }


@router.get("/api/tasks/receipts")
def search_receipts(
    q: str = Query(default="", max_length=160),
    action: Literal["all", "created", "listed", "completed"] = "all",
    source: Literal["all", "text", "voice"] = "all",
    limit: int = Query(default=100, ge=1, le=200),
):
    clauses: list[str] = []
    params: list[object] = []
    if action != "all":
        clauses.append("action = ?")
        params.append(action)
    if source != "all":
        clauses.append("source = ?")
        params.append(source)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    with connect() as db:
        db.execute("BEGIN")
        raw = db.execute(
            f"SELECT * FROM task_receipts {where} ORDER BY id DESC LIMIT ?",
            (*params, limit),
        ).fetchall()
    needle = q.strip().casefold()
    results = []
    for row in raw:
        parsed = json.loads(row["result"])
        if needle:
            haystack = json.dumps(parsed, ensure_ascii=False).casefold()
            if needle not in haystack and needle not in str(row["id"]) and needle not in row["action"]:
                continue
        results.append({**row, "result": parsed})
    return {"receipts": results, "count": len(results)}


@router.post("/api/tasks/command")
def command(body: Command):
    active_mode = agent.mode()
    digest = _payload_hash(body.text, body.source, active_mode)
    if body.request_id is not None:
        now = int(time.time())
        with connect() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute(
                "SELECT * FROM task_requests WHERE request_id=?",
                (body.request_id,),
            ).fetchone()
            if existing is not None:
                if existing["payload_hash"] != digest:
                    raise HTTPException(
                        409,
                        "This request ID was already used with a different command.",
                    )
                if existing["status"] == "committed":
                    return JSONResponse(
                        json.loads(existing["response_json"]),
                        status_code=existing["status_code"],
                        headers={"X-BranchVoice-Idempotent-Replay": "1"},
                    )
                if existing["status"] == "abandoned":
                    raise HTTPException(
                        409,
                        "This request was interrupted before finishing. Check the task list before sending a new command.",
                    )
                raise HTTPException(
                    409,
                    "This command is already in progress. Wait a moment and check the task list.",
                )
            db.execute(
                """INSERT INTO task_requests(request_id, payload_hash, status, created_at, updated_at)
                   VALUES(?, ?, 'pending', ?, ?)""",
                (body.request_id, digest, now, now),
            )

    try:
        proposal = agent.propose(body.text)
    except HTTPException as exc:
        err_body = {"detail": exc.detail}
        with connect() as db:
            db.execute("BEGIN IMMEDIATE")
            _finalize_request(db, body.request_id, exc.status_code, err_body)
        return JSONResponse(err_body, status_code=exc.status_code)

    try:
        with connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if isinstance(proposal, agent.Create):
                key = db.execute("INSERT INTO tasks(title) VALUES(?)", (proposal.title,)).lastrowid
                payload = verify(
                    db,
                    dict(id=key, title=proposal.title, status="open", version=1),
                    "created",
                    body.source,
                )
                _finalize_request(db, body.request_id, 200, payload)
                return payload

            if isinstance(proposal, agent.ListTasks):
                matches = rows(db, proposal.status)
                payload = record(db, "listed", body.source, {"filter": proposal.status, "tasks": matches})
                _finalize_request(db, body.request_id, 200, payload)
                return payload

            if not isinstance(proposal, agent.Complete):
                err_body = {"detail": "Unsupported action."}
                _finalize_request(db, body.request_id, 422, err_body)
                return JSONResponse(err_body, status_code=422)

            if proposal.task_id is not None:
                candidates = [dict(r) for r in db.execute(
                    "SELECT * FROM tasks WHERE id=? AND status='open'",
                    (proposal.task_id,),
                ).fetchall()]
            else:
                candidates = [r for r in rows(db, "open")
                              if r["title"].casefold() == proposal.title.casefold()]

            if len(candidates) > 1:
                err_body = {
                    "detail": "Multiple open tasks match that title. Choose a specific task ID.",
                    "choices": candidates,
                }
                _finalize_request(db, body.request_id, 409, err_body)
                return JSONResponse(err_body, status_code=409)

            if len(candidates) == 0:
                err_body = {
                    "detail": "No unique open task found. Check the list and use a task ID.",
                }
                _finalize_request(db, body.request_id, 409, err_body)
                return JSONResponse(err_body, status_code=409)

            task = candidates[0]
            token, expires = secrets.token_urlsafe(32), int(time.time()) + 300
            db.execute("""INSERT INTO task_approvals(token,task_id,title,version,expires,source)
                          VALUES(?,?,?,?,?,?)""",
                       (token, task["id"], task["title"], task["version"], expires, body.source))
            payload = {"pending": {"task": task, "token": token, "expires": expires, "source": body.source}}
            _finalize_request(db, body.request_id, 200, payload)
            return payload
    except HTTPException as exc:
        err_body = {"detail": exc.detail}
        if body.request_id is not None:
            with connect() as db:
                db.execute("BEGIN IMMEDIATE")
                _finalize_request(db, body.request_id, exc.status_code, err_body)
        return JSONResponse(err_body, status_code=exc.status_code)


@router.post("/api/tasks/decision")
def decide(body: Decision):
    with connect() as db:
        db.execute("BEGIN IMMEDIATE")
        pin = db.execute("SELECT * FROM task_approvals WHERE token=? AND decision IS NULL",
                         (body.token,)).fetchone()
        if not pin or pin["expires"] <= int(time.time()):
            raise HTTPException(409, "Approval missing, expired or already used. Request a new one.")
        db.execute("UPDATE task_approvals SET decision=? WHERE token=?", (body.decision, body.token))
        if body.decision == "cancel":
            return {"cancelled": True}
        changed = db.execute("""UPDATE tasks SET status='completed', version=version+1
                                WHERE id=? AND title=? AND version=? AND status='open'""",
                             (pin["task_id"], pin["title"], pin["version"])).rowcount
        if changed == 1:
            return verify(db, dict(id=pin["task_id"], title=pin["title"], status="completed",
                                   version=pin["version"] + 1), "completed", pin["source"])
        db.execute("UPDATE task_approvals SET decision='stale' WHERE token=?", (body.token,))
    raise HTTPException(409, "This task changed. Review the current list and try again.")
