"""Execute one claimed cloud approval through the existing isolated local runner."""
from __future__ import annotations

import shlex
import threading
from pathlib import Path
from uuid import UUID

from backend import checks
from backend.repository import Problem, Repository
from backend.storage import initialize, saved_command

from .db import claim_execution, finish_execution, record_execution_log

MAX_LOG_CHARS = 256 * 1024


def _bounded(value: str) -> str:
    if len(value) <= MAX_LOG_CHARS:
        return value
    return value[:MAX_LOG_CHARS] + "\n[BranchVoice truncated this stream]"


def execute_claimed_receipt(receipt: dict, allowed_roots: tuple[Path, ...] | None = None) -> dict:
    """Validate SHA and command, then reuse checks.preview/approve unchanged."""
    job_id = UUID(str(receipt["job_id"]))
    receipt_id = UUID(str(receipt["receipt_id"]))
    try:
        repo_path = Path(receipt["repo"])
        if not repo_path.is_absolute():
            raise Problem("Approved repository path is not absolute.", 409)
        repo_path = repo_path.expanduser().resolve(strict=False)
        if allowed_roots and not any(
            repo_path == root or repo_path.is_relative_to(root) for root in allowed_roots
        ):
            raise Problem("Approved repository is outside the native worker workspace roots.", 403)
        repo = Repository(str(repo_path))
        identity = repo.identity()
        if identity["commit"] != receipt["commit_sha"]:
            return finish_execution(
                job_id, receipt_id, "STALE",
                detail=f"HEAD moved from approved commit {receipt['commit_sha']} to {identity['commit']}.",
            )
        if identity["branch"] != receipt["branch"]:
            return finish_execution(
                job_id, receipt_id, "STALE",
                detail=f"Branch changed from {receipt['branch']} to {identity['branch']}.",
            )
        if identity["dirty"]:
            return finish_execution(
                job_id, receipt_id, "STALE",
                detail="Working tree is dirty; commit-pinned cloud execution requires a clean checkout.",
            )
        argv = shlex.split(receipt["command"], posix=True)
        initialize()
        if not argv or saved_command(repo.root) != argv:
            raise Problem("Approved command does not match the trusted saved check.", 409)
        preview = checks.preview(repo)
        if preview["commit_id"] != receipt["commit_sha"] or preview["argv"] != argv:
            raise Problem("Local runner preview does not match the cloud approval.", 409)
        streamed = {"stdout": 0, "stderr": 0}
        stream_lock = threading.Lock()

        def persist_chunk(stream: str, chunk: bytes) -> None:
            decoded = chunk.decode("utf-8", errors="backslashreplace")
            with stream_lock:
                remaining = MAX_LOG_CHARS - streamed[stream]
                if remaining <= 0:
                    return
                bounded = decoded[:remaining]
                streamed[stream] += len(bounded)
            if bounded:
                record_execution_log(job_id, receipt_id, stream, bounded)

        result = checks.approve(preview["id"], on_output=persist_chunk)
        if result["status"] != "completed":
            raise Problem(result.get("detail") or "Isolated runner did not complete.", 409)
        return finish_execution(
            job_id, receipt_id, "COMPLETED",
            runner=result["runner"], local_run_id=result["id"],
            exit_code=result["exit_code"], stdout=_bounded(result["stdout"]),
            stderr=_bounded(result["stderr"]), detail=result.get("detail", ""),
        )
    except (Problem, OSError, ValueError) as exc:
        return finish_execution(job_id, receipt_id, "FAILED", detail=str(exc))


def run_approved_execution(job_id: UUID) -> dict | None:
    receipt = claim_execution(job_id)
    if receipt is None:
        return None
    return execute_claimed_receipt(receipt)
