"""Trusted host worker for approved, commit-pinned isolated checks."""
from __future__ import annotations

import logging
import os
import signal
import time
from pathlib import Path

from redis import Redis, RedisError
from sqlalchemy.exc import OperationalError

from .db import claim_next_execution
from .execution import execute_claimed_receipt

logger = logging.getLogger(__name__)
POLL_SECONDS = 0.5


def workspace_roots(value: str | None = None) -> tuple[Path, ...]:
    raw = value if value is not None else os.environ.get("BRANCHVOICE_WORKSPACE_ROOTS", "")
    candidates = tuple(Path(item.strip()).expanduser() for item in raw.split(os.pathsep) if item.strip())
    if not candidates or any(not root.is_absolute() or not root.is_dir() for root in candidates):
        raise ValueError("BRANCHVOICE_WORKSPACE_ROOTS must list existing absolute directories")
    return tuple(root.resolve() for root in candidates)


def run_once(roots: tuple[Path, ...], notify: Redis | None = None) -> dict | None:
    receipt = claim_next_execution()
    if receipt is None:
        return None
    result = execute_claimed_receipt(receipt, roots)
    if notify is not None:
        try:
            notify.publish(f"job:{receipt['job_id']}", result["status"])
        except RedisError:
            logger.warning("Receipt committed; SSE clients will replay it from PostgreSQL")
    return result


def main() -> None:
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"))
    roots = workspace_roots()
    redis_url = os.environ.get("REDIS_URL", "").strip()
    notify = Redis.from_url(redis_url, socket_connect_timeout=2, socket_timeout=2) if redis_url else None
    stopping = False

    def stop(_signum, _frame):
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGINT, stop)
    signal.signal(signal.SIGTERM, stop)
    logger.info("Native worker trusts only: %s", ", ".join(map(str, roots)))
    while not stopping:
        try:
            if run_once(roots, notify) is None:
                time.sleep(POLL_SECONDS)
        except OperationalError:
            logger.exception("Database unavailable; native worker will retry")
            time.sleep(1)


if __name__ == "__main__":
    main()
