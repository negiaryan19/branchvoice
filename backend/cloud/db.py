"""PostgreSQL data access, monotonic event logging, and transactional approval state transitions."""
import json
import os
import re
from uuid import UUID, uuid4

from sqlalchemy import create_engine, text

from .states import JobState

DEFAULT_CHECK_COMMAND = "pytest tests/backend -q"
COMMIT_SHA_RE = re.compile(r"^([0-9a-f]{40}|[0-9a-f]{64})$")

engine = create_engine(os.environ["DATABASE_URL"], pool_pre_ping=True)


class ApprovalError(Exception):
    """Domain error mapped cleanly to an HTTP status code by Cloud API handlers."""

    def __init__(self, detail: str, status_code: int):
        super().__init__(detail)
        self.detail = detail
        self.status_code = status_code


def _valid_sha(sha: str) -> bool:
    return bool(COMMIT_SHA_RE.fullmatch(sha))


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


def _format_approval_row(row) -> dict:
    return {
        "approval_id": row["approval_id"],
        "job_id": row["job_id"],
        "step_id": row["step_id"],
        "job_status": row["job_status"],
        "step_status": row["step_status"],
        "repo": row["repo"],
        "branch": row["branch"],
        "commit_sha": row["commit_sha"],
        "command": row["command"],
        "decision": row["decision"],
        "decided_at": row["decided_at"],
        "created_at": row["created_at"],
        "events_url": f"/api/v1/jobs/{row['job_id']}/events",
    }


def _format_receipt_row(row) -> dict:
    return {
        "receipt_id": row["receipt_id"],
        "job_id": row["job_id"],
        "approval_id": row["approval_id"],
        "step_id": row["step_id"],
        "repo": row["repo"],
        "branch": row["branch"],
        "commit_sha": row["commit_sha"],
        "command": row["command"],
        "status": row["status"],
        "runner": row["runner"],
        "local_run_id": row["local_run_id"],
        "exit_code": row["exit_code"],
        "stdout": row["stdout"],
        "stderr": row["stderr"],
        "detail": row["detail"],
        "created_at": row["created_at"],
        "started_at": row["started_at"],
        "finished_at": row["finished_at"],
    }


def get_execution_receipt(job_id: UUID) -> dict:
    with engine.connect() as conn:
        row = conn.execute(text("""
            SELECT id AS receipt_id, job_id, approval_id, step_id, repo, branch,
                   commit_sha, command, status, runner, local_run_id, exit_code,
                   stdout, stderr, detail, created_at, started_at, finished_at
            FROM execution_receipts WHERE job_id = :job_id
        """), {"job_id": job_id}).mappings().first()
    if row is None:
        if not exists(job_id):
            raise ApprovalError("Unknown job", 404)
        raise ApprovalError("No execution receipt exists for this job.", 404)
    return _format_receipt_row(row)


def claim_execution(job_id: UUID) -> dict | None:
    """Claim one pending receipt. Duplicate worker delivery returns None."""
    with engine.begin() as conn:
        job = conn.execute(text("""
            SELECT id, status FROM jobs WHERE id = :job_id FOR UPDATE
        """), {"job_id": job_id}).mappings().first()
        if job is None or job["status"] != JobState.APPROVED.value:
            return None
        row = conn.execute(text("""
            SELECT id AS receipt_id, job_id, approval_id, step_id, repo, branch,
                   commit_sha, command, status, runner, local_run_id, exit_code,
                   stdout, stderr, detail, created_at, started_at, finished_at
            FROM execution_receipts WHERE job_id = :job_id FOR UPDATE
        """), {"job_id": job_id}).mappings().first()
        if row is None or row["status"] != "PENDING":
            return None
        started_at = conn.scalar(text("""
            UPDATE execution_receipts SET status = 'RUNNING', started_at = now()
            WHERE id = :receipt_id AND status = 'PENDING' RETURNING started_at
        """), {"receipt_id": row["receipt_id"]})
        conn.execute(text("UPDATE jobs SET status = 'EXECUTING' WHERE id = :job_id"), {"job_id": job_id})
        conn.execute(text("UPDATE job_steps SET status = 'EXECUTING' WHERE id = :step_id"), {"step_id": row["step_id"]})
        append_event(conn, job_id, JobState.EXECUTING, {
            "receipt_id": str(row["receipt_id"]),
            "commit_sha": row["commit_sha"],
            "command": row["command"],
        })
        return _format_receipt_row({**row, "status": "RUNNING", "started_at": started_at})


