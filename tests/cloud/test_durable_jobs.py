"""Run against the isolated Compose project via its cloud-test service."""
import asyncio
import json
import os
import statistics
import threading
import time
from contextlib import contextmanager
from uuid import UUID, uuid4

import httpx
import pytest
from alembic import command
from alembic.config import Config
from redis.asyncio import Redis
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from backend.cloud import api
from backend.cloud.celery_app import broker_url, plan_job
from backend.cloud.db import append_event, engine, events_after

BASE = "http://cloud-api:8800/api/v1"
CONTEXT = {"repo": "FlowCast", "branch": "fix/redis-lock", "commit_sha": "a" * 40}
BODY = {"input_text": "Backend tests chalao aur PR description bana do.", "repo_context": CONTEXT}
EXPECTED = ["QUEUED", "PLANNING", "AWAITING_APPROVAL"]


@pytest.fixture(scope="module")
def client():
    with httpx.Client(base_url=BASE, timeout=10, trust_env=False) as session:
        for _ in range(50):
            try:
                if session.get("ready").is_success:
                    break
            except httpx.ConnectError:
                pass
            time.sleep(0.2)
        else:
            pytest.fail("Cloud API never became ready")
        yield session


def read_events(client, url, count, cursor=0):
    result = []
    with client.stream("GET", "http://cloud-api:8800" + url, headers={"Last-Event-ID": str(cursor)}) as response:
        response.raise_for_status()
        event_id = None
        for line in response.iter_lines():
            if line.startswith("id: "):
                event_id = int(line[4:])
            if line.startswith("data: "):
                result.append((event_id, json.loads(line[6:])))
                if len(result) == count:
                    return result
    pytest.fail("Stream closed before all events arrived")


def test_job_reconnect_and_redelivery(client):
    response = client.post("jobs", json=BODY)
    assert response.status_code == 202
    job = response.json()
    job_id = UUID(job["id"])
    first = read_events(client, job["events_url"], 1)
    # Close the HTTP connection while the separate Celery process can advance.
    for _ in range(100):
        if len(events_after(job_id, 0)) == 3:
            break
        time.sleep(.05)
    else:
        pytest.fail("Worker never reached approval")
    rest = read_events(client, job["events_url"], 2, first[0][0])
    seen = first + rest
    assert [data["type"] for _, data in seen] == EXPECTED
    assert rest[-1][1]["payload"] == {"command": "pytest tests/backend -q", "commit_sha": CONTEXT["commit_sha"]}
    plan_job.run(job["id"])  # Simulate a duplicate broker delivery.
    stored = events_after(job_id, 0)
    ids = [i for i, _ in seen]
    assert ids == sorted(set(ids)) == [row["event_id"] for row in stored]


def test_replay_live_overlap(monkeypatch):
    job_id = uuid4()
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO jobs (id, input_text, status) VALUES (:id, 'test', 'QUEUED')"), {"id": job_id})
        append_event(conn, job_id, "QUEUED", {})
    reading = threading.Event()
    resume = threading.Event()

    def delayed_read(key, cursor):
        if cursor == 0:
            reading.set()
            assert resume.wait(5)
        return events_after(key, cursor)

    monkeypatch.setattr(api, "events_after", delayed_read)

    async def check():
        async with Redis.from_url(broker_url) as redis:
            stream = api.stream_events(redis, job_id, 0)
            first = asyncio.create_task(anext(stream))
            try:
                assert await asyncio.to_thread(reading.wait, 5)
                with engine.begin() as conn:
                    append_event(conn, job_id, "PLANNING", {})
                assert await redis.publish(f"job:{job_id}", "wake") == 1
                await redis.publish(f"job:{job_id}", "duplicate wake")
                resume.set()
                replayed = [await first, await anext(stream)]
                with engine.begin() as conn:
                    append_event(conn, job_id, "AWAITING_APPROVAL", {})
                await redis.publish(f"job:{job_id}", "live")
                replayed.append(await asyncio.wait_for(anext(stream), 5))
                ids = [int(frame.splitlines()[0][4:]) for frame in replayed]
                assert ids == [row["event_id"] for row in events_after(job_id, 0)]
                assert (await asyncio.wait_for(anext(stream), 5)).startswith(":")
            finally:
                resume.set()
                await stream.aclose()

    asyncio.run(check())


