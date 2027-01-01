"""Add durable Phase 4.2B runtime columns, budget idempotency, and worker heartbeats.

Additive migration preserving 0001-0007 cleanly. Note: migrations/env.py wraps each
upgrade in a transaction (`engine.begin()`); new CHECK constraints are added as named
NOT VALID constraints and then validated. For very large production tables, split
validation into a separate autocommit migration phase using `autocommit_block()`.
"""
from __future__ import annotations

from alembic import op

revision = "0008"
down_revision = "0007"

_RUN_CHECKS = (
    ("ck_agent_runs_max_attempts", "max_attempts >= 1"),
    ("ck_agent_runs_tool_calls_used", "tool_calls_used >= 0"),
    ("ck_agent_runs_max_tool_calls", "max_tool_calls >= 1"),
    ("ck_agent_runs_model_calls_used", "model_calls_used >= 0"),
    ("ck_agent_runs_max_model_calls", "max_model_calls >= 1"),
)


def upgrade() -> None:
    op.execute("""
        ALTER TABLE agent_runs
            ADD COLUMN deadline_at bigint,
            ADD COLUMN max_attempts integer NOT NULL DEFAULT 3,
            ADD COLUMN tool_calls_used integer NOT NULL DEFAULT 0,
            ADD COLUMN max_tool_calls integer NOT NULL DEFAULT 20,
            ADD COLUMN model_calls_used integer NOT NULL DEFAULT 0,
            ADD COLUMN max_model_calls integer NOT NULL DEFAULT 5
    """)
    for name, expr in _RUN_CHECKS:
        op.execute(f"ALTER TABLE agent_runs ADD CONSTRAINT {name} CHECK ({expr}) NOT VALID")
        op.execute(f"ALTER TABLE agent_runs VALIDATE CONSTRAINT {name}")
    op.create_index(
        "ix_agent_runs_recovery",
        "agent_runs",
        ["status", "retry_at", "lease_expires_at"],
    )

    op.execute("ALTER TABLE agent_outbox ADD COLUMN published_at bigint")
    op.create_index("ix_agent_outbox_failed", "agent_outbox", ["status", "updated_at"])

    op.execute("ALTER TABLE budget_ledger ADD COLUMN idempotency_key text")
    op.create_unique_constraint(
        "uq_budget_ledger_owner_idem",
        "budget_ledger",
        ["owner_id", "idempotency_key"],
    )

    op.execute("""
        CREATE TABLE worker_heartbeats (
            worker_id text PRIMARY KEY,
            kind text NOT NULL CHECK (kind IN ('celery', 'dispatcher', 'supervisor')),
            status text NOT NULL DEFAULT 'ONLINE' CHECK (status IN ('ONLINE', 'DRAINING', 'OFFLINE')),
            registered_tasks_json jsonb NOT NULL DEFAULT '[]',
            last_heartbeat_at bigint NOT NULL,
            started_at bigint NOT NULL,
            metadata_json jsonb NOT NULL DEFAULT '{}'
        )
    """)
    op.create_index(
        "ix_worker_heartbeats_kind_ts",
        "worker_heartbeats",
        ["kind", "last_heartbeat_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_worker_heartbeats_kind_ts", table_name="worker_heartbeats")
    op.drop_table("worker_heartbeats")

    op.drop_constraint("uq_budget_ledger_owner_idem", "budget_ledger", type_="unique")
    op.execute("ALTER TABLE budget_ledger DROP COLUMN idempotency_key")

    op.drop_index("ix_agent_outbox_failed", table_name="agent_outbox")
    op.execute("ALTER TABLE agent_outbox DROP COLUMN published_at")

    op.drop_index("ix_agent_runs_recovery", table_name="agent_runs")
    for name, _expr in _RUN_CHECKS:
        op.drop_constraint(name, "agent_runs", type_="check")
    op.execute("""
        ALTER TABLE agent_runs
            DROP COLUMN max_model_calls,
            DROP COLUMN model_calls_used,
            DROP COLUMN max_tool_calls,
            DROP COLUMN tool_calls_used,
            DROP COLUMN max_attempts,
            DROP COLUMN deadline_at
    """)
