"""Live Compose integration tests for commit-pinned cloud approval gates."""
import json
import os
import threading
import time
from contextlib import contextmanager
from uuid import UUID, uuid4

import httpx
import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError, IntegrityError

from backend.cloud import db as storage
from backend.cloud.celery_app import plan_job
from backend.cloud.db import ApprovalError, decide_approval, engine, events_after, get_job_approval

BASE = "http://cloud-api:8800/api/v1"
COMMIT_SHA_1 = "1" * 40
COMMIT_SHA_2 = "2" * 40
CONTEXT = {"repo": "FlowCast", "branch": "feat/approval-gate", "commit_sha": COMMIT_SHA_1}
BODY = {"input_text": "Backend tests chalao aur PR description bana do.", "repo_context": CONTEXT}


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
    pytest.fail("Stream closed before expected events arrived")


def submit_and_wait_approval(client, commit_sha=COMMIT_SHA_1, branch="feat/approval-gate"):
    payload = {
        "input_text": BODY["input_text"],
        "repo_context": {"repo": "FlowCast", "branch": branch, "commit_sha": commit_sha},
    }
    resp = client.post("jobs", json=payload)
    assert resp.status_code == 202
    job = resp.json()
    job_id = UUID(job["id"])
    for _ in range(100):
        rows = events_after(job_id, 0)
        if any(r["event_type"] == "AWAITING_APPROVAL" for r in rows):
            return job, rows[-1]["event_id"]
        time.sleep(0.05)
    pytest.fail("Worker did not reach AWAITING_APPROVAL")


def test_reopen_approve_immutability_and_sse_reconnect(client):
    job, awaiting_cursor = submit_and_wait_approval(client)
    job_id = job["id"]

    # Simulate laptop close & reopen: GET retrieves pinned snapshot.
    reopened = client.get(f"jobs/{job_id}/approval")
    assert reopened.status_code == 200
    snap = reopened.json()
    assert snap["job_status"] == "AWAITING_APPROVAL"
    assert snap["step_status"] == "AWAITING_APPROVAL"
    assert snap["repo"] == "FlowCast"
    assert snap["branch"] == "feat/approval-gate"
    assert snap["commit_sha"] == COMMIT_SHA_1
    assert snap["command"] == "pytest tests/backend -q"
    assert snap["decision"] == "PENDING"
    assert snap["decided_at"] is None
    approval_id = snap["approval_id"]

    # Caller cannot replace command or commit SHA in decision payload.
    tamper = client.post(
        f"jobs/{job_id}/approvals/{approval_id}",
        json={"decision": "APPROVED", "command": "echo pwned", "commit_sha": "f" * 40},
    )
    assert tamper.status_code == 422

    # Simulate a later push on the branch mutating mutable job context; snapshot remains pinned to COMMIT_SHA_1.
    with engine.begin() as conn:
        conn.execute(
            text("""
                UPDATE jobs
                SET repo_context_json = jsonb_set(
                    jsonb_set(repo_context_json, '{commit_sha}', to_jsonb(CAST(:new_sha AS text))),
                    '{branch}',
                    to_jsonb(CAST('feat/pushed-later' AS text))
                )
                WHERE id = :job_id
            """),
            {"new_sha": COMMIT_SHA_2, "job_id": UUID(job_id)},
        )

    after_push = client.get(f"jobs/{job_id}/approval")
    assert after_push.status_code == 200
    assert after_push.json()["commit_sha"] == COMMIT_SHA_1
    assert after_push.json()["branch"] == "feat/approval-gate"

    # PostgreSQL trigger also blocks direct SQL mutation of pinned snapshot columns.
    with pytest.raises(DBAPIError, match="immutable"):
        with engine.begin() as conn:
            conn.execute(
                text("UPDATE approvals SET commit_sha = :sha WHERE id = :id"),
                {"sha": COMMIT_SHA_2, "id": UUID(approval_id)},
            )

    # Approve and verify explicit APPROVED terminal gate state (no execution triggered here).
    approved = client.post(f"jobs/{job_id}/approvals/{approval_id}", json={"decision": "APPROVED"})
    assert approved.status_code == 200
    first = approved.json()
    assert first["decision"] == "APPROVED"
    assert first["job_status"] == "APPROVED"
    assert first["step_status"] == "APPROVED"
    assert first["commit_sha"] == COMMIT_SHA_1
    assert first["command"] == "pytest tests/backend -q"
    assert first["decided_at"] is not None

    # Repeat same decision after connection drop: exact original decision + decided_at, zero extra events.
    retry = client.post(f"jobs/{job_id}/approvals/{approval_id}", json={"decision": "APPROVED"})
    assert retry.status_code == 200
    assert retry.json()["decision"] == first["decision"]
    assert retry.json()["decided_at"] == first["decided_at"]
    assert retry.json()["commit_sha"] == COMMIT_SHA_1

    # Opposite decision after completion returns HTTP 409 Conflict.
    conflict = client.post(f"jobs/{job_id}/approvals/{approval_id}", json={"decision": "REJECTED"})
    assert conflict.status_code == 409

    # Reconnect using Last-Event-ID before the decision -> sees APPROVED decision event exactly once.
    replayed = read_events(client, job["events_url"], 1, cursor=awaiting_cursor)
    assert len(replayed) == 1
    decision_event_id, event_body = replayed[0]
    assert event_body["type"] == "APPROVED"
    assert event_body["payload"]["commit_sha"] == COMMIT_SHA_1
    assert event_body["payload"]["command"] == "pytest tests/backend -q"
    assert len(events_after(UUID(job_id), awaiting_cursor)) == 1
    assert events_after(UUID(job_id), decision_event_id) == []


