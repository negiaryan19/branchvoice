# BranchVoice Durable Persistence & Execution Architecture (Phase 4.2A + 4.2B)

PostgreSQL is the authoritative source of durable execution state (`migrations/versions/0005` → `0008`). Redis is transport and best-effort wake-up notification only (`task_ignore_result=True`). Local SQLite (`AgentStore`) remains independent and functional for single-user desktop workflows.

## Component Map

- **`backend/cloud/agent_states.py`** — Formal execution state machine (`ALLOWED_RUN_TRANSITIONS`, `TERMINAL_RUN_STATES`, `validate_run_transition()`).
- **`backend/cloud/postgres_agent_store.py`** — `PostgresAgentStore` (SQLAlchemy 2.0 Core + `psycopg` v3): owner-scoped queries, `FOR UPDATE` row locking, `state_version` optimistic locking, `lease_token` fencing, `enqueue_outbox()`, `mark_outbox_published()`, `fail_outbox_attempt()`, `requeue_failed_outbox()`, `record_worker_heartbeat()`, `renew_run_lease()`, `schedule_retry_tx()`, `retry_run_tx()`, `run_recovery_sweep()`, idempotent `budget_ledger` keys, and tool/model call limits.
- **`backend/cloud/celery_app.py`** — JSON-only Celery worker app (`task_serializer="json"`, `accept_content=["json"]`, no pickle) with queues `celery`, `agent`, `recovery`.
  - Coherent timeout ladder: `DEFAULT_LEASE_SECONDS=30s` (renewed every `10s`) < `task_soft_time_limit=90s` < `task_time_limit=120s` < `visibility_timeout=300s`.
  - `task_acks_late=True` and `task_reject_on_worker_lost=True` improve crash durability (at-least-once delivery); PostgreSQL leases and idempotent checkpoints prevent duplicate confirmed side effects.
  - `worker_process_init` disposes inherited SQLAlchemy pools; `worker_ready`/`worker_shutting_down` record real `worker_heartbeats`.
- **`backend/cloud/agent_tasks.py`** — Real PostgreSQL-backed `branchvoice.agent.execute_run` and `branchvoice.agent.recovery_sweep`. Fails closed with `CloudAgentBackendUnavailableError` when `DATABASE_URL` is empty or non-PostgreSQL. Messages carry only `{run_id, owner_id, topic}` — never prompts, credentials, or sensitive tool arguments.
- **`backend/cloud/dispatch.py`** — Transactional outbox dispatcher claiming committed `agent_outbox` rows via `FOR UPDATE SKIP LOCKED`, publishing to Redis **strictly outside any open PostgreSQL transaction**, then recording `DELIVERED` or bounded exponential-backoff retry (`FAILED` once `attempts >= max_attempts`). Also continues serving legacy `jobs` rows.
- **`backend/cloud/supervisor.py`** — Multi-instance-safe recovery supervisor running `run_recovery_sweep()` (`--once` or interval loop) to reclaim expired leases, expired outbox claims, overdue approvals, run deadlines, due `RETRY_SCHEDULED` runs, and stranded `QUEUED` runs, while surfacing `UNKNOWN_OUTCOME` intents and unsettled budget reservations without auto-retrying or auto-releasing them.
- **`backend/cloud/agent_app.py`** — Dedicated FastAPI entrypoint for Docker Compose (`agent-api` on port `8801`), leaving `backend/main.py`'s loopback-only guard intact.
- **`backend/cloud/health.py`** — Bounded live probes checking liveness, Docker socket, PostgreSQL connectivity + Alembic head (`0008`), Redis `PING`, real `worker_heartbeats` (`celery`, `dispatcher`, `supervisor`), task registration, and `agent_outbox` backlog without leaking credentials or URLs.

## Database Migrations (`0006` → `0007` → `0008`)

1. **`0006_durable_agent_store.py`** — Added conversations, messages, tool invocations, checkpoints, error records, audit events, optimistic `state_version`, `lease_token`, full approval immutability trigger, and composite FKs on new `0006` tables.
2. **`0007_legacy_composite_tenant_fks.py`** — Audits all 7 legacy `0005` tables (`agent_steps`, `agent_events`, `agent_approvals`, `agent_receipts`, `budget_ledger`, `provider_intents`, `agent_outbox`) and aborts with diagnostics if any cross-owner or cross-run rows exist; adds `uq_agent_steps_id_run_owner`; enforces composite `(run_id, owner_id)` and `(step_id, run_id, owner_id)` FKs via `NOT VALID` → `VALIDATE CONSTRAINT`; drops redundant single-column parent FKs.
3. **`0008_durable_execution_runtime.py`** — Adds `agent_runs` (`deadline_at`, `max_attempts`, `tool_calls_used`, `max_tool_calls`, `model_calls_used`, `max_model_calls`, `ix_agent_runs_recovery`), `agent_outbox.published_at` + `ix_agent_outbox_failed`, `budget_ledger.idempotency_key` (`uq_budget_ledger_owner_idem`), and `worker_heartbeats`.

### Rollback Behavior
- `alembic downgrade 0007`: drops `worker_heartbeats`, budget idempotency column/constraint, outbox `published_at`/index, and `agent_runs` Phase 4.2B columns/index.
- `alembic downgrade 0006`: restores legacy single-column `ON DELETE CASCADE` FKs across the 7 legacy `0005` tables, drops composite FKs, and drops `uq_agent_steps_id_run_owner`.
- `alembic downgrade 0005`: reverses `0006` (drops Milestone A history tables).
- Always run downgrades only on disposable databases or after taking a verified backup.

## Known Boundaries
- **Database fencing vs third-party HTTP:** `lease_token` fencing rejects stale workers inside PostgreSQL, but cannot retract an external HTTP request already transmitted before a worker stalled.
- **Mock provider vs live services:** Integration tests use a deterministic persistent-ledger mock external provider; real third-party idempotency guarantees vary by provider.
- **Local AI / zero-cost demo compatibility:** Default local mode uses deterministic `rules` (`$0` API cost). Future Ollama / local Whisper adapters plug cleanly into the planner and `pricing.py` seam without changing execution durability or policy gates.
