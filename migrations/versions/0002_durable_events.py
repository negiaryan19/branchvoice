"""Preserve event identities while widening the PostgreSQL sequence and its column."""

from alembic import op

revision = "0002"
down_revision = "0001"


def upgrade():
    op.execute("ALTER SEQUENCE job_events_id_seq AS bigint")
    op.execute("ALTER TABLE job_events ALTER COLUMN id TYPE bigint")
    op.execute("ALTER TABLE job_events RENAME COLUMN id TO event_id")
    op.create_index("ix_job_events_job_cursor", "job_events", ["job_id", "event_id"])
    op.execute("""
        ALTER TABLE job_steps
        ADD COLUMN risk_level text NOT NULL DEFAULT 'READ' CHECK (risk_level IN ('READ','WRITE')),
        ADD COLUMN external_marker text UNIQUE,
        ADD COLUMN retry_count integer NOT NULL DEFAULT 0 CHECK (retry_count >= 0)
    """)
    op.execute("""
        ALTER TABLE jobs
        ADD COLUMN input_mode text NOT NULL DEFAULT 'text' CHECK (input_mode IN ('text','voice')),
        ADD COLUMN repo_context_json jsonb NOT NULL DEFAULT '{}',
        ADD COLUMN total_tokens integer NOT NULL DEFAULT 0,
        ADD COLUMN estimated_cost_usd numeric(14,8) NOT NULL DEFAULT 0,
        ADD COLUMN dispatch_pending boolean NOT NULL DEFAULT false
    """)
    op.execute("CREATE INDEX ix_jobs_pending ON jobs (created_at) WHERE dispatch_pending")


def downgrade():
    op.drop_index("ix_jobs_pending")
    for col in ("dispatch_pending", "estimated_cost_usd", "total_tokens", "repo_context_json", "input_mode"):
        op.drop_column("jobs", col)
    for col in ("retry_count", "external_marker", "risk_level"):
        op.drop_column("job_steps", col)
    op.drop_index("ix_job_events_job_cursor")
    op.execute("ALTER TABLE job_events RENAME COLUMN event_id TO id")
    op.execute("ALTER TABLE job_events ALTER COLUMN id TYPE integer")
    op.execute("ALTER SEQUENCE job_events_id_seq AS integer")
