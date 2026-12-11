import json
import os
from uuid import UUID, uuid4

from sqlalchemy import create_engine, text

from .states import JobState

engine = create_engine(os.environ["DATABASE_URL"], pool_pre_ping=True)


def append_event(conn, job_id, state, payload):
    # Writers lock the job before allocating an event ID. Same-job transactions
    # must commit in ID order for a Last-Event-ID cursor to be safe.
    conn.execute(text("""
        INSERT INTO job_events (job_id, event_type, payload_json)
        VALUES (:id, :state, CAST(:payload AS jsonb))
    """), {"id": job_id, "state": state, "payload": json.dumps(payload)})


def create_job(input_text, context):
    job_id = uuid4()
    with engine.begin() as conn:
        conn.execute(text("""
            INSERT INTO jobs (id, input_text, status, repo_context_json, dispatch_pending)
            VALUES (:id, :input, 'QUEUED', CAST(:context AS jsonb), true)
        """), {"id": job_id, "input": input_text, "context": json.dumps(context)})
        append_event(conn, job_id, JobState.QUEUED, {})
    return job_id


def exists(job_id: UUID):
    with engine.connect() as conn:
        return conn.scalar(text("SELECT 1 FROM jobs WHERE id = :id"), {"id": job_id}) == 1


def events_after(job_id, cursor):
    with engine.connect() as conn:
        return conn.execute(text("""
            SELECT event_id, event_type, payload_json FROM job_events
            WHERE job_id = :id AND event_id > :cursor ORDER BY event_id LIMIT 256
        """), {"id": job_id, "cursor": cursor}).mappings().all()
