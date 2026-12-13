"""Live durability tests for approval-bound execution receipts."""
import time
from uuid import UUID

import httpx
import pytest

from sqlalchemy import text

from backend.cloud.db import claim_next_execution, engine, events_after, finish_execution, record_execution_log

BASE = "http://cloud-api:8800/api/v1/"
SHA = "c" * 40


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


def pending_approval(client, suffix):
    response = client.post("jobs", json={
        "input_text": "backend tests chalao",
        "repo_context": {"repo": f"/tmp/FlowCast-{suffix}", "branch": "main", "commit_sha": SHA},
    })
    assert response.status_code == 202
    job_id = response.json()["id"]
    for _ in range(100):
        approval = client.get(f"jobs/{job_id}/approval")
        if approval.status_code == 200:
            return job_id, approval.json()["approval_id"]
        time.sleep(0.05)
    pytest.fail("Approval was not created")


def test_approved_receipt_claim_finish_and_replay_are_idempotent(client):
    job_id, approval_id = pending_approval(client, "execute")
    decision = client.post(f"jobs/{job_id}/approvals/{approval_id}", json={"decision": "APPROVED"})
    assert decision.status_code == 200

    pending = client.get(f"jobs/{job_id}/receipt")
    assert pending.status_code == 200
    first = pending.json()
    assert first["status"] == "PENDING"
    assert first["commit_sha"] == SHA
    assert first["command"] == "pytest tests/backend -q"

    claimed = claim_next_execution()
    assert claimed is not None
    assert claimed["status"] == "RUNNING"
    assert claim_next_execution() is None
    with engine.begin() as conn:
        conn.execute(text("""
            UPDATE execution_receipts SET started_at = now() - interval '4 minutes'
            WHERE id = :receipt_id
        """), {"receipt_id": claimed["receipt_id"]})
    recovered = claim_next_execution()
    assert recovered is not None
    assert recovered["receipt_id"] == claimed["receipt_id"]
    assert record_execution_log(UUID(job_id), claimed["receipt_id"], "stdout", "collecting tests\n")
    assert record_execution_log(UUID(job_id), claimed["receipt_id"], "stderr", "warning\n")

    completed = finish_execution(
        UUID(job_id), claimed["receipt_id"], "COMPLETED",
        runner="docker", local_run_id="d" * 32, exit_code=1,
        stdout="14 passed, 1 failed", stderr="failure detail",
    )
    assert completed["status"] == "COMPLETED"
    assert completed["exit_code"] == 1

    event_count = len(events_after(UUID(job_id), 0))
    repeated = finish_execution(UUID(job_id), claimed["receipt_id"], "FAILED", detail="late duplicate")
    assert repeated["status"] == "COMPLETED"
    assert len(events_after(UUID(job_id), 0)) == event_count
    assert [row["event_type"] for row in events_after(UUID(job_id), 0)] == [
        "QUEUED", "PLANNING", "AWAITING_APPROVAL", "APPROVED", "EXECUTING",
        "EXECUTION_RECOVERED", "EXECUTION_LOG", "EXECUTION_LOG", "VERIFIED"
    ]


def test_rejection_creates_no_execution_receipt(client):
    job_id, approval_id = pending_approval(client, "reject")
    decision = client.post(f"jobs/{job_id}/approvals/{approval_id}", json={"decision": "REJECTED"})
    assert decision.status_code == 200
    receipt = client.get(f"jobs/{job_id}/receipt")
    assert receipt.status_code == 404
    assert receipt.json() == {"detail": "No execution receipt exists for this job."}
