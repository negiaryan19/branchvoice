"""Real, read-only local dependency health checks for Phase 4 cloud readiness.

Never prints or returns credentials, tokens, or connection URLs.
Never starts Docker or any external service. Bounded short timeouts only.
"""
from __future__ import annotations

import importlib.util
import os
from pathlib import Path
import socket
import subprocess
import threading
import time
from typing import Any
from urllib.parse import urlsplit


_MAX_OUTSTANDING_DNS = 4
_DNS_SEMAPHORE = threading.BoundedSemaphore(_MAX_OUTSTANDING_DNS)


def _resolve_with_deadline(host: str, port: int, deadline: float) -> list[tuple[Any, ...]] | None:
    """Run DNS resolution inside a bounded pool of daemon threads."""
    if not _DNS_SEMAPHORE.acquire(blocking=False):
        return None
    result: dict[str, Any] = {}

    def _lookup() -> None:
        try:
            result["infos"] = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        except OSError as exc:
            result["error"] = exc
        finally:
            _DNS_SEMAPHORE.release()

    thread = threading.Thread(target=_lookup, daemon=True)
    try:
        thread.start()
    except Exception:
        _DNS_SEMAPHORE.release()
        raise
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return None
    thread.join(timeout=remaining)
    if thread.is_alive():
        return None
    if "error" in result:
        raise result["error"]
    return result.get("infos") or []


def _tcp_probe(url_value: str, default_port: int, timeout: float = 0.75) -> tuple[bool, bool, str]:
    raw = url_value.strip()
    if not raw:
        return False, False, "not_configured"
    try:
        parsed = urlsplit(raw)
        host = parsed.hostname
        port = parsed.port or default_port
    except ValueError:
        return True, False, "invalid_url"
    if not host:
        return True, False, "invalid_url"
    deadline = time.monotonic() + timeout
    try:
        addrinfos = _resolve_with_deadline(host, port, deadline)
    except OSError as exc:
        return True, False, f"unreachable:{type(exc).__name__}"
    if addrinfos is None:
        return True, False, "unreachable:TimeoutError"
    if not addrinfos:
        return True, False, "unreachable:gaierror"
    last_error: OSError = TimeoutError("probe deadline exceeded")
    for family, socktype, proto, _canonname, sockaddr in addrinfos:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            last_error = TimeoutError("probe deadline exceeded")
            break
        try:
            with socket.socket(family, socktype, proto) as sock:
                sock.settimeout(remaining)
                sock.connect(sockaddr)
                return True, True, "reachable"
        except OSError as exc:
            last_error = exc
    return True, False, f"unreachable:{type(last_error).__name__}"


def _docker_health() -> dict[str, Any]:
    sockets = (Path.home() / ".docker/run/docker.sock", Path("/var/run/docker.sock"))
    found = next((p for p in sockets if p.exists() and p.is_socket()), None)
    if found is None:
        return {"available": False, "socket_found": False, "reason": "docker_socket_missing"}
    try:
        res = subprocess.run(
            ["docker", "--host", f"unix://{found}", "version", "--format", "{{.Server.Version}}"],
            capture_output=True,
            text=True,
            timeout=2,
            stdin=subprocess.DEVNULL,
        )
        if res.returncode == 0 and res.stdout.strip():
            return {
                "available": True,
                "socket_found": True,
                "server_version": res.stdout.strip(),
                "reason": "reachable",
            }
        return {"available": False, "socket_found": True, "reason": "docker_daemon_unreachable"}
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"available": False, "socket_found": True, "reason": f"docker_check_failed:{type(exc).__name__}"}


def probe_cloud_dependencies() -> dict[str, Any]:
    """Return live dependency statuses without fabricating readiness or exposing secrets."""
    docker = _docker_health()
    pg_cfg, pg_ok, pg_reason = _tcp_probe(os.getenv("DATABASE_URL", ""), 5432)
    rd_cfg, rd_ok, rd_reason = _tcp_probe(os.getenv("REDIS_URL", ""), 6379)

    sqlalchemy_installed = importlib.util.find_spec("sqlalchemy") is not None
    celery_installed = importlib.util.find_spec("celery") is not None
    psycopg_installed = importlib.util.find_spec("psycopg") is not None
    redis_pkg_installed = importlib.util.find_spec("redis") is not None

    from . import agent_tasks

    agent_task_registered = agent_tasks.is_agent_task_registered()
    reasons: list[str] = []
    if not docker["available"]:
        reasons.append(docker["reason"])
    if not pg_cfg:
        reasons.append("postgres_not_configured")
    elif not pg_ok:
        reasons.append(f"postgres_{pg_reason}")
    if not rd_cfg:
        reasons.append("redis_not_configured")
    elif not rd_ok:
        reasons.append(f"redis_{rd_reason}")
    for pkg_name, ok in (
        ("sqlalchemy", sqlalchemy_installed),
        ("psycopg", psycopg_installed),
        ("redis", redis_pkg_installed),
        ("celery", celery_installed),
    ):
        if not ok:
            reasons.append(f"{pkg_name}_not_installed")
    if not agent_task_registered:
        reasons.append("celery_agent_task_not_registered")

    if not reasons:
        # Milestone B Celery/Redis worker execution remains pending even when sockets respond.
        status = "degraded"
        reasons.append("celery_agent_execution_pending_milestone_b")
    elif any((docker["available"], pg_ok, rd_ok)):
        status = "degraded"
    else:
        status = "unavailable"

    return {
        "status": status,
        "reasons": reasons,
        "docker": docker,
        "postgres": {"configured": pg_cfg, "reachable": pg_ok, "reason": pg_reason},
        "redis": {"configured": rd_cfg, "reachable": rd_ok, "reason": rd_reason},
        "packages": {
            "sqlalchemy": sqlalchemy_installed,
            "psycopg": psycopg_installed,
            "redis": redis_pkg_installed,
            "celery": celery_installed,
        },
        "celery_agent_task_registered": agent_task_registered,
        "anthropic_key_configured": bool(os.getenv("ANTHROPIC_API_KEY")),
    }
