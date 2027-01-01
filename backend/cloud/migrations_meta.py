"""Single shared source of truth for the expected PostgreSQL Alembic migration head.

Keep this module free of top-level optional cloud dependencies (such as SQLAlchemy)
so local SQLite-only environments can import EXPECTED_MIGRATION_HEAD and
EXPECTED_MIGRATION_LABEL safely.
"""

from __future__ import annotations

from typing import Any

EXPECTED_MIGRATION_HEAD = "0008"
EXPECTED_MIGRATION_LABEL = "0008_durable_execution_runtime"


def read_alembic_revisions(conn: Any) -> list[str]:
    """Return all recorded revision rows in alembic_version."""
    from sqlalchemy import text

    rows = conn.execute(text("SELECT version_num FROM alembic_version")).scalars().all()
    return [str(r) for r in rows if r is not None]


def is_expected_migration(conn: Any) -> tuple[bool, str | None]:
    """Fail-closed migration readiness check requiring exactly the expected head revision."""
    revisions = read_alembic_revisions(conn)
    if len(revisions) != 1:
        current = ",".join(sorted(revisions)) if revisions else None
        return False, current
    current = revisions[0]
    return current == EXPECTED_MIGRATION_HEAD, current
