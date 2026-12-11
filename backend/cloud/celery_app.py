import logging
import os
from uuid import UUID

from celery import Celery
from redis import Redis, RedisError
from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from .db import append_event, engine
from .states import JobState

logger = logging.getLogger(__name__)
broker_url = os.environ["REDIS_URL"]
app = Celery("branchvoice", broker=broker_url)
app.conf.update(
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1,
    task_ignore_result=True,
    broker_connection_retry_on_startup=True,
)
notifications = Redis.from_url(broker_url, socket_connect_timeout=2, socket_timeout=2)


def advance(job_id, previous, following):
    with engine.begin() as conn:
        row = conn.execute(text("""
            UPDATE jobs SET status = :following WHERE id = :id AND status = :previous
            RETURNING repo_context_json
        """), {"id": job_id, "previous": previous, "following": following}).first()
        if row is None:
            return
        payload = {}
        if following == JobState.AWAITING_APPROVAL:
            payload = {"command": "pytest tests/backend -q", "commit_sha": row[0]["commit_sha"]}
            conn.execute(text("""
                INSERT INTO job_steps (job_id, step_index, tool_name, status, risk_level)
                VALUES (:id, 0, 'pytest', 'AWAITING_APPROVAL', 'WRITE')
            """), {"id": job_id})
        append_event(conn, job_id, following, payload)
    try:
        notifications.publish(f"job:{job_id}", following)
    except RedisError:
        logger.warning("Event committed for %s; subscribers will catch up from PostgreSQL", job_id)


@app.task(autoretry_for=(OperationalError,), retry_backoff=True,
          max_retries=2)
def plan_job(job_id):
    job_id = UUID(job_id)
    advance(job_id, JobState.QUEUED, JobState.PLANNING)
    advance(job_id, JobState.PLANNING, JobState.AWAITING_APPROVAL)
