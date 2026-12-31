"""Phase 4.2 durable PostgreSQL AgentStore schema hardening.

Adds:
- Composite tenant-ownership keys (id, owner_id) for DB-level isolation.
- Explicit run state machine states, optimistic state_version, lease_token fencing,
  transition_reason, attempt_count, and retry_at.
- Conversations, messages, tool invocations, checkpoints, error records, and audit events.
- Hardened immutable approval snapshots (target_title, policy_version, resource_version,
  decision_reason, idempotency_key, and full-snapshot immutability trigger).
- Outbox idempotency/backoff readiness columns for Milestone B (Celery execution stays
  disabled in Milestone A).
"""

from alembic import op

revision = "0006"
down_revision = "0005"


def upgrade():
    # 1. Composite owner-scoped uniqueness keys for strict DB-level tenant isolation.
    op.create_unique_constraint("uq_agent_runs_id_owner", "agent_runs", ["id", "owner_id"])
    op.create_unique_constraint("uq_agent_steps_id_owner", "agent_steps", ["id", "owner_id"])

    # 2. Durable conversations and owner-isolated messages.
    op.execute("""
        CREATE TABLE agent_conversations (
            id uuid PRIMARY KEY,
            owner_id uuid NOT NULL REFERENCES owners(id) ON DELETE CASCADE,
            title text NOT NULL CHECK (length(btrim(title)) > 0),
            created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now(),
            UNIQUE (id, owner_id)
        )
    """)
    op.create_index("ix_agent_conversations_owner_updated", "agent_conversations", ["owner_id", "updated_at"])

    # 3. Extend agent_runs with state-machine columns, optimistic locking, fencing, and conversation link.
    op.execute("""
        ALTER TABLE agent_runs
            ADD COLUMN state_version integer NOT NULL DEFAULT 1 CHECK (state_version >= 1),
            ADD COLUMN transition_reason text NOT NULL DEFAULT '',
            ADD COLUMN attempt_count integer NOT NULL DEFAULT 0 CHECK (attempt_count >= 0),
            ADD COLUMN retry_at bigint,
            ADD COLUMN lease_token text,
            ADD COLUMN conversation_id uuid
    """)
    op.execute("""
        ALTER TABLE agent_runs
            ADD CONSTRAINT fk_agent_runs_conversation_owner
            FOREIGN KEY (conversation_id, owner_id)
            REFERENCES agent_conversations(id, owner_id)
            ON DELETE SET NULL (conversation_id)
    """)
    op.execute("""
        DO $$
        DECLARE
            c record;
        BEGIN
            FOR c IN
                SELECT conname FROM pg_constraint
                WHERE conrelid = 'agent_runs'::regclass
                  AND contype = 'c'
                  AND pg_get_constraintdef(oid) LIKE '%status%'
            LOOP
                EXECUTE format('ALTER TABLE agent_runs DROP CONSTRAINT %I', c.conname);
            END LOOP;
        END $$;
    """)
    op.execute("""
        ALTER TABLE agent_runs
            ADD CONSTRAINT ck_agent_runs_status CHECK (status IN (
                'QUEUED','PLANNING','RUNNING','PAUSED','AWAITING_APPROVAL',
                'RETRY_SCHEDULED','CANCELLATION_REQUESTED','RECONCILING',
                'VERIFIED','FAILED','CANCELLED','TIMED_OUT','INTERRUPTED'
            ))
    """)

    op.execute("""
        CREATE TABLE agent_conversation_messages (
            id bigserial PRIMARY KEY,
            conversation_id uuid NOT NULL,
            owner_id uuid NOT NULL REFERENCES owners(id) ON DELETE CASCADE,
            role text NOT NULL CHECK (role IN ('user', 'assistant', 'system', 'tool')),
            content text NOT NULL,
            run_id uuid,
            metadata_json jsonb NOT NULL DEFAULT '{}',
            created_at timestamptz NOT NULL DEFAULT now(),
            FOREIGN KEY (conversation_id, owner_id)
                REFERENCES agent_conversations(id, owner_id) ON DELETE CASCADE,
            FOREIGN KEY (run_id, owner_id)
                REFERENCES agent_runs(id, owner_id) ON DELETE SET NULL (run_id)
        )
    """)
    op.create_index("ix_agent_conv_messages_conv_id", "agent_conversation_messages", ["conversation_id", "id"])

    # 4. Tool invocations, explicit checkpoints, error records, and immutable audit trail.
    op.execute("""
        CREATE TABLE agent_tool_invocations (
            id uuid PRIMARY KEY,
            run_id uuid NOT NULL,
            step_id uuid NOT NULL,
            owner_id uuid NOT NULL REFERENCES owners(id) ON DELETE CASCADE,
            attempt integer NOT NULL CHECK (attempt >= 1),
            tool_name text NOT NULL,
            args_json jsonb NOT NULL DEFAULT '{}',
            idempotency_key text,
            status text NOT NULL CHECK (status IN ('STARTED', 'SUCCEEDED', 'FAILED', 'UNKNOWN_OUTCOME')),
            result_json jsonb,
            error text NOT NULL DEFAULT '',
            started_at timestamptz NOT NULL DEFAULT now(),
            finished_at timestamptz,
            UNIQUE (step_id, attempt),
            FOREIGN KEY (run_id, owner_id) REFERENCES agent_runs(id, owner_id) ON DELETE CASCADE,
            FOREIGN KEY (step_id, owner_id) REFERENCES agent_steps(id, owner_id) ON DELETE CASCADE
        )
    """)
    op.create_index("ix_agent_tool_invocations_owner_run", "agent_tool_invocations", ["owner_id", "run_id", "started_at"])

    op.execute("""
        CREATE TABLE agent_checkpoints (
            id bigserial PRIMARY KEY,
            run_id uuid NOT NULL,
            step_id uuid,
            owner_id uuid NOT NULL REFERENCES owners(id) ON DELETE CASCADE,
            seq integer NOT NULL CHECK (seq >= 1),
            state_version integer NOT NULL CHECK (state_version >= 1),
            checkpoint_json jsonb NOT NULL DEFAULT '{}',
            created_at timestamptz NOT NULL DEFAULT now(),
            UNIQUE (run_id, seq),
            FOREIGN KEY (run_id, owner_id) REFERENCES agent_runs(id, owner_id) ON DELETE CASCADE,
            FOREIGN KEY (step_id, owner_id) REFERENCES agent_steps(id, owner_id) ON DELETE SET NULL (step_id)
        )
    """)
    op.create_index("ix_agent_checkpoints_owner_run", "agent_checkpoints", ["owner_id", "run_id", "seq"])

    op.execute("""
        CREATE TABLE agent_error_records (
            id bigserial PRIMARY KEY,
            run_id uuid NOT NULL,
            step_id uuid,
            owner_id uuid NOT NULL REFERENCES owners(id) ON DELETE CASCADE,
            error_type text NOT NULL,
            classification text NOT NULL CHECK (classification IN ('TRANSIENT','PERMANENT','POLICY','TIMEOUT','RECONCILIATION')),
            message text NOT NULL,
            detail_json jsonb NOT NULL DEFAULT '{}',
            created_at timestamptz NOT NULL DEFAULT now(),
            FOREIGN KEY (run_id, owner_id) REFERENCES agent_runs(id, owner_id) ON DELETE CASCADE,
            FOREIGN KEY (step_id, owner_id) REFERENCES agent_steps(id, owner_id) ON DELETE SET NULL (step_id)
        )
    """)
    op.create_index("ix_agent_error_records_owner_run", "agent_error_records", ["owner_id", "run_id", "id"])

    op.execute("""
        CREATE TABLE agent_audit_events (
            id bigserial PRIMARY KEY,
            owner_id uuid NOT NULL REFERENCES owners(id) ON DELETE CASCADE,
            run_id uuid,
            step_id uuid,
            actor_type text NOT NULL CHECK (actor_type IN ('owner','worker','system','policy')),
            actor_id text NOT NULL DEFAULT '',
            action text NOT NULL,
            target_type text NOT NULL DEFAULT '',
            target_id text NOT NULL DEFAULT '',
            from_state text,
            to_state text,
            reason text NOT NULL DEFAULT '',
            metadata_json jsonb NOT NULL DEFAULT '{}',
            created_at timestamptz NOT NULL DEFAULT now(),
            FOREIGN KEY (run_id, owner_id) REFERENCES agent_runs(id, owner_id) ON DELETE SET NULL (run_id),
            FOREIGN KEY (step_id, owner_id) REFERENCES agent_steps(id, owner_id) ON DELETE SET NULL (step_id)
        )
    """)
    op.create_index("ix_agent_audit_events_owner_run", "agent_audit_events", ["owner_id", "run_id", "id"])

    # 5. Harden agent_approvals with target_title (parity with agent_store), policy/resource version,
    #    decision idempotency, and full snapshot immutability trigger.
    op.execute("""
        ALTER TABLE agent_approvals
            ADD COLUMN target_title text,
            ADD COLUMN policy_version text NOT NULL DEFAULT 'policy-v1',
            ADD COLUMN resource_version text,
            ADD COLUMN decision_reason text NOT NULL DEFAULT '',
            ADD COLUMN idempotency_key text
    """)
    op.create_unique_constraint(
        "uq_agent_approvals_owner_idem",
        "agent_approvals",
        ["owner_id", "idempotency_key"],
    )
    op.execute("""
        CREATE OR REPLACE FUNCTION prevent_agent_approval_mutation() RETURNS trigger AS $$
        BEGIN
            IF NEW.token IS DISTINCT FROM OLD.token
               OR NEW.run_id IS DISTINCT FROM OLD.run_id
               OR NEW.step_id IS DISTINCT FROM OLD.step_id
               OR NEW.owner_id IS DISTINCT FROM OLD.owner_id
               OR NEW.tool_name IS DISTINCT FROM OLD.tool_name
               OR NEW.target_label IS DISTINCT FROM OLD.target_label
               OR NEW.before_json IS DISTINCT FROM OLD.before_json
               OR NEW.after_json IS DISTINCT FROM OLD.after_json
               OR NEW.binding_hash IS DISTINCT FROM OLD.binding_hash
               OR NEW.estimated_cost_usd IS DISTINCT FROM OLD.estimated_cost_usd
               OR NEW.target_task_id IS DISTINCT FROM OLD.target_task_id
               OR NEW.target_title IS DISTINCT FROM OLD.target_title
               OR NEW.target_version IS DISTINCT FROM OLD.target_version
               OR NEW.resource_version IS DISTINCT FROM OLD.resource_version
               OR NEW.policy_version IS DISTINCT FROM OLD.policy_version
               OR NEW.expires_at IS DISTINCT FROM OLD.expires_at
               OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
                RAISE EXCEPTION 'Agent approval snapshot fields are immutable';
            END IF;
            IF OLD.decision <> 'PENDING' THEN
                RAISE EXCEPTION 'Agent approval decision is final once decided';
            END IF;
            RETURN NEW;
        END;
        $$ LANGUAGE plpgsql
    """)

    # 6. Additive outbox readiness columns (Milestone B consumes these; Celery stays disabled in A).
    op.execute("""
        ALTER TABLE agent_outbox
            ADD COLUMN idempotency_key text,
            ADD COLUMN last_error text NOT NULL DEFAULT '',
            ADD COLUMN next_attempt_at bigint,
            ADD COLUMN max_attempts integer NOT NULL DEFAULT 5 CHECK (max_attempts >= 1)
    """)
    op.create_unique_constraint("uq_agent_outbox_idem", "agent_outbox", ["idempotency_key"])
    op.create_index("ix_agent_outbox_pending_next", "agent_outbox", ["status", "next_attempt_at", "created_at"])


