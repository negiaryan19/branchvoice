"""Real, read-only dependency & execution readiness checks for Phase 4.2B.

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

EXPECTED_MIGRATION_HEAD = "0008"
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


def _probe_redis_ping(redis_url: str, timeout: float = 0.75) -> tuple[bool, str]:
    try:
        from redis import Redis

        with Redis.from_url(redis_url, socket_connect_timeout=timeout, socket_timeout=timeout) as client:
            if client.ping():
                return True, "pong"
            return False, "ping_false"
    except Exception as exc:
        return False, f"ping_failed:{type(exc).__name__}"


def _probe_postgres_runtime(db_url: str, heartbeat_max_age: int = 35) -> dict[str, Any]:
    out: dict[str, Any] = {
        "migration_current": None,
        "migration_expected": EXPECTED_MIGRATION_HEAD,
        "migration_ok": False,
        "celery_workers_online": 0,
        "dispatchers_online": 0,
        "supervisors_online": 0,
        "worker_task_registered": False,
        "worker_consumes_agent_queue": False,
        "outbox": None,
        "error": None,
    }
    try:
        from sqlalchemy import create_engine, text
        from sqlalchemy.pool import NullPool

        from .postgres_agent_store import normalize_postgres_url

        clean = normalize_postgres_url(db_url)
        eng = create_engine(clean, poolclass=NullPool, connect_args={"connect_timeout": 2})
        try:
            with eng.connect() as conn:
                conn.execute(text("SELECT 1"))
                rev = conn.execute(text("SELECT version_num FROM alembic_version LIMIT 1")).scalar()
                out["migration_current"] = str(rev) if rev is not None else None
                out["migration_ok"] = out["migration_current"] == EXPECTED_MIGRATION_HEAD
                if out["migration_ok"]:
                    now = int(time.time())
                    cutoff = now - heartbeat_max_age
                    hb_rows = conn.execute(
                        text("""SELECT kind, status, registered_tasks_json, metadata_json, last_heartbeat_at
                                FROM worker_heartbeats
                                WHERE status = 'ONLINE' AND last_heartbeat_at >= :cutoff"""),
                        {"cutoff": cutoff},
                    ).mappings().all()
                    for row in hb_rows:
                        kind = str(row["kind"])
                        if kind == "celery":
                            out["celery_workers_online"] += 1
                            tasks = row["registered_tasks_json"] or []
                            meta = row["metadata_json"] or {}
                            queues = meta.get("queues") if isinstance(meta, dict) else []
                            if "branchvoice.agent.execute_run" in tasks:
                                out["worker_task_registered"] = True
                            if "branchvoice.agent.execute_run" in tasks and isinstance(queues, list) and "agent" in queues:
                                out["worker_consumes_agent_queue"] = True
                        elif kind == "dispatcher":
                            out["dispatchers_online"] += 1
                        elif kind == "supervisor":
                            out["supervisors_online"] += 1

                    ob_rows = conn.execute(
                        text("SELECT status, COUNT(*) AS cnt, MIN(created_at) AS oldest FROM agent_outbox GROUP BY status")
                    ).mappings().all()
                    counts = {"PENDING": 0, "CLAIMED": 0, "DELIVERED": 0, "FAILED": 0}
                    oldest_pending = None
                    for r in ob_rows:
                        st = str(r["status"])
                        counts[st] = int(r["cnt"])
                        if st == "PENDING" and r["oldest"] is not None:
                            oldest_pending = int(r["oldest"])
                    out["outbox"] = {
                        "pending": counts["PENDING"],
                        "claimed": counts["CLAIMED"],
                        "delivered": counts["DELIVERED"],
                        "failed": counts["FAILED"],
                        "oldest_pending_age_s": max(0, now - oldest_pending) if oldest_pending is not None else 0,
                    }
        finally:
            eng.dispose()
    except Exception as exc:
        out["error"] = type(exc).__name__
    return out


def probe_cloud_dependencies() -> dict[str, Any]:
    """Return live liveness, dependency connectivity, and execution readiness without secrets."""
    docker = _docker_health()
    db_url = os.getenv("DATABASE_URL", "")
    redis_url = os.getenv("REDIS_URL", "")
    pg_cfg, pg_ok, pg_reason = _tcp_probe(db_url, 5432)
    rd_cfg, rd_ok, rd_reason = _tcp_probe(redis_url, 6379)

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

    redis_ping_ok = False
    redis_ping_reason = "skipped"
    if rd_ok and redis_pkg_installed:
        redis_ping_ok, redis_ping_reason = _probe_redis_ping(redis_url.strip())
        if not redis_ping_ok:
            reasons.append(f"redis_{redis_ping_reason}")

    for pkg_name, ok in (
        ("sqlalchemy", sqlalchemy_installed),
        ("psycopg", psycopg_installed),
        ("redis", redis_pkg_installed),
        ("celery", celery_installed),
    ):
        if not ok:
            reasons.append(f"{pkg_name}_not_installed")

    pg_runtime: dict[str, Any] | None = None
    if pg_ok and sqlalchemy_installed and psycopg_installed and (
        db_url.strip().casefold().startswith("postgresql://")
        or db_url.strip().casefold().startswith("postgresql+psycopg://")
    ):
        pg_runtime = _probe_postgres_runtime(db_url)
        if pg_runtime["error"]:
            reasons.append(f"postgres_runtime_{pg_runtime['error']}")
        elif not pg_runtime["migration_ok"]:
            reasons.append(f"migration_mismatch:{pg_runtime['migration_current'] or 'none'}!=expected:{EXPECTED_MIGRATION_HEAD}")
        if pg_runtime["celery_workers_online"] < 1:
            reasons.append("no_online_celery_worker")
        elif not pg_runtime["worker_task_registered"]:
            reasons.append("worker_missing_agent_task")
        elif not pg_runtime["worker_consumes_agent_queue"]:
            reasons.append("worker_not_consuming_agent_queue")
        if pg_runtime["dispatchers_online"] < 1:
            reasons.append("no_online_dispatcher")
        if pg_runtime["supervisors_online"] < 1:
            reasons.append("no_online_supervisor")
        if pg_runtime["outbox"] and pg_runtime["outbox"]["failed"] > 0:
            reasons.append(f"outbox_failed:{pg_runtime['outbox']['failed']}")
    else:
        if not agent_task_registered:
            reasons.append("celery_agent_task_not_registered")

    execution_ready = bool(
        pg_ok
        and redis_ping_ok
        and sqlalchemy_installed
        and psycopg_installed
        and redis_pkg_installed
        and celery_installed
        and pg_runtime is not None
        and pg_runtime["error"] is None
        and pg_runtime["migration_ok"]
        and pg_runtime["celery_workers_online"] >= 1
        and pg_runtime["worker_task_registered"]
        and pg_runtime["worker_consumes_agent_queue"]
        and pg_runtime["dispatchers_online"] >= 1
        and pg_runtime["supervisors_online"] >= 1
    )

    if execution_ready:
        status = "ready"
    elif any((docker["available"], pg_ok, rd_ok)):
        status = "degraded"
    else:
        status = "unavailable"

    return {
        "liveness": "ok",
        "status": status,
        "execution_ready": execution_ready,
        "reasons": reasons,
        "docker": docker,
        "postgres": {
            "configured": pg_cfg,
            "reachable": pg_ok,
            "reason": pg_reason,
            "migration_current": pg_runtime["migration_current"] if pg_runtime else None,
            "migration_expected": EXPECTED_MIGRATION_HEAD,
            "migration_ok": pg_runtime["migration_ok"] if pg_runtime else False,
        },
        "redis": {
            "configured": rd_cfg,
            "reachable": rd_ok,
            "reason": rd_reason,
            "ping_ok": redis_ping_ok,
            "ping_reason": redis_ping_reason,
        },
        "workers": {
            "celery_online": pg_runtime["celery_workers_online"] if pg_runtime else 0,
            "dispatcher_online": pg_runtime["dispatchers_online"] if pg_runtime else 0,
            "supervisor_online": pg_runtime["supervisors_online"] if pg_runtime else 0,
            "worker_task_registered": pg_runtime["worker_task_registered"] if pg_runtime else False,
            "worker_consumes_agent_queue": pg_runtime["worker_consumes_agent_queue"] if pg_runtime else False,
        },
        "outbox": pg_runtime["outbox"] if pg_runtime else None,
        "packages": {
            "sqlalchemy": sqlalchemy_installed,
            "psycopg": psycopg_installed,
            "redis": redis_pkg_installed,
            "celery": celery_installed,
        },
        "celery_agent_task_registered": agent_task_registered,
        "anthropic_key_configured": bool(os.getenv("ANTHROPIC_API_KEY")),
    }
