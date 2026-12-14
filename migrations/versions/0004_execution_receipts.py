"""Add durable SHA-pinned execution receipts."""

from alembic import op
import sqlalchemy as sa

revision = "0004"
down_revision = "0003"


def upgrade():
    op.add_column("jobs", sa.Column(
        "execution_dispatch_pending", sa.Boolean(), nullable=False,
        server_default=sa.text("false"),
    ))
    op.create_index(
        "ix_jobs_execution_pending", "jobs", ["created_at"],
        postgresql_where=sa.text("execution_dispatch_pending"),
    )
    op.execute("""
        CREATE TABLE execution_receipts (
            id uuid PRIMARY KEY,
            job_id uuid NOT NULL UNIQUE REFERENCES jobs(id) ON DELETE CASCADE,
            approval_id uuid NOT NULL UNIQUE REFERENCES approvals(id) ON DELETE CASCADE,
            step_id bigint NOT NULL UNIQUE REFERENCES job_steps(id) ON DELETE CASCADE,
            repo text NOT NULL,
            branch text NOT NULL,
            commit_sha text NOT NULL CHECK (commit_sha ~ '^([0-9a-f]{40}|[0-9a-f]{64})$'),
            command text NOT NULL CHECK (length(btrim(command)) > 0),
            status text NOT NULL CHECK (status IN ('PENDING','RUNNING','COMPLETED','FAILED','STALE')),
            runner text,
            local_run_id text,
            exit_code integer,
            stdout text NOT NULL DEFAULT '',
            stderr text NOT NULL DEFAULT '',
            detail text NOT NULL DEFAULT '',
            created_at timestamptz NOT NULL DEFAULT now(),
            started_at timestamptz,
            finished_at timestamptz
        )
    """)
    op.create_index("ix_execution_receipts_status", "execution_receipts", ["status", "created_at"])


def downgrade():
    op.drop_index("ix_execution_receipts_status", table_name="execution_receipts")
    op.drop_table("execution_receipts")
    op.drop_index("ix_jobs_execution_pending", table_name="jobs")
    op.drop_column("jobs", "execution_dispatch_pending")
