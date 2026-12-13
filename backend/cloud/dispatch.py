"""Deliver committed jobs to Celery. A crash after publish may redeliver safely."""
import logging
import os
import time

from kombu.exceptions import OperationalError as BrokerError
from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from .celery_app import execute_approved_job, plan_job
from .db import engine

logger = logging.getLogger(__name__)


def dispatch_one():
    with engine.begin() as conn:
        job_id = conn.scalar(text("""
            SELECT id FROM jobs WHERE dispatch_pending ORDER BY created_at
            LIMIT 1 FOR UPDATE SKIP LOCKED
        """))
        if job_id is not None:
            plan_job.apply_async(args=[str(job_id)], retry=False)
            conn.execute(text("UPDATE jobs SET dispatch_pending = false WHERE id = :id"), {"id": job_id})
            return True

        if os.environ.get("BRANCHVOICE_EXECUTION_MODE", "native") != "celery":
            return False

        job_id = conn.scalar(text("""
            SELECT id FROM jobs WHERE execution_dispatch_pending ORDER BY created_at
            LIMIT 1 FOR UPDATE SKIP LOCKED
        """))
        if job_id is None:
            return False
        execute_approved_job.apply_async(args=[str(job_id)], retry=False)
        conn.execute(text("""
            UPDATE jobs SET execution_dispatch_pending = false WHERE id = :id
        """), {"id": job_id})
    return True


if __name__ == "__main__":
    while True:
        try:
            if not dispatch_one():
                time.sleep(0.1)
        except (OperationalError, BrokerError):
            logger.exception("Dispatch unavailable; pending jobs will be retried")
            time.sleep(1)
