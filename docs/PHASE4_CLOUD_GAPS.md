# Phase 4 Cloud Implementation Gaps (PR #16 & PR #17 Roadmap)

PR #15 hardens evaluation correctness, dependency health checks, generic English/Hinglish parsing, and Celery task registration **without** claiming live PostgreSQL/Celery cloud execution is finished.

## Milestone A — PostgreSQL `AgentStore` Adapter & Migration `0006` (Implemented in Phase 4.2 · Milestone A)

Status: **Implemented and verified against disposable PostgreSQL 17.12 (`13/13` integration tests passing; Alembic `0001 -> 0006 -> 0005 -> 0006` also verified on Docker PG 16).**
- `backend/cloud/postgres_agent_store.py` (`PostgresAgentStore`), `backend/cloud/agent_states.py`, `migrations/versions/0006_durable_agent_store.py`, and `tests/cloud/test_postgres_agent_store.py` now provide full durable PostgreSQL persistence, composite tenant FKs, full approval snapshot immutability trigger, stale-worker `lease_token` fencing, and optimistic `state_version` locking.
- `backend/cloud/agent_tasks.py` intentionally still fails closed with `CloudAgentBackendUnavailableError` until Milestone B wires real Celery worker execution.

## Milestone B — Multi-Container Celery + Redis + Dispatcher Integration (Next Milestone)

Current gap:
- `backend/cloud/celery_app.py` now explicitly includes and registers `branchvoice.agent.execute_run` on worker startup via `register_agent_task()`.
- Live broker delivery, worker crash/restart (`task_acks_late`, `task_reject_on_worker_lost`), `Last-Event-ID` SSE wake-ups across API + worker containers, and provider timeout reconciliation have **not** been verified against live Redis + Celery + PostgreSQL.

Scope for PR #17:
1. Wire `backend/cloud/dispatch.py` to claim `agent_outbox` rows via `FOR UPDATE SKIP LOCKED` and enqueue `branchvoice.agent.execute_run`.
2. Wire `execute_agent_run_impl` to instantiate `PostgresAgentStore` + `AgentEngine` and publish ordered Redis wake-ups post-commit.
3. Add Docker Compose integration tests proving worker kill/restart recovery, duplicate broker delivery idempotency, API restart during `AWAITING_APPROVAL` and `DISPATCHED` intent, and cross-user isolation across separate API and worker containers.
4. Do **not** begin Phase 5 (proactive cloud workflows) until PR #16 and PR #17 gates pass.
