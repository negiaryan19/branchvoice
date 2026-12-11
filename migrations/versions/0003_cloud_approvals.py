"""Add commit-pinned cloud approvals table and recover valid 0002 pending approvals."""

from alembic import op

revision = "0003"
down_revision = "0002"


def upgrade():
    op.execute("""
        CREATE TABLE approvals (
            id uuid PRIMARY KEY,
            job_id uuid NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
            step_id bigint NOT NULL UNIQUE REFERENCES job_steps(id) ON DELETE CASCADE,
            repo text NOT NULL,
            branch text NOT NULL,
            commit_sha text NOT NULL CHECK (commit_sha ~ '^([0-9a-f]{40}|[0-9a-f]{64})$'),
            command text NOT NULL CHECK (length(btrim(command)) > 0),
            decision text NOT NULL DEFAULT 'PENDING' CHECK (decision IN ('PENDING', 'APPROVED', 'REJECTED')),
            decided_at timestamptz,
            created_at timestamptz NOT NULL DEFAULT now()
        )
    """)
    op.create_index("ix_approvals_job_id", "approvals", ["job_id"])

    # Enforce snapshot immutability and single-decision finality inside PostgreSQL.
    op.execute("""
        CREATE FUNCTION prevent_approval_mutation() RETURNS trigger AS $$
        BEGIN
            IF NEW.id IS DISTINCT FROM OLD.id
               OR NEW.job_id IS DISTINCT FROM OLD.job_id
               OR NEW.step_id IS DISTINCT FROM OLD.step_id
               OR NEW.repo IS DISTINCT FROM OLD.repo
               OR NEW.branch IS DISTINCT FROM OLD.branch
               OR NEW.commit_sha IS DISTINCT FROM OLD.commit_sha
               OR NEW.command IS DISTINCT FROM OLD.command
               OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
                RAISE EXCEPTION 'Approval snapshot fields are immutable';
            END IF;
            IF OLD.decision <> 'PENDING' THEN
                RAISE EXCEPTION 'Approval decision is final once decided';
            END IF;
            RETURN NEW;
        END;
        $$ LANGUAGE plpgsql
    """)
    op.execute("""
        CREATE TRIGGER trg_approvals_immutable
        BEFORE UPDATE ON approvals
        FOR EACH ROW
        EXECUTE FUNCTION prevent_approval_mutation()
    """)

    # Recover pending approvals for 0002 jobs only when all recorded evidence is complete.
    # Legacy waiting jobs missing command or full SHA remain unbackfilled so reads reject them explicitly.
    op.execute("""
        INSERT INTO approvals (id, job_id, step_id, repo, branch, commit_sha, command, decision, created_at)
        SELECT
            gen_random_uuid(),
            j.id,
            s.id,
            btrim(j.repo_context_json->>'repo'),
            btrim(j.repo_context_json->>'branch'),
            ev.commit_sha,
            btrim(ev.command),
            'PENDING',
            ev.created_at
        FROM jobs j
        JOIN job_steps s
          ON s.job_id = j.id
         AND s.status = 'AWAITING_APPROVAL'
        JOIN LATERAL (
            SELECT
                e.payload_json->>'command' AS command,
                COALESCE(
                    NULLIF(btrim(e.payload_json->>'commit_sha'), ''),
                    NULLIF(btrim(j.repo_context_json->>'commit_sha'), '')
                ) AS commit_sha,
                e.created_at
            FROM job_events e
            WHERE e.job_id = j.id
              AND e.event_type = 'AWAITING_APPROVAL'
            ORDER BY e.event_id DESC
            LIMIT 1
        ) ev ON true
        WHERE j.status = 'AWAITING_APPROVAL'
          AND length(btrim(COALESCE(j.repo_context_json->>'repo', ''))) > 0
          AND length(btrim(COALESCE(j.repo_context_json->>'branch', ''))) > 0
          AND ev.commit_sha ~ '^([0-9a-f]{40}|[0-9a-f]{64})$'
          AND length(btrim(COALESCE(ev.command, ''))) > 0
        ON CONFLICT (step_id) DO NOTHING
    """)


def downgrade():
    op.execute("DROP TRIGGER IF EXISTS trg_approvals_immutable ON approvals")
    op.execute("DROP FUNCTION IF EXISTS prevent_approval_mutation()")
    op.drop_index("ix_approvals_job_id", table_name="approvals")
    op.drop_table("approvals")
