"""Regression tests for cloud runtime Dockerfile imports and Compose environment merging."""

from __future__ import annotations

import ast
import json
import os
from pathlib import Path
import shutil
import subprocess

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
DOCKERFILE = REPO_ROOT / "backend" / "cloud" / "Dockerfile"
COMPOSE_FILE = REPO_ROOT / "docker-compose.yml"
DB_SERVICES = (
    "migrate",
    "cloud-api",
    "agent-api",
    "dispatcher",
    "supervisor",
    "worker",
    "cloud-test",
)


def _runtime_copied_paths() -> set[str]:
    copied: set[str] = set()
    in_runtime = False
    for raw_line in DOCKERFILE.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.upper().startswith("FROM "):
            if "AS runtime" in line:
                in_runtime = True
                continue
            if in_runtime:
                break
        if in_runtime and line.upper().startswith("COPY "):
            parts = line.split()
            if len(parts) >= 3:
                copied.add(parts[1].rstrip("/"))
    assert in_runtime, "Could not find runtime stage in backend/cloud/Dockerfile"
    return copied


def _imported_backend_modules(py_file: Path) -> set[str]:
    tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
    in_cloud = "cloud" in py_file.relative_to(REPO_ROOT / "backend").parts
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "backend":
                    modules.add("backend/__init__.py")
                elif alias.name.startswith("backend."):
                    parts = alias.name.split(".")
                    if parts[1] == "cloud":
                        modules.add("backend/cloud")
                    else:
                        modules.add(f"backend/{parts[1]}.py")
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0 and node.module:
                if node.module == "backend":
                    for alias in node.names:
                        candidate = REPO_ROOT / "backend" / f"{alias.name}.py"
                        pkg_dir = REPO_ROOT / "backend" / alias.name
                        if candidate.exists():
                            modules.add(f"backend/{alias.name}.py")
                        elif pkg_dir.is_dir():
                            modules.add(f"backend/{alias.name}")
                elif node.module.startswith("backend."):
                    parts = node.module.split(".")
                    if parts[1] == "cloud":
                        modules.add("backend/cloud")
                    else:
                        modules.add(f"backend/{parts[1]}.py")
            elif node.level == 2 and in_cloud:
                # Relative import from backend/cloud/*.py to backend/* (e.g. `from .. import agent_api`)
                if node.module:
                    top = node.module.split(".")[0]
                    modules.add(
                        f"backend/{top}.py" if (REPO_ROOT / "backend" / f"{top}.py").exists() else f"backend/{top}"
                    )
                else:
                    for alias in node.names:
                        candidate = REPO_ROOT / "backend" / f"{alias.name}.py"
                        modules.add(f"backend/{alias.name}.py" if candidate.exists() else f"backend/{alias.name}")
            elif node.level == 1 and not in_cloud and node.module:
                top = node.module.split(".")[0]
                modules.add(f"backend/{top}.py" if (REPO_ROOT / "backend" / f"{top}.py").exists() else f"backend/{top}")
    return modules


def test_dockerfile_runtime_stage_copies_all_imported_backend_modules() -> None:
    copied = _runtime_copied_paths()
    assert "backend/__init__.py" in copied
    assert "backend/sentinel.py" in copied

    queue: list[Path] = sorted((REPO_ROOT / "backend" / "cloud").glob("*.py"))
    queue.append(REPO_ROOT / "backend" / "agent_api.py")
    visited: set[Path] = set()
    missing: set[str] = set()

    while queue:
        current = queue.pop(0)
        if current in visited or not current.exists():
            continue
        visited.add(current)
        for rel_target in _imported_backend_modules(current):
            if rel_target not in copied and "backend" not in copied:
                missing.add(f"{current.relative_to(REPO_ROOT)} -> {rel_target}")
            elif rel_target.endswith(".py") and rel_target != "backend/__init__.py":
                next_file = REPO_ROOT / rel_target
                if next_file not in visited:
                    queue.append(next_file)

    assert not missing, f"Dockerfile runtime stage is missing imported backend modules: {sorted(missing)}"


