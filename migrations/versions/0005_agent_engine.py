"""Phase 4 durable agent engine tables, owner isolation, budget ledger, and outbox."""

from alembic import op

revision = "0005"
down_revision = "0004"


def upgrade():
    op.execute("""
        CREATE TABLE owners (
            id uuid PRIMARY KEY,
            username text NOT NULL UNIQUE CHECK (length(btrim(username)) > 0),
            token_hash text NOT NULL,
            token_salt text NOT NULL,
            created_at timestamptz NOT NULL DEFAULT now()
        )
    """)
    op.execute("""
        CREATE TABLE owner_sessions (
            session_id uuid PRIMARY KEY,
            owner_id uuid NOT NULL REFERENCES owners(id) ON DELETE CASCADE,
            token_hash text NOT NULL,
            token_salt text NOT NULL,
            expires_at bigint NOT NULL,
            revoked boolean NOT NULL DEFAULT false,
            created_at timestamptz NOT NULL DEFAULT now()
        )
    """)
    op.execute("""
        CREATE TABLE agent_tasks (
            id bigserial PRIMARY KEY,
            owner_id uuid NOT NULL REFERENCES owners(id) ON DELETE CASCADE,
            title text NOT NULL CHECK (length(btrim(title)) > 0),
            status text NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'completed')),
            version integer NOT NULL DEFAULT 1,
            created_at timestamptz NOT NULL DEFAULT now()
        )
    """)
    op.create_index("ix_agent_tasks_owner", "agent_tasks", ["owner_id", "id"])

    op.execute("""
        CREATE TABLE agent_runs (
            id uuid PRIMARY KEY,
            owner_id uuid NOT NULL REFERENCES owners(id) ON DELETE CASCADE,
            workflow_version text NOT NULL DEFAULT 'agent-v1',
            idempotency_key text,
            payload_hash text NOT NULL,
            prompt text NOT NULL,
            input_source text NOT NULL CHECK (input_source IN ('text', 'voice')),
            speech_provenance text NOT NULL DEFAULT 'text',
            router_mode text NOT NULL CHECK (router_mode IN ('rules', 'claude')),
            status text NOT NULL CHECK (status IN (
                'QUEUED','PLANNING','RUNNING','PAUSED','AWAITING_APPROVAL',
                'RECONCILING','VERIFIED','FAILED','CANCELLED','INTERRUPTED'
            )),
            budget_cap_usd numeric(14,6) NOT NULL DEFAULT 0,
            reserved_usd numeric(14,6) NOT NULL DEFAULT 0,
            settled_usd numeric(14,6) NOT NULL DEFAULT 0,
            infra_cost_usd numeric(14,6) NOT NULL DEFAULT 0,
            input_tokens integer NOT NULL DEFAULT 0,
            output_tokens integer NOT NULL DEFAULT 0,
            max_steps integer NOT NULL DEFAULT 5 CHECK (max_steps >= 1 AND max_steps <= 20),
            steps_completed integer NOT NULL DEFAULT 0,
            pause_requested boolean NOT NULL DEFAULT false,
            cancel_requested boolean NOT NULL DEFAULT false,
            lease_owner text,
            lease_expires_at bigint,
            summary text NOT NULL DEFAULT '',
            error text NOT NULL DEFAULT '',
            created_at bigint NOT NULL,
            updated_at bigint NOT NULL,
            UNIQUE (owner_id, idempotency_key)
        )
    """)
    op.create_index("ix_agent_runs_owner_created", "agent_runs", ["owner_id", "created_at"])

    op.execute("""
        CREATE TABLE agent_steps (
            id uuid PRIMARY KEY,
            run_id uuid NOT NULL REFERENCES agent_runs(id) ON DELETE CASCADE,
            owner_id uuid NOT NULL REFERENCES owners(id) ON DELETE CASCADE,
            step_index integer NOT NULL CHECK (step_index >= 0),
            tool_name text NOT NULL,
            args_json jsonb NOT NULL DEFAULT '{}',
            risk_level text NOT NULL CHECK (risk_level IN ('READ','LOCAL_WRITE','EXTERNAL_WRITE','DESTRUCTIVE')),
            policy text NOT NULL CHECK (policy IN ('ALLOW','ASK','DENY')),
            policy_reason text NOT NULL DEFAULT '',
            status text NOT NULL CHECK (status IN (
                'PLANNED','RUNNING','AWAITING_APPROVAL','RECONCILING',
                'VERIFIED','DENIED','FAILED','CANCELLED','SKIPPED'
            )),
            approval_binding text,
            untrusted_source boolean NOT NULL DEFAULT false,
            checkpoint_json jsonb NOT NULL DEFAULT '{}',
            evidence_json jsonb NOT NULL DEFAULT '[]',
            result_json jsonb,
            error text NOT NULL DEFAULT '',
            attempt integer NOT NULL DEFAULT 0,
            created_at bigint NOT NULL,
            updated_at bigint NOT NULL,
            UNIQUE (run_id, step_index)
        )
    """)
    op.execute("""
        CREATE TABLE agent_events (
            event_id bigserial PRIMARY KEY,
            run_id uuid NOT NULL REFERENCES agent_runs(id) ON DELETE CASCADE,
            owner_id uuid NOT NULL REFERENCES owners(id) ON DELETE CASCADE,
            event_type text NOT NULL,
            payload_json jsonb NOT NULL DEFAULT '{}',
            created_at bigint NOT NULL
        )
    """)
    op.create_index("ix_agent_events_cursor", "agent_events", ["run_id", "event_id"])

    op.execute("""
        CREATE TABLE agent_outbox (
            id bigserial PRIMARY KEY,
            run_id uuid NOT NULL REFERENCES agent_runs(id) ON DELETE CASCADE,
            owner_id uuid NOT NULL REFERENCES owners(id) ON DELETE CASCADE,
            topic text NOT NULL,
            payload_json jsonb NOT NULL DEFAULT '{}',
            status text NOT NULL DEFAULT 'PENDING' CHECK (status IN ('PENDING','CLAIMED','DELIVERED','FAILED')),
            worker_id text,
            lease_expires_at bigint,
            attempts integer NOT NULL DEFAULT 0,
            created_at bigint NOT NULL,
            updated_at bigint NOT NULL
        )
    """)
    op.create_index("ix_agent_outbox_status", "agent_outbox", ["status", "created_at"])

    op.execute("""
        CREATE TABLE agent_approvals (
            token text PRIMARY KEY,
            run_id uuid NOT NULL REFERENCES agent_runs(id) ON DELETE CASCADE,
            step_id uuid NOT NULL UNIQUE REFERENCES agent_steps(id) ON DELETE CASCADE,
            owner_id uuid NOT NULL REFERENCES owners(id) ON DELETE CASCADE,
            tool_name text NOT NULL,
            target_label text NOT NULL,
            before_json jsonb NOT NULL DEFAULT '{}',
            after_json jsonb NOT NULL DEFAULT '{}',
            binding_hash text NOT NULL,
            estimated_cost_usd numeric(14,6) NOT NULL DEFAULT 0,
            target_task_id bigint,
            target_version integer,
            expires_at bigint NOT NULL,
            decision text NOT NULL DEFAULT 'PENDING' CHECK (decision IN ('PENDING','APPROVED','REJECTED','EXPIRED','STALE','RESTART')),
            decided_at bigint,
            created_at bigint NOT NULL
        )
    """)
    op.execute("""
        CREATE TABLE agent_receipts (
            id bigserial PRIMARY KEY,
            run_id uuid NOT NULL REFERENCES agent_runs(id) ON DELETE CASCADE,
            step_id uuid NOT NULL UNIQUE REFERENCES agent_steps(id) ON DELETE CASCADE,
            owner_id uuid NOT NULL REFERENCES owners(id) ON DELETE CASCADE,
            tool_name text NOT NULL,
            source text NOT NULL,
            verified_json jsonb NOT NULL,
            binding_hash text,
            recorded_at bigint NOT NULL
        )
    """)
    op.execute("""
        CREATE TABLE budget_ledger (
            id bigserial PRIMARY KEY,
            run_id uuid NOT NULL REFERENCES agent_runs(id) ON DELETE CASCADE,
            owner_id uuid NOT NULL REFERENCES owners(id) ON DELETE CASCADE,
            entry_type text NOT NULL CHECK (entry_type IN ('RESERVE','SETTLE','RELEASE')),
            model text NOT NULL,
            amount_usd numeric(14,6) NOT NULL,
            input_tokens integer NOT NULL DEFAULT 0,
            output_tokens integer NOT NULL DEFAULT 0,
            note text NOT NULL DEFAULT '',
            created_at bigint NOT NULL
        )
    """)
    op.execute("""
        CREATE TABLE provider_intents (
            id uuid PRIMARY KEY,
            run_id uuid NOT NULL REFERENCES agent_runs(id) ON DELETE CASCADE,
            step_id uuid NOT NULL UNIQUE REFERENCES agent_steps(id) ON DELETE CASCADE,
            owner_id uuid NOT NULL REFERENCES owners(id) ON DELETE CASCADE,
            provider_idempotency_key text NOT NULL UNIQUE,
            destination text NOT NULL,
            payload_json jsonb NOT NULL,
            status text NOT NULL CHECK (status IN ('PENDING','DISPATCHED','CONFIRMED','UNKNOWN_OUTCOME','FAILED')),
            provider_ref text,
            detail text NOT NULL DEFAULT '',
            created_at bigint NOT NULL,
            updated_at bigint NOT NULL
        )
    """)

    op.execute("""
        CREATE FUNCTION prevent_agent_approval_mutation() RETURNS trigger AS $$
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
    op.execute("""
        CREATE TRIGGER trg_agent_approvals_immutable
        BEFORE UPDATE ON agent_approvals
        FOR EACH ROW
        EXECUTE FUNCTION prevent_agent_approval_mutation()
    """)


def downgrade():
    op.execute("DROP TRIGGER IF EXISTS trg_agent_approvals_immutable ON agent_approvals")
    op.execute("DROP FUNCTION IF EXISTS prevent_agent_approval_mutation()")
    for table in (
        "provider_intents",
        "budget_ledger",
        "agent_receipts",
        "agent_approvals",
        "agent_outbox",
        "agent_events",
        "agent_steps",
        "agent_runs",
        "agent_tasks",
        "owner_sessions",
        "owners",
    ):
        op.drop_table(table)
