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

1. **Docker Compose multi-container `up --build`:** `docker compose config --quiet` passed and real Docker `postgres:16-alpine` + `redis:7-alpine` + subprocess Celery/dispatcher/supervisor passed (`26/26`), **however** full `docker compose up --build` running all 7 containers together was not executed during this session to preserve local disk (`8.1Gi` free).
2. **Real external providers:** External webhook delivery defaults to fail-closed disabled local mode; mock external ledger tests verify unknown-outcome reconciliation logic, **not** exactly-once guarantees for arbitrary real third-party APIs.
3. **Database fencing boundary:** Lease tokens reject stale workers inside PostgreSQL, but cannot prevent a third-party HTTP service from accepting a request already sent on the wire before a worker stalled.
4. **GitHub Actions CI:** `.github/` workflows are still absent (tracked for Phase 4.3).
5. **Local AI & voice recognition:** Local Ollama inference, offline Whisper/MLX speech recognition, physical microphone EN/Hinglish WER, and capped live Claude evals remain `UNTESTED` / next milestone.
6. **Production cloud hosting:** Local Docker Compose is **not** a certified 24×7 production cloud deployment (TLS termination, managed backups, secret manager, alerting, and HA remain outside Phase 4.2B).