def claim_next_execution() -> dict | None:
    """Claim the oldest native receipt, recovering work abandoned beyond the runner limit."""
    with engine.begin() as conn:
        row = conn.execute(text("""
            SELECT r.id AS receipt_id, r.job_id, r.approval_id, r.step_id,
                   r.repo, r.branch, r.commit_sha, r.command, r.status,
                   r.runner, r.local_run_id, r.exit_code, r.stdout, r.stderr,
                   r.detail, r.created_at, r.started_at, r.finished_at,
                   j.status AS job_status
            FROM execution_receipts r
            JOIN jobs j ON j.id = r.job_id
            WHERE r.repo LIKE '/%'
              AND ((r.status = 'PENDING' AND j.status = 'APPROVED')
                OR (r.status = 'RUNNING' AND j.status = 'EXECUTING'
                    AND r.started_at < now() - interval '3 minutes'))
            ORDER BY r.created_at
            LIMIT 1
            FOR UPDATE OF r, j SKIP LOCKED
        """)).mappings().first()
        if row is None:
            return None

        recovered = row["status"] == "RUNNING"
        started_at = conn.scalar(text("""
            UPDATE execution_receipts
            SET status = 'RUNNING', started_at = now(), finished_at = NULL,
                runner = NULL, local_run_id = NULL, exit_code = NULL,
                stdout = '', stderr = '', detail = ''
            WHERE id = :receipt_id RETURNING started_at
        """), {"receipt_id": row["receipt_id"]})
        conn.execute(text("""
            UPDATE jobs SET status = 'EXECUTING', execution_dispatch_pending = false
            WHERE id = :job_id
        """), {"job_id": row["job_id"]})
        conn.execute(text("""
            UPDATE job_steps SET status = 'EXECUTING' WHERE id = :step_id
        """), {"step_id": row["step_id"]})
        append_event(conn, row["job_id"], "EXECUTION_RECOVERED" if recovered else JobState.EXECUTING, {
            "receipt_id": str(row["receipt_id"]),
            "commit_sha": row["commit_sha"],
            "command": row["command"],
        })
        return _format_receipt_row({
            **row, "status": "RUNNING", "started_at": started_at,
            "runner": None, "local_run_id": None, "exit_code": None,
            "stdout": "", "stderr": "", "detail": "", "finished_at": None,
        })


def record_execution_log(job_id: UUID, receipt_id: UUID, stream: str, chunk: str) -> bool:
    if stream not in {"stdout", "stderr"} or not chunk:
        return False
    with engine.begin() as conn:
        job = conn.execute(text("SELECT id FROM jobs WHERE id = :job_id FOR UPDATE"), {"job_id": job_id}).first()
        if job is None:
            return False
        running = conn.scalar(text("""
            SELECT 1 FROM execution_receipts
            WHERE id = :receipt_id AND job_id = :job_id AND status = 'RUNNING'
        """), {"receipt_id": receipt_id, "job_id": job_id})
        if running != 1:
            return False
        append_event(conn, job_id, "EXECUTION_LOG", {
            "receipt_id": str(receipt_id), "stream": stream, "text": chunk,
        })
    return True


