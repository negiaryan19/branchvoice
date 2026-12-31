# Phase 4 Cloud Implementation Gaps (PR #16 & PR #17 Roadmap)

PR #15 hardens evaluation correctness, dependency health checks, generic English/Hinglish parsing, and Celery task registration **without** claiming live PostgreSQL/Celery cloud execution is finished.

## PR #16 — PostgreSQL `AgentStore` Adapter & Migration `0005` Online Verification

Current gap:
- `backend/cloud/agent_store.py` currently implements durable SQLite persistence (`local-durable-sqlite`).
- `migrations/versions/0005_agent_engine.py` defines the matching PostgreSQL schema and immutability trigger, but has **not** been executed online against a live PostgreSQL 16 instance.
- `backend/cloud/agent_tasks.py` fails closed with `CloudAgentBackendUnavailableError` even when `DATABASE_URL` points to PostgreSQL.

Scope for PR #16:
1. Implement `PostgresAgentStore` (SQLAlchemy Core / `psycopg` v3) matching `AgentStore` contracts using `SELECT ... FOR UPDATE`, `jsonb`, `numeric(14,6)` micro-USD accounting, and Postgres sequence cursors.
2. Run `alembic upgrade head` (`0001 -> 0005`) and `alembic downgrade 0004` / `upgrade head` against disposable PostgreSQL 16.
3. Prove two-owner isolation, concurrent budget reservations, immutable approval trigger enforcement, restart recovery, and rollback on Postgres.
4. Keep local SQLite mode (`backend/agent_api.py`) independent and functional.

## PR #17 — Multi-Container Celery + Redis + Dispatcher Integration

Current gap:
- `backend/cloud/celery_app.py` now explicitly includes and registers `branchvoice.agent.execute_run` on worker startup via `register_agent_task()`.
- Live broker delivery, worker crash/restart (`task_acks_late`, `task_reject_on_worker_lost`), `Last-Event-ID` SSE wake-ups across API + worker containers, and provider timeout reconciliation have **not** been verified against live Redis + Celery + PostgreSQL.

Scope for PR #17:
1. Wire `backend/cloud/dispatch.py` to claim `agent_outbox` rows via `FOR UPDATE SKIP LOCKED` and enqueue `branchvoice.agent.execute_run`.
2. Wire `execute_agent_run_impl` to instantiate `PostgresAgentStore` + `AgentEngine` and publish ordered Redis wake-ups post-commit.
3. Add Docker Compose integration tests proving worker kill/restart recovery, duplicate broker delivery idempotency, API restart during `AWAITING_APPROVAL` and `DISPATCHED` intent, and cross-user isolation across separate API and worker containers.
4. Do **not** begin Phase 5 (proactive cloud workflows) until PR #16 and PR #17 gates pass.