def test_reject_moves_job_to_cancelled_with_zero_executions(client):
    job, awaiting_cursor = submit_and_wait_approval(client)
    job_id = job["id"]
    approval_id = client.get(f"jobs/{job_id}/approval").json()["approval_id"]

    rejected = client.post(f"jobs/{job_id}/approvals/{approval_id}", json={"decision": "REJECTED"})
    assert rejected.status_code == 200
    body = rejected.json()
    assert body["decision"] == "REJECTED"
    assert body["job_status"] == "CANCELLED"
    assert body["step_status"] == "CANCELLED"
    assert body["decided_at"] is not None

    # Replaying REJECTED keeps CANCELLED + same timestamp; approving afterward returns 409.
    repeat = client.post(f"jobs/{job_id}/approvals/{approval_id}", json={"decision": "REJECTED"})
    assert repeat.status_code == 200
    assert repeat.json()["decided_at"] == body["decided_at"]
    assert client.post(f"jobs/{job_id}/approvals/{approval_id}", json={"decision": "APPROVED"}).status_code == 409

    # Confirm zero execution events/receipts started and Last-Event-ID replays single CANCELLED event.
    new_events = events_after(UUID(job_id), awaiting_cursor)
    assert [row["event_type"] for row in new_events] == ["CANCELLED"]
    replayed = read_events(client, job["events_url"], 1, cursor=awaiting_cursor)
    assert replayed[0][1]["type"] == "CANCELLED"


def test_simultaneous_approve_and_reject_on_separate_connections(client):
    job, awaiting_cursor = submit_and_wait_approval(client)
    job_id = job["id"]
    approval_id = client.get(f"jobs/{job_id}/approval").json()["approval_id"]

    barrier = threading.Barrier(2)
    results: list[tuple[str, httpx.Response]] = []
    lock = threading.Lock()

    def fire(decision: str):
        with httpx.Client(base_url=BASE, timeout=10, trust_env=False) as conn_client:
            barrier.wait()
            resp = conn_client.post(f"jobs/{job_id}/approvals/{approval_id}", json={"decision": decision})
            with lock:
                results.append((decision, resp))

    t1 = threading.Thread(target=fire, args=("APPROVED",))
    t2 = threading.Thread(target=fire, args=("REJECTED",))
    t1.start()
    t2.start()
    t1.join(timeout=10)
    t2.join(timeout=10)

    assert len(results) == 2
    by_status = {resp.status_code: (dec, resp.json()) for dec, resp in results}
    assert set(by_status.keys()) == {200, 409}
    winning_decision, winner_body = by_status[200]
    expected_job_status = "APPROVED" if winning_decision == "APPROVED" else "CANCELLED"
    assert winner_body["decision"] == winning_decision
    assert winner_body["job_status"] == expected_job_status

    # Verify final DB consistency across jobs, job_steps, approvals, and single decision event.
    with engine.connect() as conn:
        row = conn.execute(
            text("""
                SELECT j.status AS job_status, s.status AS step_status, a.decision, a.decided_at
                FROM jobs j
                JOIN job_steps s ON s.job_id = j.id
                JOIN approvals a ON a.step_id = s.id
                WHERE j.id = :job_id
            """),
            {"job_id": UUID(job_id)},
        ).mappings().one()
        assert row["decision"] == winning_decision
        assert row["job_status"] == expected_job_status
        assert row["step_status"] == expected_job_status
        assert row["decided_at"] is not None

        # PostgreSQL UNIQUE(step_id) enforces at most one approval per job step.
        step_id = conn.scalar(text("SELECT id FROM job_steps WHERE job_id = :id"), {"id": UUID(job_id)})

    with pytest.raises(IntegrityError):
        with engine.begin() as conn:
            conn.execute(
                text("""
                    INSERT INTO approvals (id, job_id, step_id, repo, branch, commit_sha, command)
                    VALUES (:id, :job_id, :step_id, 'FlowCast', 'main', :sha, 'pytest')
                """),
                {"id": uuid4(), "job_id": UUID(job_id), "step_id": step_id, "sha": COMMIT_SHA_1},
            )

    post_awaiting = events_after(UUID(job_id), awaiting_cursor)
    assert [row["event_type"] for row in post_awaiting] == [expected_job_status]