def downgrade():
    op.drop_index("ix_agent_outbox_pending_next", table_name="agent_outbox")
    op.drop_constraint("uq_agent_outbox_idem", "agent_outbox", type_="unique")
    op.execute("""
        ALTER TABLE agent_outbox
            DROP COLUMN max_attempts,
            DROP COLUMN next_attempt_at,
            DROP COLUMN last_error,
            DROP COLUMN idempotency_key
    """)

    op.execute("""
        CREATE OR REPLACE FUNCTION prevent_agent_approval_mutation() RETURNS trigger AS $$
        BEGIN
            IF NEW.token IS DISTINCT FROM OLD.token
               OR NEW.run_id IS DISTINCT FROM OLD.run_id
               OR NEW.step_id IS DISTINCT FROM OLD.step_id
               OR NEW.owner_id IS DISTINCT FROM OLD.owner_id
               OR NEW.binding_hash IS DISTINCT FROM OLD.binding_hash
               OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
                RAISE EXCEPTION 'Agent approval snapshot fields are immutable';
            END IF;
            IF OLD.decision <> 'PENDING' THEN
                RAISE EXCEPTION 'Agent approval decision is final once decided';
            END IF;
            RETURN NEW;
        END;
        $$ LANGUAGE plpgsql
    """)
    op.drop_constraint("uq_agent_approvals_owner_idem", "agent_approvals", type_="unique")
    op.execute("""
        ALTER TABLE agent_approvals
            DROP COLUMN idempotency_key,
            DROP COLUMN decision_reason,
            DROP COLUMN resource_version,
            DROP COLUMN policy_version,
            DROP COLUMN target_title
    """)

    for table in (
        "agent_audit_events",
        "agent_error_records",
        "agent_checkpoints",
        "agent_tool_invocations",
        "agent_conversation_messages",
    ):
        op.drop_table(table)

    op.drop_constraint("ck_agent_runs_status", "agent_runs", type_="check")
    op.drop_constraint("fk_agent_runs_conversation_owner", "agent_runs", type_="foreignkey")
    op.execute("""
        UPDATE agent_runs SET status = 'INTERRUPTED'
        WHERE status IN ('RETRY_SCHEDULED', 'CANCELLATION_REQUESTED', 'TIMED_OUT')
    """)
    op.execute("""
        ALTER TABLE agent_runs
            ADD CONSTRAINT agent_runs_status_check CHECK (status IN (
                'QUEUED','PLANNING','RUNNING','PAUSED','AWAITING_APPROVAL',
                'RECONCILING','VERIFIED','FAILED','CANCELLED','INTERRUPTED'
            ))
    """)
    op.execute("""
        ALTER TABLE agent_runs
            DROP COLUMN conversation_id,
            DROP COLUMN lease_token,
            DROP COLUMN retry_at,
            DROP COLUMN attempt_count,
            DROP COLUMN transition_reason,
            DROP COLUMN state_version
    """)

    op.drop_table("agent_conversations")
    op.drop_constraint("uq_agent_steps_id_owner", "agent_steps", type_="unique")
    op.drop_constraint("uq_agent_runs_id_owner", "agent_runs", type_="unique")
