"""Whitelisted local tools behind the trusted Sentinel policy boundary."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Literal, Sequence

from . import checks
from .repository import Repository

SAFE_ENV = {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "LC_ALL": "C", "LANG": "C"}
APP_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._+()-]{0,99}$")


class LocalToolError(Exception):
    pass


@dataclass(frozen=True)
class FileOperation:
    kind: Literal["move", "trash"]
    source: str
    destination: str | None
    sha256: str
    size: int
    mtime_ns: int


@dataclass(frozen=True)
class OrganizationPlan:
    plan_id: str
    root: str
    operations: tuple[FileOperation, ...]

    def as_dict(self) -> dict:
        return {"plan_id": self.plan_id, "root": self.root, "operations": [asdict(item) for item in self.operations]}


def _binary(name: str) -> str:
    found = shutil.which(name, path=SAFE_ENV["PATH"])
    if not found:
        raise LocalToolError(f"Required macOS tool is unavailable: {name}")
    return found


def _run_fixed(argv: Sequence[str], timeout: int = 10) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            list(argv),
            env=SAFE_ENV,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise LocalToolError(f"Local tool failed: {exc}") from exc


def open_app(app_name: str) -> dict[str, str | int]:
    """Open an installed macOS application without a shell or inherited secrets."""
    if not APP_NAME.fullmatch(app_name.strip()):
        raise LocalToolError("Application name is invalid")
    result = _run_fixed([_binary("open"), "-a", app_name.strip()])
    if result.returncode:
        raise LocalToolError(result.stderr.strip() or "Application could not be opened")
    return {"app": app_name.strip(), "status": "opened", "exit_code": result.returncode}


def check_ports() -> dict[str, str | int]:
    """Return listening TCP sockets using one fixed read-only lsof invocation."""
    result = _run_fixed([_binary("lsof"), "-nP", "-iTCP", "-sTCP:LISTEN"])
    if result.returncode not in (0, 1):
        raise LocalToolError(result.stderr.strip() or "Listening ports could not be inspected")
    return {"output": result.stdout, "exit_code": result.returncode}


def git_inspect(path: str, base: str | None = None, include_working: bool = True) -> dict:
    """Use the existing read-only Repository implementation for Git inspection."""
    return Repository(path).inspect(base, include_working)


def preview_sandbox_check(path: str) -> dict:
    """Create the existing single-use isolated-run preview; execute nothing."""
    return checks.preview(Repository(path))


def run_sandbox_check(run_id: str) -> dict:
    """Consume an existing approved preview through the established isolated runner."""
    if not re.fullmatch(r"[0-9a-f]{32}", run_id):
        raise LocalToolError("Run id is invalid")
    return checks.approve(run_id)


def _inside(path: Path, root: Path) -> bool:
    return path == root or path.is_relative_to(root)


def _fingerprint(path: Path) -> tuple[str, int, int]:
    stat = path.stat(follow_symlinks=False)
    with path.open("rb") as reader:
        digest = hashlib.file_digest(reader, "sha256").hexdigest()
    return digest, stat.st_size, stat.st_mtime_ns


def _source(root: Path, value: str) -> Path:
    candidate = Path(value).expanduser()
    if not candidate.is_absolute():
        candidate = root / candidate
    if candidate.is_symlink():
        raise LocalToolError("Organization does not follow symbolic links")
    candidate = candidate.resolve(strict=True)
    if not _inside(candidate, root) or not candidate.is_file():
        raise LocalToolError("Organization supports regular files inside the selected root")
    return candidate


def _destination(root: Path, value: str) -> Path:
    candidate = Path(value).expanduser()
    if not candidate.is_absolute():
        candidate = root / candidate
    candidate = candidate.resolve(strict=False)
    if not _inside(candidate, root) or candidate == root or candidate.exists():
        raise LocalToolError("Destination must be a new path inside the selected root")
    if not _inside(candidate.parent.resolve(strict=True), root):
        raise LocalToolError("Destination parent escapes the selected root")
    return candidate


def plan_organize_files(root_value: str, requests: Sequence[dict[str, str]]) -> OrganizationPlan:
    """Create a content-bound dry-run plan. This function never changes a file."""
    root = Path(root_value).expanduser().resolve(strict=True)
    if not root.is_dir() or root.is_symlink():
        raise LocalToolError("Organization root must be a real directory")
    if not requests:
        raise LocalToolError("At least one file operation is required")

    operations: list[FileOperation] = []
    seen_sources: set[Path] = set()
    seen_destinations: set[Path] = set()
    for request in requests:
        kind = request.get("kind")
        if kind not in {"move", "trash"}:
            raise LocalToolError("Only move and recoverable trash operations are supported")
        source = _source(root, request.get("source", ""))
        if source in seen_sources:
            raise LocalToolError("A source file can appear only once")
        if source in seen_destinations:
            raise LocalToolError("A destination cannot also be a later source")
        seen_sources.add(source)
        destination: Path | None = None
        if kind == "move":
            destination_value = request.get("destination")
            if not destination_value:
                raise LocalToolError("Move operations require a destination")
            destination = _destination(root, destination_value)
            if destination in seen_destinations or destination in seen_sources:
                raise LocalToolError("Organization destinations must be unique")
            seen_destinations.add(destination)
        digest, size, mtime_ns = _fingerprint(source)
        operations.append(FileOperation(kind, str(source), str(destination) if destination else None, digest, size, mtime_ns))

    payload = {"root": str(root), "operations": [asdict(item) for item in operations]}
    plan_id = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return OrganizationPlan(plan_id, str(root), tuple(operations))


def _link_move(source: Path, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    linked = False
    try:
        os.link(source, destination, follow_symlinks=False)
        linked = True
        source.unlink()
    except Exception:
        if linked:
            try:
                destination.unlink()
            except FileNotFoundError:
                pass
        raise


def apply_organization_plan(plan: OrganizationPlan, approved_plan_id: str) -> dict:
    """Apply exactly one approved, unchanged plan; trash remains recoverable."""
    payload = {"root": plan.root, "operations": [asdict(item) for item in plan.operations]}
    computed_plan_id = hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    if approved_plan_id != computed_plan_id or plan.plan_id != computed_plan_id:
        raise LocalToolError("Approved plan does not match the dry-run preview")
    root = Path(plan.root).resolve(strict=True)
    prepared: list[tuple[Path, Path]] = []
    trash_root = root / ".branchvoice" / "trash" / plan.plan_id
    for item in plan.operations:
        source = _source(root, item.source)
        if _fingerprint(source) != (item.sha256, item.size, item.mtime_ns):
            raise LocalToolError("A source file changed after the dry-run preview")
        destination = Path(item.destination) if item.kind == "move" else trash_root / source.name
        destination = destination.resolve(strict=False)
        if not _inside(destination, root) or destination.exists():
            raise LocalToolError("An organization destination is no longer available")
        prepared.append((source, destination))

    completed: list[tuple[Path, Path]] = []
    try:
        for source, destination in prepared:
            _link_move(source, destination)
            completed.append((source, destination))
    except (OSError, LocalToolError) as exc:
        for source, destination in reversed(completed):
            try:
                _link_move(destination, source)
            except OSError:
                pass
        raise LocalToolError(f"Organization plan could not be applied: {exc}") from exc
    return {"plan_id": plan.plan_id, "status": "applied", "files": len(completed), "trash": str(trash_root)}
