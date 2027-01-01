"""Idempotent infrastructure recovery supervisor for Phase 4.2B durable agent runs.

Periodically reclaims expired worker leases, expired outbox claims, overdue approvals,
exceeded run deadlines, due RETRY_SCHEDULED runs, and stranded QUEUED runs using
PostgreSQL `FOR UPDATE SKIP LOCKED` (safe with multiple supervisor instances).
"""
from __future__ import annotations

import argparse
import logging
import os
import signal
import socket
import threading
import time

from .logging_utils import log_event
from .postgres_agent_store import PostgresAgentStore

logger = logging.getLogger("branchvoice.cloud.supervisor")


def run_once(store: PostgresAgentStore, *, worker_id: str) -> dict:
    summary = store.run_recovery_sweep()
    store.record_worker_heartbeat(worker_id, "supervisor", status="ONLINE", metadata=summary)
    log_event(logger, logging.INFO, "supervisor_sweep", worker_id=worker_id, **summary)
    return summary


def run_supervisor_loop(*, interval_seconds: float = 5.0, once: bool = False) -> int:
    db_url = os.getenv("DATABASE_URL", "").strip()
    wid = os.getenv("BRANCHVOICE_SUPERVISOR_ID", f"supervisor-{socket.gethostname()}-{os.getpid()}")
    store = PostgresAgentStore(db_url, use_null_pool=True)
    stop = threading.Event()

    def _handle_stop(_signum, _frame) -> None:
        stop.set()

    signal.signal(signal.SIGTERM, _handle_stop)
    signal.signal(signal.SIGINT, _handle_stop)

    try:
        if once:
            run_once(store, worker_id=wid)
            return 0
        log_event(logger, logging.INFO, "supervisor_started", worker_id=wid, interval_seconds=interval_seconds)
        while not stop.is_set():
            try:
                run_once(store, worker_id=wid)
            except Exception:
                logger.exception("Supervisor sweep failed; continuing next cycle")
            stop.wait(max(0.5, interval_seconds))
    finally:
        try:
            store.record_worker_heartbeat(wid, "supervisor", status="DRAINING")
        except Exception:
            pass
        store.dispose()
        log_event(logger, logging.INFO, "supervisor_stopped", worker_id=wid)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="BranchVoice Phase 4.2B recovery supervisor")
    parser.add_argument("--once", action="store_true", help="Run one recovery sweep and exit.")
    parser.add_argument(
        "--interval",
        type=float,
        default=float(os.getenv("BRANCHVOICE_SUPERVISOR_INTERVAL_SECONDS", "5.0")),
        help="Seconds between recovery sweeps.",
    )
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    return run_supervisor_loop(interval_seconds=args.interval, once=args.once)


if __name__ == "__main__":
    raise SystemExit(main())