def finish_execution(
    job_id: UUID,
    receipt_id: UUID,
    status: str,
    *,
    runner: str | None = None,
    local_run_id: str | None = None,
    exit_code: int | None = None,
    stdout: str = "",
    stderr: str = "",
    detail: str = "",
) -> dict:
    if status not in {"COMPLETED", "FAILED", "STALE"}:
        raise ValueError("Invalid execution receipt status")
    job_status = JobState.VERIFIED.value if status == "COMPLETED" else JobState.FAILED.value
    with engine.begin() as conn:
        job = conn.execute(text("SELECT id, status FROM jobs WHERE id = :job_id FOR UPDATE"), {"job_id": job_id}).mappings().first()
        if job is None:
            raise ApprovalError("Unknown job", 404)
        row = conn.execute(text("""
            SELECT id AS receipt_id, job_id, approval_id, step_id, repo, branch,
                   commit_sha, command, status, runner, local_run_id, exit_code,
                   stdout, stderr, detail, created_at, started_at, finished_at
            FROM execution_receipts WHERE id = :receipt_id AND job_id = :job_id FOR UPDATE
        """), {"receipt_id": receipt_id, "job_id": job_id}).mappings().first()
        if row is None:
            raise ApprovalError("Execution receipt not found for this job.", 404)
        if row["status"] != "RUNNING" or job["status"] != JobState.EXECUTING.value:
            return _format_receipt_row(row)
        finished_at = conn.scalar(text("""
            UPDATE execution_receipts
            SET status = :status, runner = :runner, local_run_id = :local_run_id,
                exit_code = :exit_code, stdout = :stdout, stderr = :stderr,
                detail = :detail, finished_at = now()
            WHERE id = :receipt_id RETURNING finished_at
        """), {
            "status": status, "runner": runner, "local_run_id": local_run_id,
            "exit_code": exit_code, "stdout": stdout, "stderr": stderr,
            "detail": detail, "receipt_id": receipt_id,
        })
        conn.execute(text("UPDATE jobs SET status = :status WHERE id = :job_id"), {"status": job_status, "job_id": job_id})
        conn.execute(text("UPDATE job_steps SET status = :status WHERE id = :step_id"), {"status": job_status, "step_id": row["step_id"]})
        payload = {
            "receipt_id": str(receipt_id),
            "commit_sha": row["commit_sha"],
            "command": row["command"],
            "receipt_status": status,
            "exit_code": exit_code,
            "detail": detail,
        }
        append_event(conn, job_id, job_status, payload)
        return _format_receipt_row({
            **row, "status": status, "runner": runner,
            "local_run_id": local_run_id, "exit_code": exit_code,
            "stdout": stdout, "stderr": stderr, "detail": detail,
            "finished_at": finished_at,
        })


def _diagnose_missing_evidence(conn, job_row) -> str:
    ctx = job_row["repo_context_json"] or {}
    step = conn.execute(text("""
        SELECT id FROM job_steps WHERE job_id = :job_id AND status = 'AWAITING_APPROVAL'
        ORDER BY step_index DESC LIMIT 1
    """), {"job_id": job_row["id"]}).first()
    event = conn.execute(text("""
        SELECT payload_json FROM job_events
        WHERE job_id = :job_id AND event_type = 'AWAITING_APPROVAL'
        ORDER BY event_id DESC LIMIT 1
    """), {"job_id": job_row["id"]}).first()
    ev_payload = (event[0] if event and event[0] else {}) or {}

    missing = []
    if step is None:
        missing.append("job_step")
    if not str(ctx.get("repo") or "").strip():
        missing.append("repo")
    if not str(ctx.get("branch") or "").strip():
        missing.append("branch")
    sha = str(ev_payload.get("commit_sha") or ctx.get("commit_sha") or "").strip()
    if not _valid_sha(sha):
        missing.append("commit_sha")
    if not str(ev_payload.get("command") or "").strip():
        missing.append("command")

    fields = ", ".join(missing) if missing else "approval_record"
    return (
        f"Approval evidence is incomplete for pre-migration job (missing: {fields}). "
        "Submit a fresh job to create a commit-pinned approval."
    )


def get_job_approval(job_id: UUID) -> dict:
    """Reopen the stored commit-pinned approval snapshot for job_id."""
    with engine.connect() as conn:
        job_row = conn.execute(text("""
            SELECT id, status, repo_context_json FROM jobs WHERE id = :job_id
        """), {"job_id": job_id}).mappings().first()
        if job_row is None:
            raise ApprovalError("Unknown job", 404)

        row = conn.execute(text("""
            SELECT
                a.id AS approval_id,
                a.job_id,
                a.step_id,
                j.status AS job_status,
                s.status AS step_status,
                a.repo,
                a.branch,
                a.commit_sha,
                a.command,
                a.decision,
                a.decided_at,
                a.created_at
            FROM approvals a
            JOIN jobs j ON j.id = a.job_id
            JOIN job_steps s ON s.id = a.step_id
            WHERE a.job_id = :job_id
            ORDER BY a.created_at DESC, s.step_index DESC
            LIMIT 1
        """), {"job_id": job_id}).mappings().first()

        if row is not None:
            return _format_approval_row(row)

        if job_row["status"] in (JobState.QUEUED.value, JobState.PLANNING.value):
            raise ApprovalError(
                f"Job is currently {job_row['status']}; approval snapshot has not been created yet.",
                409,
            )

        if job_row["status"] == JobState.AWAITING_APPROVAL.value:
            raise ApprovalError(_diagnose_missing_evidence(conn, job_row), 409)

        raise ApprovalError(
            f"No approval record exists for job in state {job_row['status']}.",
            404,
        )


