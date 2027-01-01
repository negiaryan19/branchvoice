"""Enforce composite tenant foreign keys across legacy 0005 agent tables.

Addresses the residual defense-in-depth limitation documented in PR #18 closure:
migration 0006 added composite (run_id, owner_id) / (step_id, owner_id) FKs only
on new 0006 tables. This migration audits existing data (failing explicitly with
diagnostics if any cross-owner or cross-run rows exist), adds composite parent FKs
using NOT VALID -> VALIDATE CONSTRAINT, and drops redundant single-column parent FKs.
"""
from __future__ import annotations

from alembic import op
from sqlalchemy import text

revision = "0007"
down_revision = "0006"

_RUN_SCOPED_TABLES = (
    ("agent_steps", "fk_agent_steps_run_owner"),
    ("agent_events", "fk_agent_events_run_owner"),
    ("agent_approvals", "fk_agent_approvals_run_owner"),
    ("agent_receipts", "fk_agent_receipts_run_owner"),
    ("budget_ledger", "fk_budget_ledger_run_owner"),
    ("provider_intents", "fk_provider_intents_run_owner"),
    ("agent_outbox", "fk_agent_outbox_run_owner"),
)

_STEP_RUN_SCOPED_TABLES = (
    ("agent_approvals", "fk_agent_approvals_step_run_owner"),
    ("agent_receipts", "fk_agent_receipts_step_run_owner"),
    ("provider_intents", "fk_provider_intents_step_run_owner"),
)


def _audit_integrity() -> None:
    conn = op.get_bind()
    violations: list[str] = []
    for table, _fk_name in _RUN_SCOPED_TABLES:
        count = conn.execute(
            text(f"""
                SELECT COUNT(*)
                FROM {table} child
                LEFT JOIN agent_runs parent ON parent.id = child.run_id
                WHERE parent.id IS NULL OR parent.owner_id <> child.owner_id
            """)
        ).scalar_one()
        if count:
            violations.append(f"{table}: {count} row(s) with missing run or owner_id mismatch vs agent_runs")

    for table, _fk_name in _STEP_RUN_SCOPED_TABLES:
        count = conn.execute(
            text(f"""
                SELECT COUNT(*)
                FROM {table} child
                LEFT JOIN agent_steps step ON step.id = child.step_id
                WHERE step.id IS NULL
                   OR step.owner_id <> child.owner_id
                   OR step.run_id <> child.run_id
            """)
        ).scalar_one()
        if count:
            violations.append(
                f"{table}: {count} row(s) with missing step, owner_id mismatch, or run_id mismatch vs agent_steps"
            )

    if violations:
        details = "; ".join(violations)
        raise RuntimeError(
            "Migration 0007 aborted: cross-tenant or cross-run integrity violations detected "
            f"(no rows modified): {details}. Inspect and remediate explicitly before re-running upgrade."
        )


def _drop_single_col_fk(table: str, column: str, ref_table: str) -> None:
    op.execute(f"""
        DO $$
        DECLARE
            c record;
        BEGIN
            FOR c IN
                SELECT con.conname
                FROM pg_constraint con
                JOIN pg_attribute att
                  ON att.attrelid = con.conrelid
                 AND att.attnum = con.conkey[1]
                WHERE con.conrelid = '{table}'::regclass
                  AND con.contype = 'f'
                  AND con.confrelid = '{ref_table}'::regclass
                  AND array_length(con.conkey, 1) = 1
                  AND att.attname = '{column}'
            LOOP
                EXECUTE format('ALTER TABLE {table} DROP CONSTRAINT %I', c.conname);
            END LOOP;
        END $$;
    """)


def upgrade() -> None:
    _audit_integrity()

    # Preserve existing uq_agent_steps_id_owner (used by 0006 tables) and add (id, run_id, owner_id)
    # so approvals, receipts, and provider_intents cannot mix step_id from one run with another.
    op.create_unique_constraint(
        "uq_agent_steps_id_run_owner",
        "agent_steps",
        ["id", "run_id", "owner_id"],
    )

    for table, fk_name in _RUN_SCOPED_TABLES:
        op.execute(f"""
            ALTER TABLE {table}
                ADD CONSTRAINT {fk_name}
                FOREIGN KEY (run_id, owner_id)
                REFERENCES agent_runs(id, owner_id)
                ON DELETE CASCADE
                NOT VALID
        """)
        op.execute(f"ALTER TABLE {table} VALIDATE CONSTRAINT {fk_name}")
        _drop_single_col_fk(table, "run_id", "agent_runs")

    for table, fk_name in _STEP_RUN_SCOPED_TABLES:
        op.execute(f"""
            ALTER TABLE {table}
                ADD CONSTRAINT {fk_name}
                FOREIGN KEY (step_id, run_id, owner_id)
                REFERENCES agent_steps(id, run_id, owner_id)
                ON DELETE CASCADE
                NOT VALID
        """)
        op.execute(f"ALTER TABLE {table} VALIDATE CONSTRAINT {fk_name}")
        _drop_single_col_fk(table, "step_id", "agent_steps")


def downgrade() -> None:
    for table, fk_name in _STEP_RUN_SCOPED_TABLES:
        legacy_name = f"{table}_step_id_fkey"
        op.execute(f"""
            ALTER TABLE {table}
                ADD CONSTRAINT {legacy_name}
                FOREIGN KEY (step_id)
                REFERENCES agent_steps(id)
                ON DELETE CASCADE
                NOT VALID
        """)
        op.execute(f"ALTER TABLE {table} VALIDATE CONSTRAINT {legacy_name}")
        op.drop_constraint(fk_name, table, type_="foreignkey")

    for table, fk_name in _RUN_SCOPED_TABLES:
        legacy_name = f"{table}_run_id_fkey"
        op.execute(f"""
            ALTER TABLE {table}
                ADD CONSTRAINT {legacy_name}
                FOREIGN KEY (run_id)
                REFERENCES agent_runs(id)
                ON DELETE CASCADE
                NOT VALID
        """)
        op.execute(f"ALTER TABLE {table} VALIDATE CONSTRAINT {legacy_name}")
        op.drop_constraint(fk_name, table, type_="foreignkey")

    op.drop_constraint("uq_agent_steps_id_run_owner", "agent_steps", type_="unique")