def test_invalid_inputs(client):
    assert client.post("jobs", json={**BODY, "input_text": " "}).status_code == 422
    bad_context = {**CONTEXT, "commit_sha": "main"}
    assert client.post("jobs", json={**BODY, "repo_context": bad_context}).status_code == 422
    path = f"jobs/{uuid4()}/events"
    assert client.get(path).status_code == 404
    assert client.get(path, headers={"Last-Event-ID": "-1"}).status_code == 422


def test_submission_latency(client):
    times = []
    for _ in range(20):
        start = time.perf_counter()
        assert client.post("jobs", json=BODY).status_code == 202
        times.append(1000 * (time.perf_counter() - start))
    p95 = sorted(times)[18]
    print(f"20 HTTP submissions: median={statistics.median(times):.1f}ms p95={p95:.1f}ms max={max(times):.1f}ms")
    assert p95 < 50


@contextmanager
def migration_db(monkeypatch):
    schema = f"test_{uuid4().hex}"
    with engine.begin() as conn:
        conn.execute(text(f"CREATE SCHEMA {schema}"))
    url = make_url(os.environ["DATABASE_URL"]).update_query_dict({"options": f"-csearch_path={schema}"})
    monkeypatch.setenv("DATABASE_URL", url.render_as_string(hide_password=False))
    db = create_engine(url)
    try:
        yield db
    finally:
        db.dispose()
        with engine.begin() as conn:
            conn.execute(text(f"DROP SCHEMA {schema} CASCADE"))


def test_upgrade_existing_row(monkeypatch):
    with migration_db(monkeypatch) as db:
        cfg = Config("alembic.ini")
        command.upgrade(cfg, "0001")
        job_id = uuid4()
        with db.begin() as conn:
            conn.execute(text("INSERT INTO jobs(id,input_text,status) VALUES (:id,'old','QUEUED')"), {"id": job_id})
            first = conn.scalar(text("INSERT INTO job_events(job_id,event_type) VALUES (:id,'QUEUED') RETURNING id"), {"id": job_id})
        command.upgrade(cfg, "head")
        with db.begin() as conn:
            assert conn.scalar(text("SELECT event_id FROM job_events")) == first
            following = conn.scalar(text("INSERT INTO job_events(job_id,event_type) VALUES (:id,'PLANNING') RETURNING event_id"), {"id": job_id})
            assert following > first
            assert conn.scalar(text("SELECT pg_typeof(event_id)::text FROM job_events LIMIT 1")) == "bigint"
        command.downgrade(cfg, "0001")
        with db.connect() as conn:
            assert conn.scalar(text("SELECT count(*) FROM job_events")) == 2


def test_dispatch_only_from_committed_jobs_and_retry(monkeypatch):
    from backend.cloud import db as storage, dispatch

    with migration_db(monkeypatch) as isolated:
        command.upgrade(Config("alembic.ini"), "head")
        monkeypatch.setattr(storage, "engine", isolated)
        monkeypatch.setattr(dispatch, "engine", isolated)
        job_id = storage.create_job("test", CONTEXT)
        attempts = []

        def publish(args, retry):
            assert args == [str(job_id)]
            # A separate connection can already read both committed records.
            assert storage.exists(job_id)
            assert [r["event_type"] for r in storage.events_after(job_id, 0)] == ["QUEUED"]
            attempts.append(job_id)
            if len(attempts) == 1:
                raise dispatch.BrokerError("broker temporarily unavailable")

        monkeypatch.setattr(dispatch.plan_job, "apply_async", publish)
        with pytest.raises(dispatch.BrokerError):
            dispatch.dispatch_one()
        assert dispatch.dispatch_one()
        assert not dispatch.dispatch_one()
        assert attempts == [job_id, job_id]