def _compose_config(extra_env: dict[str, str]) -> dict:
    if shutil.which("docker") is None:
        pytest.skip("docker CLI is not installed")
    env = {
        k: v for k, v in os.environ.items() if not k.startswith(("DATABASE_URL", "POSTGRES_", "BRANCHVOICE_", "GROQ_"))
    }
    env.update(extra_env)
    proc = subprocess.run(
        [
            "docker",
            "compose",
            "--env-file",
            os.devnull,
            "--profile",
            "test",
            "-f",
            str(COMPOSE_FILE),
            "config",
            "--format",
            "json",
        ],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if proc.returncode != 0:
        pytest.fail(f"docker compose config failed: {proc.stderr or proc.stdout}")
    return json.loads(proc.stdout)


def test_compose_propagates_database_url_docker_and_cloud_env() -> None:
    override_url = "postgresql+psycopg://bv_user:p%40ss%3Aw%2Fd@pg.internal:5432/bv_db"
    config = _compose_config(
        {
            "DATABASE_URL_DOCKER": override_url,
            "POSTGRES_PASSWORD": "raw@password:with/chars",
            "BRANCHVOICE_AGENT_EXECUTION_MODE": "inline",
            "BRANCHVOICE_ALLOW_OPEN_OWNER_REGISTRATION": "true",
            "BRANCHVOICE_MAX_CONCURRENT_RUNS_PER_OWNER": "7",
            "BRANCHVOICE_AGENT_LEASE_SECONDS": "45",
            "BRANCHVOICE_DISPATCH_POLL_SECONDS": "0.25",
            "BRANCHVOICE_SUPERVISOR_INTERVAL_SECONDS": "9",
            "BRANCHVOICE_EXECUTION_MODE": "celery",
            "GROQ_API_KEY": "",
        }
    )
    services = config["services"]
    for name in DB_SERVICES:
        env = services[name]["environment"]
        assert env["DATABASE_URL"] == override_url, f"{name} dropped DATABASE_URL_DOCKER"
        assert env["REDIS_URL"] == "redis://redis:6379/0", f"{name} missing REDIS_URL"
        assert env["BRANCHVOICE_AGENT_EXECUTION_MODE"] == "inline", f"{name} dropped agent execution mode"
        assert env["BRANCHVOICE_ALLOW_OPEN_OWNER_REGISTRATION"] == "true", f"{name} dropped registration flag"
        assert str(env["BRANCHVOICE_MAX_CONCURRENT_RUNS_PER_OWNER"]) == "7", f"{name} dropped concurrency cap"
        assert str(env["BRANCHVOICE_AGENT_LEASE_SECONDS"]) == "45", f"{name} dropped lease seconds"
        assert env["BRANCHVOICE_CELERY_QUEUES"] == "celery,agent,recovery", f"{name} dropped queues"

    assert services["cloud-api"]["environment"]["GROQ_API_KEY"] == ""
    assert services["dispatcher"]["environment"]["BRANCHVOICE_EXECUTION_MODE"] == "celery"
    assert str(services["dispatcher"]["environment"]["BRANCHVOICE_DISPATCH_POLL_SECONDS"]) == "0.25"
    assert str(services["supervisor"]["environment"]["BRANCHVOICE_SUPERVISOR_INTERVAL_SECONDS"]) == "9"


def test_compose_fallback_database_url_is_consistent_across_services() -> None:
    config = _compose_config(
        {
            "POSTGRES_USER": "bvuser",
            "POSTGRES_PASSWORD": "bvpass",
            "POSTGRES_DB": "bvdb",
        }
    )
    expected_url = "postgresql+psycopg://bvuser:bvpass@postgres/bvdb"
    services = config["services"]
    for name in DB_SERVICES:
        assert services[name]["environment"]["DATABASE_URL"] == expected_url, f"{name} fallback DATABASE_URL mismatch"
