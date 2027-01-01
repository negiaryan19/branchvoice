# BranchVoice Durable Persistence Architecture (Phase 4.2 · Milestone A)

PostgreSQL is the authoritative source of durable execution state for cloud deployments (`migrations/versions/0005_agent_engine.py` + `0006_durable_agent_store.py`). Local SQLite (`AgentStore`) remains supported and independent for single-user desktop workflows.

## Component Map

- **`backend/cloud/agent_states.py`** — Formal execution state machine (`ALL_RUN_TRANSITIONS`, `TERMINAL_RUN_STATES`, `validate_run_transition()`).
  - Compatibility mapping: `CREATED`/`QUEUED` → `QUEUED`, `WAITING_APPROVAL` → `AWAITING_APPROVAL`, `SUCCEEDED` → `VERIFIED`, `RECONCILIATION_REQUIRED` → `RECONCILING`.
- **`backend/cloud/postgres_agent_store.py`** — `PostgresAgentStore` (SQLAlchemy 2.0 Core + `psycopg` v3), providing full parity with SQLite `AgentStore` plus durable conversations, messages, tool invocations, checkpoints, error records, and audit events.
- **`backend/cloud/agent_store.py`** — SQLite `AgentStore` updated with the same database-agnostic orchestration seam (`claim_run_lease`, `save_planned_steps`, `execute_allow_step_tx`, `open_approval_tx`, `decide_approval_tx`, `reconcile_intent_tx`, etc.) and idempotent column upgrades via `PRAGMA table_info`.
- **`backend/cloud/agent_engine.py`** — Database-agnostic multi-step orchestrator delegating all persistence through the store seam with fencing `lease_token` propagation.
- **`backend/agent_api.py`** — Selects `PostgresAgentStore` when `DATABASE_URL` uses `postgresql://` or `postgresql+psycopg://` (normalizing plain `postgresql://` to `postgresql+psycopg://`), otherwise defaults to local SQLite `AgentStore`. Disables unauthenticated `POST /api/agent/owners` and anonymous `POST /api/agent/session` bootstrap on PostgreSQL unless `BRANCHVOICE_ALLOW_OPEN_OWNER_REGISTRATION=true`.
- **Multi-process restart safety:** `PostgresAgentStore.mark_restarted()` defaults to `allow_global_recovery=False` (reclaiming only expired leases), so FastAPI `lifespan` startup in a multi-process deployment never revokes live approvals or active leases belonging to other workers. Global recovery requires `allow_global_recovery=True` after all prior executors have stopped.

## Database Migration `0006_durable_agent_store.py`

Revises `0005` (`0001 -> 0005 -> 0006`) without modifying previously applied migrations.

### Key Schema Guarantees
1. **DB-level tenant isolation (partial across legacy `0005` tables):** Migration `0006` adds composite `UNIQUE (id, owner_id)` on `agent_runs`, `agent_steps`, and `agent_conversations`, and enforces composite foreign keys `(run_id, owner_id)`, `(step_id, owner_id)`, and `(conversation_id, owner_id)` on all **new** Milestone A child tables (`agent_conversation_messages`, `agent_tool_invocations`, `agent_checkpoints`, `agent_error_records`, `agent_audit_events`, and `agent_runs.conversation_id`). Existing `0005` child tables (`agent_steps`, `agent_events`, `agent_approvals`, `agent_receipts`, `budget_ledger`, `provider_intents`, `agent_outbox`) retain their separate `owner_id` and parent foreign keys from migration `0005` and rely on application-layer owner scoping until a follow-up migration replaces those constraints.
2. **Optimistic locking & stale-worker fencing:** `agent_runs` adds `state_version` (monotonic integer), `lease_token` (fencing token verified on every worker write), `transition_reason`, `attempt_count`, `retry_at`, and `conversation_id`.
3. **Full approval snapshot immutability:** `agent_approvals` adds `target_title`, `policy_version`, `resource_version`, `decision_reason`, and `idempotency_key` (`UNIQUE (owner_id, idempotency_key)`). Trigger `prevent_agent_approval_mutation()` rejects mutation of every snapshot field (even while `PENDING`) and blocks any update once `OLD.decision <> 'PENDING'`.
4. **Monotonic event cursor safety:** Writers lock the parent `agent_runs` row (`SELECT ... FOR UPDATE`) before allocating `agent_events.event_id`, ensuring same-run transactions commit in cursor order.
5. **Fixed-point budget accounting:** `numeric(14,6)` columns in PostgreSQL convert cleanly to/from integer micro-USD (`1 USD = 1_000_000 micros`) with `SELECT ... FOR UPDATE` on `agent_runs`.
6. **External write reconciliation:** `provider_intents` persists intent before dispatch; uncertain outcomes move to `UNKNOWN_OUTCOME` / `RECONCILING` and block blind retry. PostgreSQL transactions never claim atomicity with third-party HTTP APIs.

### Rollback Behavior
- `alembic downgrade 0005`: Drops outbox readiness columns, restores the `0005` approval trigger body and drops Milestone A approval columns, drops `agent_audit_events`, `agent_error_records`, `agent_checkpoints`, `agent_tool_invocations`, `agent_conversation_messages`, converts any `RETRY_SCHEDULED`/`CANCELLATION_REQUESTED`/`TIMED_OUT` rows to `INTERRUPTED`, restores `0005` `agent_runs.status` CHECK constraint, drops new `agent_runs` columns, drops `agent_conversations`, and drops composite unique keys.
- Run rollback only on disposable databases or after taking a verified backup; dropping new tables deletes Milestone A history rows.

## Scope Boundary (Milestone B Pending)
- Live Redis + Celery worker execution, transactional outbox dispatcher loop, lease heartbeat/reclaim daemon, and multi-container Docker failure-injection demos belong to **Milestone B**. `backend/cloud/agent_tasks.py` intentionally remains fail-closed (`CloudAgentBackendUnavailableError`) in Milestone A.
