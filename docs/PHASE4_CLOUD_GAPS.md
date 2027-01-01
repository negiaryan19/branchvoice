# Phase 4 Cloud Implementation Gaps & Status (PR #18 + Phase 4.2B)

This file tracks what is **verified against real local infrastructure** versus what remains **out of scope / pending** for Phase 4.3+.

## Milestone A — PostgreSQL `AgentStore` & Migration `0006` (PR #18, currently `open`)

Status: **Implemented & verified (`14/14` real Docker PostgreSQL `16.16`; `0006 → 0005 → 0006` verified).**
- `backend/cloud/postgres_agent_store.py`, `backend/cloud/agent_states.py`, `migrations/versions/0006_durable_agent_store.py`, `backend/agent_api.py`.

## Milestone B — Composite Tenant FKs (`0007`), Runtime Schema (`0008`), Redis + Celery + Outbox + Recovery

Status: **Implemented & verified locally against real Docker PostgreSQL `16.16` + Redis `7.4.12` + real Celery worker/dispatcher/supervisor (`26/26` cloud tests passing; `docker compose config --quiet` OK).**
- **Migration `0007_legacy_composite_tenant_fks.py`:** Audits legacy `0005` tables (aborts cleanly with diagnostics if mismatches exist; never silently deletes/repairs), adds `uq_agent_steps_id_run_owner`, applies validated composite FKs (`NOT VALID` → `VALIDATE CONSTRAINT`) across all 7 legacy `0005` tables (`agent_steps`, `agent_events`, `agent_approvals`, `agent_receipts`, `budget_ledger`, `provider_intents`, `agent_outbox`), and drops redundant single-column parent FKs.
- **Migration `0008_durable_execution_runtime.py`:** Adds `deadline_at`, `max_attempts`, `tool_calls_used`, `max_tool_calls`, `model_calls_used`, `max_model_calls`, `agent_outbox.published_at`, `budget_ledger.idempotency_key` (`UNIQUE (owner_id, idempotency_key)`), and `worker_heartbeats`.
- **Celery + Outbox + Supervisor:** `backend/cloud/celery_app.py` (JSON-only, `task_acks_late=True`, `task_reject_on_worker_lost=True`, `worker_prefetch_multiplier=1`, `task_ignore_result=True`, `visibility_timeout=300s > task_time_limit=120s > task_soft_time_limit=90s > lease=30s`, queues `celery,agent,recovery`), `backend/cloud/agent_tasks.py` (PostgreSQL-only fail-closed execution + lease renewal thread + minimal `{run_id, owner_id, topic}` messages), `backend/cloud/dispatch.py` (publish strictly outside DB transactions + backoff/dead-letter), `backend/cloud/supervisor.py` (idempotent `FOR UPDATE SKIP LOCKED` recovery sweep), and `backend/cloud/agent_app.py` (dedicated Compose API entrypoint keeping `backend/main.py` loopback-only).
- **Zero-cost local demo mode:** Works end-to-end with `router_mode="rules"` and zero Anthropic/OpenAI/Gemini/Groq API keys. The planner and `pricing.py` remain compatible with local Ollama inference or future commercial providers in the next milestone.

## Remaining Limitations & Gaps (Phase 4.3+ / Not Yet Verified)

1. **Full 9-service Docker Compose stack (RESOLVED in `fix/phase-4-2b-final-readiness`):** All 9 services (`postgres`, `redis`, `migrate`, `cloud-api`, `agent-api`, `dispatcher`, `supervisor`, `worker`, `frontend`) now boot together cleanly; both `/api/v1/ready` and `/api/agent/ready` return `HTTP 200` on migration `0008`, and a real 15-step Playwright E2E test verified browser auth, worker kill/restart recovery, API restart persistence, cross-owner isolation, and logout revocation.
2. **Legacy `jobs` dispatch transaction boundary (P2):** `backend/cloud/dispatch.py` still calls `plan_job.apply_async` / `execute_approved_job.apply_async` inside `with engine.begin()` for the legacy `jobs` table (whereas `agent_outbox` publishes strictly outside any DB transaction).
3. **Additional P2/P3 hardening deferred:** `finish_external_dispatch` lacks an explicit `status IN ('DISPATCHED','UNKNOWN_OUTCOME')` predicate (`agent_receipts.step_id` `UNIQUE` prevents duplicate receipts); `POST /api/agent/tasks` has no client `idempotency_key`; `cloud-api`, `dispatcher`, `supervisor`, and `worker` lack Compose-level `healthcheck` blocks (readiness relies on PostgreSQL heartbeats); `decide_approval_tx` repeats lock checks without redundant `owner_id`/`run_id` predicates on a few post-lock `UPDATE ... WHERE token = :tok` statements.
4. **Real external providers:** External webhook delivery defaults to fail-closed disabled local mode; mock external ledger tests verify unknown-outcome reconciliation logic, **not** exactly-once guarantees for arbitrary real third-party APIs.
5. **Database fencing boundary:** Lease tokens reject stale workers inside PostgreSQL, but cannot prevent a third-party HTTP service from accepting a request already sent on the wire before a worker stalled.
6. **GitHub Actions CI (IMPLEMENTED in Phase 4.3A):** Added [`.github/workflows/ci.yml`](../.github/workflows/ci.yml) with 6 parallel SHA-pinned jobs (`backend-quality`, `eval-gate`, `cloud-integration`, `docker-compose-e2e`, `frontend-ci`, `security-hygiene`) plus `ci-summary`. See [`docs/CI.md`](CI.md) and [`docs/TESTING.md`](TESTING.md).
7. **Local AI & voice recognition:** Local Ollama inference, offline Whisper/MLX speech recognition, physical microphone EN/Hinglish WER, and capped live Claude evals remain `UNTESTED` / next milestone.
8. **Production cloud hosting:** Local Docker Compose is **not** a certified 24×7 production cloud deployment (TLS termination, managed backups, secret manager, alerting, and HA remain outside Phase 4.2B).
