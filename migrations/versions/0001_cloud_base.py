"""Cloud job baseline for the local-MVP repository."""

from alembic import op

revision = "0001"
down_revision = None


def upgrade():
    op.execute("""
        CREATE TABLE jobs (
            id uuid PRIMARY KEY, input_text text NOT NULL, status text NOT NULL,
            created_at timestamptz NOT NULL DEFAULT now()
        )
    """)
    op.execute("""
        CREATE TABLE job_events (
            id serial PRIMARY KEY, job_id uuid NOT NULL REFERENCES jobs(id),
            event_type text NOT NULL, payload_json jsonb NOT NULL DEFAULT '{}',
            created_at timestamptz NOT NULL DEFAULT now()
        )
    """)
    op.execute("""
        CREATE TABLE job_steps (
            id bigserial PRIMARY KEY, job_id uuid NOT NULL REFERENCES jobs(id),
            step_index integer NOT NULL, tool_name text NOT NULL, status text NOT NULL,
            UNIQUE (job_id, step_index)
        )
    """)


def downgrade():
    op.drop_table("job_steps")
    op.drop_table("job_events")
    op.drop_table("jobs")