def decide_approval(job_id: UUID, approval_id: UUID, decision: str) -> tuple[dict, bool]:
    """Record APPROVED or REJECTED atomically with consistent jobs -> approvals -> job_steps locking.

    Returns (snapshot_dict, newly_decided). Safe under retries and concurrent opposite requests.
    """
    if decision not in {"APPROVED", "REJECTED"}:
        raise ApprovalError("Decision must be APPROVED or REJECTED.", 422)

    with engine.begin() as conn:
        # Canonical lock order: jobs -> approvals -> job_steps -> job_events.
        job_row = conn.execute(text("""
            SELECT id, status FROM jobs WHERE id = :job_id FOR UPDATE
        """), {"job_id": job_id}).mappings().first()
        if job_row is None:
            raise ApprovalError("Unknown job", 404)

        approval = conn.execute(text("""
            SELECT id AS approval_id, job_id, step_id, repo, branch, commit_sha, command, decision, decided_at, created_at
            FROM approvals
            WHERE id = :approval_id
            FOR UPDATE
        """), {"approval_id": approval_id}).mappings().first()
        if approval is None or approval["job_id"] != job_id:
            raise ApprovalError("Approval not found for this job.", 404)

        step_row = conn.execute(text("""
            SELECT id, status FROM job_steps WHERE id = :step_id FOR UPDATE
        """), {"step_id": approval["step_id"]}).mappings().first()
        if step_row is None:
            raise ApprovalError("Approval step record missing.", 409)

        recorded_decision = approval["decision"]
        if recorded_decision != "PENDING":
            if recorded_decision == decision:
                # Idempotent retry: preserve exact original decision, timestamp, and states without extra events.
                return _format_approval_row({
                    **approval,
                    "job_status": job_row["status"],
                    "step_status": step_row["status"],
                }), False
            raise ApprovalError(
                f"Approval has already been decided as {recorded_decision} at {approval['decided_at'].isoformat()}.",
                409,
            )

        if job_row["status"] != JobState.AWAITING_APPROVAL.value or step_row["status"] != "AWAITING_APPROVAL":
            raise ApprovalError(
                f"Cannot record decision while job status is {job_row['status']} and step status is {step_row['status']}.",
                409,
            )

        next_job_status = JobState.APPROVED.value if decision == "APPROVED" else JobState.CANCELLED.value
        next_step_status = "APPROVED" if decision == "APPROVED" else "CANCELLED"

        decided_at = conn.scalar(text("""
            UPDATE approvals
            SET decision = :decision, decided_at = now()
            WHERE id = :approval_id AND decision = 'PENDING'
            RETURNING decided_at
        """), {"decision": decision, "approval_id": approval_id})

        conn.execute(text("""
            UPDATE job_steps SET status = :step_status WHERE id = :step_id
        """), {"step_status": next_step_status, "step_id": step_row["id"]})

        conn.execute(text("""
            UPDATE jobs
            SET status = :job_status,
                execution_dispatch_pending = :execution_pending
            WHERE id = :job_id
        """), {
            "job_status": next_job_status,
            "execution_pending": decision == "APPROVED" and os.path.isabs(approval["repo"]),
            "job_id": job_id,
        })

        if decision == "APPROVED":
            conn.execute(text("""
                INSERT INTO execution_receipts (
                    id, job_id, approval_id, step_id, repo, branch, commit_sha, command, status
                ) VALUES (
                    :id, :job_id, :approval_id, :step_id, :repo, :branch, :commit_sha, :command, 'PENDING'
                ) ON CONFLICT (job_id) DO NOTHING
            """), {
                "id": uuid4(), "job_id": job_id, "approval_id": approval_id,
                "step_id": step_row["id"], "repo": approval["repo"],
                "branch": approval["branch"], "commit_sha": approval["commit_sha"],
                "command": approval["command"],
            })

        append_event(conn, job_id, next_job_status, {
            "approval_id": str(approval_id),
            "step_id": int(step_row["id"]),
            "decision": decision,
            "decided_at": decided_at.isoformat(),
            "repo": approval["repo"],
            "branch": approval["branch"],
            "commit_sha": approval["commit_sha"],
            "command": approval["command"],
        })

        return _format_approval_row({
            **approval,
            "decision": decision,
            "decided_at": decided_at,
            "job_status": next_job_status,
            "step_status": next_step_status,
        }), True