def test_wrong_job_pairing_and_worker_redelivery(client):
    job_1, _ = submit_and_wait_approval(client, commit_sha="3" * 40)
    job_2, _ = submit_and_wait_approval(client, commit_sha="4" * 40)
    approval_1 = client.get(f"jobs/{job_1['id']}/approval").json()["approval_id"]

    # Wrong job/approval pairing must never be usable.
    mismatch = client.post(
        f"jobs/{job_2['id']}/approvals/{approval_1}",
        json={"decision": "APPROVED"},
    )
    assert mismatch.status_code == 404
    assert client.get(f"jobs/{job_1['id']}/approval").json()["decision"] == "PENDING"
    assert client.get(f"jobs/{job_2['id']}/approval").json()["decision"] == "PENDING"

    # Duplicate Celery deliveries must leave exactly one step, one approval, and one AWAITING_APPROVAL event.
    plan_job.run(job_1["id"])
    plan_job.run(job_1["id"])
    with engine.connect() as conn:
        assert conn.scalar(text("SELECT count(*) FROM job_steps WHERE job_id = :id"), {"id": UUID(job_1["id"])}) == 1
        assert conn.scalar(text("SELECT count(*) FROM approvals WHERE job_id = :id"), {"id": UUID(job_1["id"])}) == 1
        assert (
            conn.scalar(
                text("SELECT count(*) FROM job_events WHERE job_id = :id AND event_type = 'AWAITING_APPROVAL'"),
                {"id": UUID(job_1["id"])},
            )
            == 1
        )


@contextmanager
def isolated_schema(monkeypatch):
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


def test_populated_0002_database_upgrade_recovery_and_missing_evidence(monkeypatch):
    with isolated_schema(monkeypatch) as db:
        cfg = Config("alembic.ini")
        command.upgrade(cfg, "0002")

        recoverable_job = uuid4()
        incomplete_job = uuid4()
        sha_legacy = "e" * 40

        with db.begin() as conn:
            # Populated 0002 job WITH complete recorded command & SHA.
            conn.execute(
                text("""
                    INSERT INTO jobs (id, input_text, status, repo_context_json)
                    VALUES (:id, 'run tests', 'AWAITING_APPROVAL', CAST(:ctx AS jsonb))
                """),
                {"id": recoverable_job, "ctx": json.dumps({"repo": "FlowCast", "branch": "main", "commit_sha": sha_legacy})},
            )
            conn.execute(
                text("INSERT INTO job_steps (job_id, step_index, tool_name, status, risk_level) VALUES (:id, 0, 'pytest', 'AWAITING_APPROVAL', 'WRITE')"),
                {"id": recoverable_job},
            )
            conn.execute(
                text("""
                    INSERT INTO job_events (job_id, event_type, payload_json)
                    VALUES (:id, 'AWAITING_APPROVAL', CAST(:payload AS jsonb))
                """),
                {"id": recoverable_job, "payload": json.dumps({"command": "pytest -k legacy", "commit_sha": sha_legacy})},
            )

            # Populated 0002 job MISSING recorded command & commit SHA evidence.
            conn.execute(
                text("""
                    INSERT INTO jobs (id, input_text, status, repo_context_json)
                    VALUES (:id, 'old job', 'AWAITING_APPROVAL', CAST(:ctx AS jsonb))
                """),
                {"id": incomplete_job, "ctx": json.dumps({"repo": "FlowCast", "branch": "main"})},
            )
            conn.execute(
                text("INSERT INTO job_steps (job_id, step_index, tool_name, status, risk_level) VALUES (:id, 0, 'pytest', 'AWAITING_APPROVAL', 'WRITE')"),
                {"id": incomplete_job},
            )
            conn.execute(
                text("INSERT INTO job_events (job_id, event_type, payload_json) VALUES (:id, 'AWAITING_APPROVAL', '{}')"),
                {"id": incomplete_job},
            )

        command.upgrade(cfg, "head")
        from backend.cloud.migrations_meta import EXPECTED_MIGRATION_HEAD
        with db.connect() as conn:
            assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == EXPECTED_MIGRATION_HEAD

        monkeypatch.setattr(storage, "engine", db)

        # Complete 0002 job recovers exact command and SHA cleanly and can be approved.
        recovered = get_job_approval(recoverable_job)
        assert recovered["command"] == "pytest -k legacy"
        assert recovered["commit_sha"] == sha_legacy
        assert recovered["decision"] == "PENDING"
        decided, newly = decide_approval(recoverable_job, recovered["approval_id"], "APPROVED")
        assert newly is True
        assert decided["decision"] == "APPROVED"
        assert decided["job_status"] == "APPROVED"

        # Incomplete 0002 job has zero fabricated approval and surfaces missing evidence explicitly.
        with pytest.raises(ApprovalError) as missing_exc:
            get_job_approval(incomplete_job)
        assert missing_exc.value.status_code == 409
        assert "commit_sha" in missing_exc.value.detail
        assert "command" in missing_exc.value.detail
        assert "fresh job" in missing_exc.value.detail

        command.downgrade(cfg, "0002")
        with db.connect() as conn:
            assert conn.scalar(text("SELECT to_regclass('approvals')")) is None
