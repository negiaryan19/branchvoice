"""Verify every required cloud runtime module imports cleanly inside the container image."""

from __future__ import annotations

import importlib
import os
import sys

REQUIRED_MODULES = (
    "backend.agent_api",
    "backend.checks",
    "backend.repository",
    "backend.sentinel",
    "backend.storage",
    "backend.cloud.agent_app",
    "backend.cloud.agent_engine",
    "backend.cloud.agent_states",
    "backend.cloud.agent_store",
    "backend.cloud.agent_tasks",
    "backend.cloud.api",
    "backend.cloud.celery_app",
    "backend.cloud.dispatch",
    "backend.cloud.health",
    "backend.cloud.logging_utils",
    "backend.cloud.migrations_meta",
    "backend.cloud.owner_cli",
    "backend.cloud.policy",
    "backend.cloud.postgres_agent_store",
    "backend.cloud.pricing",
    "backend.cloud.supervisor",
    "backend.cloud.tool_registry",
)


def check_imports(modules: tuple[str, ...] = REQUIRED_MODULES) -> list[str]:
    failures: list[str] = []
    for mod in modules:
        try:
            importlib.import_module(mod)
        except Exception as exc:
            failures.append(f"{mod}: {type(exc).__name__}: {exc}")
    return failures


def main() -> int:
    cwd = os.getcwd()
    if cwd not in sys.path:
        sys.path.insert(0, cwd)
    os.environ.setdefault("DATABASE_URL", "postgresql+psycopg://unused:unused@127.0.0.1:1/unused")
    os.environ.setdefault("REDIS_URL", "redis://127.0.0.1:1/0")
    extra = tuple(sys.argv[1:])
    targets = extra if extra else REQUIRED_MODULES
    failures = check_imports(targets)
    if failures:
        for item in failures:
            print(f"IMPORT FAILED: {item}", file=sys.stderr)
        return 1
    print(f"IMPORTS_OK ({len(targets)} modules verified)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
