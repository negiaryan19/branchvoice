"""PostgreSQL-backed durable AgentStore (migrations 0005 + 0006).

Uses SQLAlchemy 2.0 Core + psycopg v3 with:
- Strict owner/tenant isolation in every query and composite DB foreign keys.
- Explicit run state machine enforcement (`agent_states.validate_run_transition`).
- Optimistic locking (`state_version`) and stale-worker fencing (`lease_token`).
- Row-level locks (`SELECT ... FOR UPDATE`) for concurrent approvals, leases,
  monotonic `agent_events` cursor ordering, and shared budget reservations.
- Fixed-point `Decimal` <-> integer micro-USD conversion (`numeric(14,6)`).
- Full audit trail, tool invocations, checkpoints, error records, and conversations.
"""
from __future__ import annotations

import hashlib
import json
import secrets
import time
import uuid
from decimal import Decimal
from typing import Any

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.pool import NullPool

from .agent_states import TERMINAL_RUN_STATES, validate_run_transition
from .agent_store import (
    APPROVAL_TTL_SECONDS,
    DEFAULT_LEASE_SECONDS,
    MICROS,
    AgentStoreError,
    _json_dumps,
    hash_secret,
    micros_to_usd,
    usd_to_micros,
    verify_secret,
)
from .policy import POLICY_VERSION, compute_approval_binding


def _micros_to_decimal(micros: int) -> Decimal:
    return (Decimal(int(micros)) / Decimal(MICROS)).quantize(Decimal("0.000001"))


def _decimal_to_micros(value: Any) -> int:
    if value is None:
        return 0
    return int((Decimal(str(value)) * Decimal(MICROS)).to_integral_value())


def _ts_value(value: Any) -> int:
    if value is None:
        return 0
    if isinstance(value, (int, float)):
        return int(value)
    return int(value.timestamp())


def _parse_json(value: Any, default: Any) -> Any:
    if value is None:
        return default
    if isinstance(value, (dict, list)):
        return value
    return json.loads(value)


def _uuid_str(value: Any) -> str:
    return str(value) if value is not None else ""


def _validate_uuid(value: str, label: str = "identifier") -> str:
    try:
        return str(uuid.UUID(str(value)))
    except (ValueError, TypeError, AttributeError) as exc:
        raise AgentStoreError(f"Invalid {label}.", 404) from exc


def normalize_postgres_url(database_url: str) -> str:
    """Ensure unqualified postgresql:// URLs select the installed psycopg v3 driver."""
    clean = database_url.strip()
    lowered = clean.casefold()
    if lowered.startswith("postgresql://"):
        return "postgresql+psycopg://" + clean[len("postgresql://"):]
    if lowered.startswith("postgresql+psycopg://"):
        return clean
    raise ValueError("PostgresAgentStore requires a postgresql:// or postgresql+psycopg:// DATABASE_URL.")


class PostgresAgentStore:
    """Owner-isolated durable AgentStore backed by PostgreSQL (migrations 0005 + 0006)."""

    backend_name = "postgres-durable"

    def __init__(self, database_url: str, *, use_null_pool: bool = False):
        clean = normalize_postgres_url(database_url)
        self.database_url = clean
        kwargs: dict[str, Any] = {"pool_pre_ping": True}
        if use_null_pool:
            kwargs["poolclass"] = NullPool
        self.engine: Engine = create_engine(clean, **kwargs)

    def dispose(self) -> None:
        self.engine.dispose()

    # ---------- Internal Helpers (always lock run row before event insert) ----------
    def _lock_run(self, conn: Connection, owner_id: str, run_id: str):
        owner_uuid = _validate_uuid(owner_id, "owner_id")
        run_uuid = _validate_uuid(run_id, "run_id")
        return conn.execute(
            text("""SELECT * FROM agent_runs
                    WHERE id = :run_id AND owner_id = :owner_id
                    FOR UPDATE"""),
            {"run_id": run_uuid, "owner_id": owner_uuid},
        ).mappings().first()

    def _append_event(
        self,
        conn: Connection,
        run_id: str,
        owner_id: str,
        event_type: str,
        payload: dict[str, Any],
    ) -> int:
        # Caller holds FOR UPDATE lock on agent_runs(run_id) so event_id commits monotonically.
        row = conn.execute(
            text("""INSERT INTO agent_events(run_id, owner_id, event_type, payload_json, created_at)
                    VALUES (:run_id, :owner_id, :event_type, CAST(:payload AS jsonb), :ts)
                    RETURNING event_id"""),
            {
                "run_id": run_id,
                "owner_id": owner_id,
                "event_type": event_type,
                "payload": _json_dumps(payload),
                "ts": int(time.time()),
            },
        ).scalar_one()
        return int(row)

    def _record_audit(
        self,
        conn: Connection,
        *,
        owner_id: str,
        action: str,
        run_id: str | None = None,
        step_id: str | None = None,
        actor_type: str = "system",
        actor_id: str = "",
        target_type: str = "",
        target_id: str = "",
        from_state: str | None = None,
        to_state: str | None = None,
        reason: str = "",
        metadata: dict[str, Any] | None = None,
    ) -> None:
        conn.execute(
            text("""INSERT INTO agent_audit_events(
                        owner_id, run_id, step_id, actor_type, actor_id, action,
                        target_type, target_id, from_state, to_state, reason, metadata_json
                    ) VALUES (
                        :owner_id, :run_id, :step_id, :actor_type, :actor_id, :action,
                        :target_type, :target_id, :from_state, :to_state, :reason,
                        CAST(:metadata AS jsonb)
                    )"""),
            {
                "owner_id": owner_id,
                "run_id": run_id,
                "step_id": step_id,
                "actor_type": actor_type,
                "actor_id": actor_id,
                "action": action,
                "target_type": target_type,
                "target_id": target_id,
                "from_state": from_state,
                "to_state": to_state,
                "reason": reason,
                "metadata": _json_dumps(metadata or {}),
            },
        )

    def _record_error(
        self,
        conn: Connection,
        *,
        owner_id: str,
        run_id: str,
        error_type: str,
        classification: str,
        message: str,
        step_id: str | None = None,
        detail: dict[str, Any] | None = None,
    ) -> None:
        conn.execute(
            text("""INSERT INTO agent_error_records(
                        run_id, step_id, owner_id, error_type, classification, message, detail_json
                    ) VALUES (
                        :run_id, :step_id, :owner_id, :error_type, :classification, :message,
                        CAST(:detail AS jsonb)
                    )"""),
            {
                "run_id": run_id,
                "step_id": step_id,
                "owner_id": owner_id,
                "error_type": error_type,
                "classification": classification,
                "message": message,
                "detail": _json_dumps(detail or {}),
            },
        )

    def _record_checkpoint(
        self,
        conn: Connection,
        *,
        owner_id: str,
        run_id: str,
        step_id: str | None,
        state_version: int,
        checkpoint: dict[str, Any],
    ) -> int:
        seq = conn.execute(
            text("""SELECT COALESCE(MAX(seq), 0) + 1 FROM agent_checkpoints
                    WHERE run_id = :run_id AND owner_id = :owner_id"""),
            {"run_id": run_id, "owner_id": owner_id},
        ).scalar_one()
        conn.execute(
            text("""INSERT INTO agent_checkpoints(
                        run_id, step_id, owner_id, seq, state_version, checkpoint_json
                    ) VALUES (
                        :run_id, :step_id, :owner_id, :seq, :state_version, CAST(:cp AS jsonb)
                    )"""),
            {
                "run_id": run_id,
                "step_id": step_id,
                "owner_id": owner_id,
                "seq": int(seq),
                "state_version": int(state_version),
                "cp": _json_dumps(checkpoint),
            },
        )
        return int(seq)

    def _assert_lease(self, run_row: Any, lease_token: str | None) -> None:
        if lease_token is None:
            return
        if run_row["lease_token"] != lease_token:
            raise AgentStoreError("Stale worker lease rejected.", 409)
        expires = run_row["lease_expires_at"]
        if expires is None or int(expires) <= int(time.time()):
            raise AgentStoreError("Worker lease has expired.", 409)

    def _format_run(self, row: Any) -> dict[str, Any]:
        return {
            "id": _uuid_str(row["id"]),
            "owner_id": _uuid_str(row["owner_id"]),
            "conversation_id": _uuid_str(row["conversation_id"]) or None,
            "workflow_version": row["workflow_version"],
            "idempotency_key": row["idempotency_key"],
            "prompt": row["prompt"],
            "input_source": row["input_source"],
            "speech_provenance": row["speech_provenance"],
            "router_mode": row["router_mode"],
            "status": row["status"],
            "state_version": int(row["state_version"]),
            "transition_reason": row["transition_reason"],
            "attempt_count": int(row["attempt_count"]),
            "retry_at": int(row["retry_at"]) if row["retry_at"] is not None else None,
            "budget_cap_usd": micros_to_usd(_decimal_to_micros(row["budget_cap_usd"])),
            "reserved_usd": micros_to_usd(_decimal_to_micros(row["reserved_usd"])),
            "settled_usd": micros_to_usd(_decimal_to_micros(row["settled_usd"])),
            "infra_cost_usd": micros_to_usd(_decimal_to_micros(row["infra_cost_usd"])),
            "input_tokens": int(row["input_tokens"]),
            "output_tokens": int(row["output_tokens"]),
            "max_steps": int(row["max_steps"]),
            "steps_completed": int(row["steps_completed"]),
            "pause_requested": bool(row["pause_requested"]),
            "cancel_requested": bool(row["cancel_requested"]),
            "lease_owner": row["lease_owner"],
            "summary": row["summary"],
            "error": row["error"],
            "created_at": int(row["created_at"]),
            "updated_at": int(row["updated_at"]),
        }

    def _format_step(self, s: Any) -> dict[str, Any]:
        return {
            "id": _uuid_str(s["id"]),
            "run_id": _uuid_str(s["run_id"]),
            "owner_id": _uuid_str(s["owner_id"]),
            "step_index": int(s["step_index"]),
            "tool_name": s["tool_name"],
            "args_json": _json_dumps(_parse_json(s["args_json"], {})),
            "args": _parse_json(s["args_json"], {}),
            "risk_level": s["risk_level"],
            "policy": s["policy"],
            "policy_reason": s["policy_reason"],
            "status": s["status"],
            "approval_binding": s["approval_binding"],
            "untrusted_source": bool(s["untrusted_source"]),
            "checkpoint": _parse_json(s["checkpoint_json"], {}),
            "evidence": _parse_json(s["evidence_json"], []),
            "result": _parse_json(s["result_json"], None),
            "error": s["error"],
            "attempt": int(s["attempt"]),
        }

    # ---------- Owner Auth & Sessions ----------
    def ensure_owner(self, username: str) -> tuple[str, str]:
        clean = username.strip()
        if not clean or len(clean) > 64:
            raise AgentStoreError("Username is required (1-64 chars).", 422)
        now = int(time.time())
        with self.engine.begin() as conn:
            row = conn.execute(
                text("SELECT id FROM owners WHERE username = :u"),
                {"u": clean},
            ).mappings().first()
            if row is None:
                owner_id = str(uuid.uuid4())
                h, s = hash_secret(secrets.token_urlsafe(32))
                try:
                    with conn.begin_nested():
                        conn.execute(
                            text("""INSERT INTO owners(id, username, token_hash, token_salt)
                                    VALUES (:id, :u, :h, :s)"""),
                            {"id": owner_id, "u": clean, "h": h, "s": s},
                        )
                except IntegrityError:
                    row = conn.execute(
                        text("SELECT id FROM owners WHERE username = :u"),
                        {"u": clean},
                    ).mappings().first()
                    if row is None:
                        raise
                    owner_id = _uuid_str(row["id"])
            else:
                owner_id = _uuid_str(row["id"])
            session_id = str(uuid.uuid4())
            raw_token = f"{session_id}.{secrets.token_urlsafe(32)}"
            sh, ss = hash_secret(raw_token)
            conn.execute(
                text("""INSERT INTO owner_sessions(session_id, owner_id, token_hash, token_salt, expires_at)
                        VALUES (:sid, :oid, :h, :s, :exp)"""),
                {"sid": session_id, "oid": owner_id, "h": sh, "s": ss, "exp": now + 86400 * 7},
            )
            return owner_id, raw_token

    def create_owner(self, username: str) -> dict[str, str]:
        clean = username.strip()
        if not clean or len(clean) > 64:
            raise AgentStoreError("Provide a username between 1 and 64 characters.", 422)
        now = int(time.time())
        owner_id = str(uuid.uuid4())
        h, s = hash_secret(secrets.token_urlsafe(32))
        session_id = str(uuid.uuid4())
        raw_token = f"{session_id}.{secrets.token_urlsafe(32)}"
        sh, ss = hash_secret(raw_token)
        try:
            with self.engine.begin() as conn:
                conn.execute(
                    text("""INSERT INTO owners(id, username, token_hash, token_salt)
                            VALUES (:id, :u, :h, :s)"""),
                    {"id": owner_id, "u": clean, "h": h, "s": s},
                )
                conn.execute(
                    text("""INSERT INTO owner_sessions(session_id, owner_id, token_hash, token_salt, expires_at)
                            VALUES (:sid, :oid, :h, :s, :exp)"""),
                    {"sid": session_id, "oid": owner_id, "h": sh, "s": ss, "exp": now + 86400 * 7},
                )
        except IntegrityError as exc:
            raise AgentStoreError("Owner already exists.", 409) from exc
        return {"owner_id": owner_id, "username": clean, "session_token": raw_token}

    def authenticate_session(self, raw_token: str | None) -> dict[str, str] | None:
        if not raw_token or "." not in raw_token:
            return None
        session_id = raw_token.split(".", 1)[0]
        try:
            session_uuid = str(uuid.UUID(session_id))
        except ValueError:
            return None
        now = int(time.time())
        with self.engine.connect() as conn:
            row = conn.execute(
                text("""SELECT s.owner_id, s.token_hash, s.token_salt, s.expires_at, s.revoked, o.username
                        FROM owner_sessions s
                        JOIN owners o ON o.id = s.owner_id
                        WHERE s.session_id = :sid"""),
                {"sid": session_uuid},
            ).mappings().first()
        if not row or row["revoked"] or int(row["expires_at"]) <= now:
            return None
        if not verify_secret(raw_token, row["token_hash"], row["token_salt"]):
            return None
        return {"owner_id": _uuid_str(row["owner_id"]), "username": row["username"], "session_id": session_uuid}

    def revoke_session(self, raw_token: str | None) -> None:
        if not raw_token or "." not in raw_token:
            return
        try:
            session_uuid = str(uuid.UUID(raw_token.split(".", 1)[0]))
        except ValueError:
            return
        with self.engine.begin() as conn:
            conn.execute(
                text("UPDATE owner_sessions SET revoked = true WHERE session_id = :sid"),
                {"sid": session_uuid},
            )

    # ---------- Conversations & Messages ----------
    def create_conversation(self, owner_id: str, title: str) -> dict[str, Any]:
        clean = title.strip()
        if not clean or len(clean) > 160:
            raise AgentStoreError("Conversation title must be 1-160 characters.", 422)
        owner_uuid = _validate_uuid(owner_id, "owner_id")
        conv_id = str(uuid.uuid4())
        with self.engine.begin() as conn:
            row = conn.execute(
                text("""INSERT INTO agent_conversations(id, owner_id, title)
                        VALUES (:id, :oid, :title)
                        RETURNING id, owner_id, title, created_at, updated_at"""),
                {"id": conv_id, "oid": owner_uuid, "title": clean},
            ).mappings().one()
        return {
            "id": _uuid_str(row["id"]),
            "owner_id": _uuid_str(row["owner_id"]),
            "title": row["title"],
            "created_at": _ts_value(row["created_at"]),
            "updated_at": _ts_value(row["updated_at"]),
        }

    def list_conversations(self, owner_id: str, limit: int = 50) -> list[dict[str, Any]]:
        owner_uuid = _validate_uuid(owner_id, "owner_id")
        with self.engine.connect() as conn:
            rows = conn.execute(
                text("""SELECT id, owner_id, title, created_at, updated_at
                        FROM agent_conversations
                        WHERE owner_id = :oid
                        ORDER BY updated_at DESC, id DESC
                        LIMIT :lim"""),
                {"oid": owner_uuid, "lim": limit},
            ).mappings().all()
        return [
            {
                "id": _uuid_str(r["id"]),
                "owner_id": _uuid_str(r["owner_id"]),
                "title": r["title"],
                "created_at": _ts_value(r["created_at"]),
                "updated_at": _ts_value(r["updated_at"]),
            }
            for r in rows
        ]

    def append_message(
        self,
        owner_id: str,
        conversation_id: str,
        role: str,
        content: str,
        *,
        run_id: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if role not in ("user", "assistant", "system", "tool"):
            raise AgentStoreError("Invalid message role.", 422)
        owner_uuid = _validate_uuid(owner_id, "owner_id")
        conv_uuid = _validate_uuid(conversation_id, "conversation_id")
        run_uuid = _validate_uuid(run_id, "run_id") if run_id else None
        with self.engine.begin() as conn:
            exists = conn.execute(
                text("""SELECT id FROM agent_conversations
                        WHERE id = :cid AND owner_id = :oid FOR UPDATE"""),
                {"cid": conv_uuid, "oid": owner_uuid},
            ).first()
            if not exists:
                raise AgentStoreError("Conversation not found.", 404)
            try:
                row = conn.execute(
                    text("""INSERT INTO agent_conversation_messages(
                                conversation_id, owner_id, role, content, run_id, metadata_json
                            ) VALUES (
                                :cid, :oid, :role, :content, :rid, CAST(:meta AS jsonb)
                            )
                            RETURNING id, conversation_id, owner_id, role, content, run_id, metadata_json, created_at"""),
                    {
                        "cid": conv_uuid,
                        "oid": owner_uuid,
                        "role": role,
                        "content": content,
                        "rid": run_uuid,
                        "meta": _json_dumps(metadata or {}),
                    },
                ).mappings().one()
            except IntegrityError as exc:
                raise AgentStoreError("Run does not belong to this owner.", 404) from exc
            conn.execute(
                text("UPDATE agent_conversations SET updated_at = now() WHERE id = :cid AND owner_id = :oid"),
                {"cid": conv_uuid, "oid": owner_uuid},
            )
        return {
            "id": int(row["id"]),
            "conversation_id": _uuid_str(row["conversation_id"]),
            "owner_id": _uuid_str(row["owner_id"]),
            "role": row["role"],
            "content": row["content"],
            "run_id": _uuid_str(row["run_id"]) or None,
            "metadata": _parse_json(row["metadata_json"], {}),
            "created_at": _ts_value(row["created_at"]),
        }

    def list_messages(
        self,
        owner_id: str,
        conversation_id: str,
        *,
        after_id: int = 0,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        owner_uuid = _validate_uuid(owner_id, "owner_id")
        conv_uuid = _validate_uuid(conversation_id, "conversation_id")
        bounded_limit = max(1, min(int(limit), 500))
        cursor = max(0, int(after_id))
        with self.engine.connect() as conn:
            exists = conn.execute(
                text("SELECT 1 FROM agent_conversations WHERE id = :cid AND owner_id = :oid"),
                {"cid": conv_uuid, "oid": owner_uuid},
            ).first()
            if not exists:
                raise AgentStoreError("Conversation not found.", 404)
            rows = conn.execute(
                text("""SELECT id, conversation_id, owner_id, role, content, run_id, metadata_json, created_at
                        FROM agent_conversation_messages
                        WHERE conversation_id = :cid AND owner_id = :oid AND id > :after_id
                        ORDER BY id ASC
                        LIMIT :lim"""),
                {"cid": conv_uuid, "oid": owner_uuid, "after_id": cursor, "lim": bounded_limit},
            ).mappings().all()
        return [
            {
                "id": int(r["id"]),
                "conversation_id": _uuid_str(r["conversation_id"]),
                "owner_id": _uuid_str(r["owner_id"]),
                "role": r["role"],
                "content": r["content"],
                "run_id": _uuid_str(r["run_id"]) or None,
                "metadata": _parse_json(r["metadata_json"], {}),
                "created_at": _ts_value(r["created_at"]),
            }
            for r in rows
        ]

    # ---------- Owner-Scoped Tasks ----------
    def list_tasks(self, owner_id: str, status: str = "all") -> list[dict[str, Any]]:
        owner_uuid = _validate_uuid(owner_id, "owner_id")
        with self.engine.connect() as conn:
            rows = conn.execute(
                text("""SELECT id, title, status, version, created_at
                        FROM agent_tasks
                        WHERE owner_id = :oid AND (:st = 'all' OR status = :st)
                        ORDER BY id ASC"""),
                {"oid": owner_uuid, "st": status},
            ).mappings().all()
        return [
            {
                "id": int(r["id"]),
                "title": r["title"],
                "status": r["status"],
                "version": int(r["version"]),
                "created_at": _ts_value(r["created_at"]),
            }
            for r in rows
        ]

    def create_task(self, owner_id: str, title: str) -> dict[str, Any]:
        clean = title.strip()
        if not clean:
            raise AgentStoreError("Task title is required.", 422)
        owner_uuid = _validate_uuid(owner_id, "owner_id")
        with self.engine.begin() as conn:
            row = conn.execute(
                text("""INSERT INTO agent_tasks(owner_id, title)
                        VALUES (:oid, :title)
                        RETURNING id, title, status, version, created_at"""),
                {"oid": owner_uuid, "title": clean},
            ).mappings().one()
        return {
            "id": int(row["id"]),
            "title": row["title"],
            "status": row["status"],
            "version": int(row["version"]),
            "created_at": _ts_value(row["created_at"]),
        }

    def lookup_task_version(self, owner_id: str, task_id: int) -> int | None:
        owner_uuid = _validate_uuid(owner_id, "owner_id")
        with self.engine.connect() as conn:
            val = conn.execute(
                text("SELECT version FROM agent_tasks WHERE owner_id = :oid AND id = :tid"),
                {"oid": owner_uuid, "tid": task_id},
            ).scalar()
        return int(val) if val is not None else None

    # ---------- Restart & Lease Recovery ----------
    def mark_restarted(self, *, allow_global_recovery: bool = False) -> dict[str, int]:
        """Recover expired leases safely in multi-process PostgreSQL deployments.

        Global revocation of live pending approvals and unexpired leases is performed
        ONLY when `allow_global_recovery=True` (confirming all prior executors stopped).
        """
        if not allow_global_recovery:
            reclaimed = self.reclaim_expired_leases()
            return {"revoked_approvals": 0, "interrupted_runs": len(reclaimed), "requeued_outbox": 0}
        now = int(time.time())
        with self.engine.begin() as conn:
            pending = conn.execute(
                text("""SELECT token, run_id, step_id, owner_id
                        FROM agent_approvals WHERE decision = 'PENDING' FOR UPDATE""")
            ).mappings().all()
            for row in pending:
                run = self._lock_run(conn, _uuid_str(row["owner_id"]), _uuid_str(row["run_id"]))
                conn.execute(
                    text("""UPDATE agent_approvals
                            SET decision = 'RESTART', decided_at = :ts,
                                decision_reason = 'revoked_on_server_restart'
                            WHERE token = :tok"""),
                    {"ts": now, "tok": row["token"]},
                )
                conn.execute(
                    text("""UPDATE agent_steps
                            SET status = 'FAILED', error = 'Approval revoked on server restart.', updated_at = :ts
                            WHERE id = :sid"""),
                    {"ts": now, "sid": row["step_id"]},
                )
                if run and run["status"] in ("AWAITING_APPROVAL", "PAUSED"):
                    conn.execute(
                        text("""UPDATE agent_runs
                                SET status = 'FAILED', state_version = state_version + 1,
                                    transition_reason = 'approval_revoked_on_restart',
                                    pause_requested = false, lease_owner = NULL, lease_token = NULL,
                                    lease_expires_at = NULL,
                                    error = 'Pending approval was revoked on server restart. Start a new run to approve again.',
                                    updated_at = :ts
                                WHERE id = :rid"""),
                        {"ts": now, "rid": row["run_id"]},
                    )
                    self._append_event(conn, _uuid_str(row["run_id"]), _uuid_str(row["owner_id"]), "FAILED", {"reason": "approval_revoked_on_restart"})
                    self._record_audit(
                        conn,
                        owner_id=_uuid_str(row["owner_id"]),
                        run_id=_uuid_str(row["run_id"]),
                        step_id=_uuid_str(row["step_id"]),
                        actor_type="system",
                        action="approval_revoked_on_restart",
                        from_state=run["status"],
                        to_state="FAILED",
                        reason="approval_revoked_on_restart",
                    )

            uncertain = conn.execute(
                text("""SELECT id, run_id, step_id, owner_id, provider_idempotency_key
                        FROM provider_intents WHERE status = 'DISPATCHED' FOR UPDATE""")
            ).mappings().all()
            for intent in uncertain:
                run = self._lock_run(conn, _uuid_str(intent["owner_id"]), _uuid_str(intent["run_id"]))
                conn.execute(
                    text("""UPDATE provider_intents
                            SET status = 'UNKNOWN_OUTCOME',
                                detail = 'Process restarted after dispatch; reconcile before retry.',
                                updated_at = :ts
                            WHERE id = :iid"""),
                    {"ts": now, "iid": intent["id"]},
                )
                conn.execute(
                    text("""UPDATE agent_steps
                            SET status = 'RECONCILING',
                                error = 'Restarted after external dispatch; outcome unknown.',
                                updated_at = :ts
                            WHERE id = :sid"""),
                    {"ts": now, "sid": intent["step_id"]},
                )
                if run:
                    conn.execute(
                        text("""UPDATE agent_runs
                                SET status = 'RECONCILING', state_version = state_version + 1,
                                    transition_reason = 'restart_after_dispatch',
                                    lease_owner = NULL, lease_token = NULL, lease_expires_at = NULL,
                                    error = 'External write outcome unknown after restart. Reconcile before retrying.',
                                    updated_at = :ts
                                WHERE id = :rid"""),
                        {"ts": now, "rid": intent["run_id"]},
                    )
                    self._append_event(
                        conn,
                        _uuid_str(intent["run_id"]),
                        _uuid_str(intent["owner_id"]),
                        "RECONCILING",
                        {
                            "intent_id": _uuid_str(intent["id"]),
                            "idempotency_key": intent["provider_idempotency_key"],
                            "reason": "restart_after_dispatch",
                        },
                    )

            interrupted = conn.execute(
                text("""UPDATE agent_runs
                        SET status = 'INTERRUPTED', state_version = state_version + 1,
                            transition_reason = 'process_restarted',
                            lease_owner = NULL, lease_token = NULL, lease_expires_at = NULL,
                            error = 'Process restarted before execution finished. Review and recover safely.',
                            updated_at = :ts
                        WHERE status IN ('RUNNING', 'PLANNING')"""),
                {"ts": now},
            ).rowcount
            requeued = conn.execute(
                text("""UPDATE agent_outbox
                        SET status = 'PENDING', worker_id = NULL, lease_expires_at = NULL, updated_at = :ts
                        WHERE status = 'CLAIMED'"""),
                {"ts": now},
            ).rowcount
            return {"revoked_approvals": len(pending), "interrupted_runs": int(interrupted), "requeued_outbox": int(requeued)}

    def reclaim_expired_leases(self, now: int | None = None) -> list[str]:
        cutoff = int(time.time()) if now is None else now
        reclaimed: list[str] = []
        with self.engine.begin() as conn:
            stale = conn.execute(
                text("""SELECT id, owner_id, status FROM agent_runs
                        WHERE status IN ('RUNNING', 'PLANNING')
                          AND lease_expires_at IS NOT NULL
                          AND lease_expires_at <= :cutoff
                        FOR UPDATE SKIP LOCKED"""),
                {"cutoff": cutoff},
            ).mappings().all()
            for row in stale:
                rid, oid = _uuid_str(row["id"]), _uuid_str(row["owner_id"])
                dispatched_intent = conn.execute(
                    text("""SELECT id, step_id, provider_idempotency_key FROM provider_intents
                            WHERE owner_id = :oid AND run_id = :rid AND status = 'DISPATCHED'
                            LIMIT 1 FOR UPDATE"""),
                    {"oid": oid, "rid": rid},
                ).mappings().first()
                if dispatched_intent is not None:
                    conn.execute(
                        text("""UPDATE provider_intents
                                SET status = 'UNKNOWN_OUTCOME',
                                    detail = 'External dispatch lease expired; reconcile before retry.',
                                    updated_at = :cutoff
                                WHERE id = :iid"""),
                        {"cutoff": cutoff, "iid": dispatched_intent["id"]},
                    )
                    conn.execute(
                        text("""UPDATE agent_steps
                                SET status = 'RECONCILING',
                                    error = 'External dispatch lease expired; outcome unknown.',
                                    updated_at = :cutoff
                                WHERE id = :sid AND owner_id = :oid"""),
                        {"cutoff": cutoff, "sid": dispatched_intent["step_id"], "oid": oid},
                    )
                    conn.execute(
                        text("""UPDATE agent_runs
                                SET status = 'RECONCILING', state_version = state_version + 1,
                                    transition_reason = 'dispatch_lease_expired',
                                    lease_owner = NULL, lease_token = NULL, lease_expires_at = NULL,
                                    error = 'External write outcome unknown after lease expiry. Reconcile before retrying.',
                                    updated_at = :cutoff
                                WHERE id = :rid AND owner_id = :oid"""),
                        {"cutoff": cutoff, "rid": rid, "oid": oid},
                    )
                    self._append_event(conn, rid, oid, "RECONCILING", {
                        "intent_id": _uuid_str(dispatched_intent["id"]),
                        "idempotency_key": dispatched_intent["provider_idempotency_key"],
                        "reason": "dispatch_lease_expired",
                    })
                    self._record_audit(
                        conn, owner_id=oid, run_id=rid, step_id=_uuid_str(dispatched_intent["step_id"]),
                        actor_type="system", action="dispatch_lease_reclaimed",
                        from_state=row["status"], to_state="RECONCILING", reason="dispatch_lease_expired",
                    )
                    reclaimed.append(rid)
                    continue
                conn.execute(
                    text("""UPDATE agent_runs
                            SET status = 'INTERRUPTED', state_version = state_version + 1,
                                transition_reason = 'worker_lease_expired',
                                lease_owner = NULL, lease_token = NULL, lease_expires_at = NULL,
                                error = 'Worker lease expired. Use Recover to resume from last checkpoint.',
                                updated_at = :cutoff
                            WHERE id = :rid AND owner_id = :oid"""),
                    {"cutoff": cutoff, "rid": rid, "oid": oid},
                )
                self._append_event(conn, rid, oid, "INTERRUPTED", {"reason": "worker_lease_expired"})
                self._record_audit(
                    conn,
                    owner_id=oid,
                    run_id=rid,
                    actor_type="system",
                    action="lease_reclaimed",
                    from_state=row["status"],
                    to_state="INTERRUPTED",
                    reason="worker_lease_expired",
                )
                reclaimed.append(rid)
            conn.execute(
                text("""UPDATE agent_outbox
                        SET status = 'PENDING', worker_id = NULL, lease_expires_at = NULL, updated_at = :cutoff
                        WHERE status = 'CLAIMED' AND lease_expires_at IS NOT NULL AND lease_expires_at <= :cutoff"""),
                {"cutoff": cutoff},
            )
        return reclaimed

    # ---------- Events & Outbox ----------
    def events_after(self, owner_id: str, run_id: str, cursor: int = 0) -> list[dict[str, Any]]:
        owner_uuid = _validate_uuid(owner_id, "owner_id")
        run_uuid = _validate_uuid(run_id, "run_id")
        with self.engine.connect() as conn:
            rows = conn.execute(
                text("""SELECT event_id, run_id, event_type, payload_json, created_at
                        FROM agent_events
                        WHERE owner_id = :oid AND run_id = :rid AND event_id > :cur
                        ORDER BY event_id ASC LIMIT 256"""),
                {"oid": owner_uuid, "rid": run_uuid, "cur": cursor},
            ).mappings().all()
        return [
            {
                "event_id": int(r["event_id"]),
                "run_id": _uuid_str(r["run_id"]),
                "event_type": r["event_type"],
                "payload": _parse_json(r["payload_json"], {}),
                "created_at": int(r["created_at"]),
            }
            for r in rows
        ]

    def claim_next_outbox(self, worker_id: str, lease_seconds: int = DEFAULT_LEASE_SECONDS) -> dict[str, Any] | None:
        now = int(time.time())
        with self.engine.begin() as conn:
            row = conn.execute(
                text("""SELECT * FROM agent_outbox
                        WHERE (status = 'PENDING' AND (next_attempt_at IS NULL OR next_attempt_at <= :now))
                           OR (status = 'CLAIMED' AND lease_expires_at IS NOT NULL AND lease_expires_at <= :now)
                        ORDER BY id ASC
                        LIMIT 1
                        FOR UPDATE SKIP LOCKED"""),
                {"now": now},
            ).mappings().first()
            if not row:
                return None
            updated = conn.execute(
                text("""UPDATE agent_outbox
                        SET status = 'CLAIMED', worker_id = :wid, lease_expires_at = :exp,
                            attempts = attempts + 1, updated_at = :now
                        WHERE id = :oid
                        RETURNING *"""),
                {"wid": worker_id, "exp": now + lease_seconds, "now": now, "oid": row["id"]},
            ).mappings().one()
        return {
            **dict(updated),
            "run_id": _uuid_str(updated["run_id"]),
            "owner_id": _uuid_str(updated["owner_id"]),
            "payload_json": _json_dumps(_parse_json(updated["payload_json"], {})),
        }

    def complete_outbox(self, outbox_id: int, status: str = "DELIVERED") -> None:
        with self.engine.begin() as conn:
            conn.execute(
                text("""UPDATE agent_outbox
                        SET status = :st, lease_expires_at = NULL, updated_at = :now
                        WHERE id = :oid"""),
                {"st": status, "now": int(time.time()), "oid": outbox_id},
            )

    # ---------- Budget Ledger (Atomic, FOR UPDATE) ----------
    def reserve_budget(self, owner_id: str, run_id: str, model: str, amount_usd: Decimal, note: str = "") -> int:
        micros = usd_to_micros(amount_usd)
        if micros < 0:
            raise AgentStoreError("Budget reservation must be non-negative.", 422)
        amt_dec = _micros_to_decimal(micros)
        now = int(time.time())
        with self.engine.begin() as conn:
            run = self._lock_run(conn, owner_id, run_id)
            if not run:
                raise AgentStoreError("Unknown run.", 404)
            cap = _decimal_to_micros(run["budget_cap_usd"])
            reserved = _decimal_to_micros(run["reserved_usd"])
            settled = _decimal_to_micros(run["settled_usd"])
            projected = reserved + settled + micros
            if projected > cap:
                raise AgentStoreError(
                    f"Budget cap exceeded: need ${micros_to_usd(projected):.6f}, cap is ${micros_to_usd(cap):.6f}.",
                    402,
                )
            conn.execute(
                text("""UPDATE agent_runs
                        SET reserved_usd = reserved_usd + :amt, updated_at = :now
                        WHERE id = :rid AND owner_id = :oid"""),
                {"amt": amt_dec, "now": now, "rid": _uuid_str(run["id"]), "oid": _uuid_str(run["owner_id"])},
            )
            conn.execute(
                text("""INSERT INTO budget_ledger(run_id, owner_id, entry_type, model, amount_usd, note, created_at)
                        VALUES (:rid, :oid, 'RESERVE', :model, :amt, :note, :now)"""),
                {"rid": _uuid_str(run["id"]), "oid": _uuid_str(run["owner_id"]), "model": model, "amt": amt_dec, "note": note, "now": now},
            )
            self._append_event(conn, _uuid_str(run["id"]), _uuid_str(run["owner_id"]), "BUDGET_RESERVED", {"model": model, "amount_usd": micros_to_usd(micros)})
        return micros

    def settle_budget(
        self,
        owner_id: str,
        run_id: str,
        model: str,
        reserved_micros: int,
        actual_usd: Decimal,
        input_tokens: int,
        output_tokens: int,
        note: str = "",
    ) -> None:
        actual_micros = usd_to_micros(actual_usd)
        actual_dec = _micros_to_decimal(actual_micros)
        now = int(time.time())
        with self.engine.begin() as conn:
            run = self._lock_run(conn, owner_id, run_id)
            if not run:
                raise AgentStoreError("Unknown run.", 404)
            current_reserved = _decimal_to_micros(run["reserved_usd"])
            release = min(reserved_micros, current_reserved)
            release_dec = _micros_to_decimal(release)
            conn.execute(
                text("""UPDATE agent_runs
                        SET reserved_usd = reserved_usd - :rel,
                            settled_usd = settled_usd + :act,
                            input_tokens = input_tokens + :in_tok,
                            output_tokens = output_tokens + :out_tok,
                            updated_at = :now
                        WHERE id = :rid AND owner_id = :oid"""),
                {
                    "rel": release_dec,
                    "act": actual_dec,
                    "in_tok": input_tokens,
                    "out_tok": output_tokens,
                    "now": now,
                    "rid": _uuid_str(run["id"]),
                    "oid": _uuid_str(run["owner_id"]),
                },
            )
            conn.execute(
                text("""INSERT INTO budget_ledger(
                            run_id, owner_id, entry_type, model, amount_usd, input_tokens, output_tokens, note, created_at
                        ) VALUES (:rid, :oid, 'SETTLE', :model, :act, :in_tok, :out_tok, :note, :now)"""),
                {
                    "rid": _uuid_str(run["id"]),
                    "oid": _uuid_str(run["owner_id"]),
                    "model": model,
                    "act": actual_dec,
                    "in_tok": input_tokens,
                    "out_tok": output_tokens,
                    "note": note,
                    "now": now,
                },
            )
            if release > actual_micros:
                conn.execute(
                    text("""INSERT INTO budget_ledger(
                                run_id, owner_id, entry_type, model, amount_usd, note, created_at
                            ) VALUES (:rid, :oid, 'RELEASE', :model, :amt, 'Unused reservation released', :now)"""),
                    {
                        "rid": _uuid_str(run["id"]),
                        "oid": _uuid_str(run["owner_id"]),
                        "model": model,
                        "amt": _micros_to_decimal(release - actual_micros),
                        "now": now,
                    },
                )

    def release_budget(self, owner_id: str, run_id: str, model: str, reserved_micros: int, note: str = "") -> None:
        if reserved_micros <= 0:
            return
        now = int(time.time())
        with self.engine.begin() as conn:
            run = self._lock_run(conn, owner_id, run_id)
            if not run:
                return
            current_reserved = _decimal_to_micros(run["reserved_usd"])
            release = min(reserved_micros, current_reserved)
            release_dec = _micros_to_decimal(release)
            conn.execute(
                text("""UPDATE agent_runs
                        SET reserved_usd = reserved_usd - :rel, updated_at = :now
                        WHERE id = :rid AND owner_id = :oid"""),
                {"rel": release_dec, "now": now, "rid": _uuid_str(run["id"]), "oid": _uuid_str(run["owner_id"])},
            )
            conn.execute(
                text("""INSERT INTO budget_ledger(run_id, owner_id, entry_type, model, amount_usd, note, created_at)
                        VALUES (:rid, :oid, 'RELEASE', :model, :amt, :note, :now)"""),
                {
                    "rid": _uuid_str(run["id"]),
                    "oid": _uuid_str(run["owner_id"]),
                    "model": model,
                    "amt": release_dec,
                    "note": note,
                    "now": now,
                },
            )

    # ---------- Runs & Read Models ----------
    def create_run(
        self,
        *,
        owner_id: str,
        prompt: str,
        input_source: str = "text",
        speech_provenance: str = "text",
        router_mode: str = "rules",
        budget_cap_usd: float = 0.05,
        max_steps: int = 5,
        idempotency_key: str | None = None,
        conversation_id: str | None = None,
    ) -> tuple[dict[str, Any], bool]:
        owner_uuid = _validate_uuid(owner_id, "owner_id")
        conv_uuid = _validate_uuid(conversation_id, "conversation_id") if conversation_id else None
        base_payload = {
            "prompt": prompt,
            "input_source": input_source,
            "router_mode": router_mode,
            "budget_cap_usd": round(budget_cap_usd, 6),
            "max_steps": max_steps,
        }
        payload_hash = hashlib.sha256(
            _json_dumps({**base_payload, "conversation_id": conv_uuid}).encode("utf-8")
        ).hexdigest()
        legacy_payload_hash = hashlib.sha256(_json_dumps(base_payload).encode("utf-8")).hexdigest()

        def _matches_existing(existing_row: Any) -> bool:
            existing_hash = existing_row["payload_hash"]
            if existing_hash == payload_hash:
                return True
            existing_conv = _uuid_str(existing_row["conversation_id"]) or None
            return existing_hash == legacy_payload_hash and existing_conv == conv_uuid

        now = int(time.time())
        cap_dec = _micros_to_decimal(usd_to_micros(max(0.0, budget_cap_usd)))
        run_id = str(uuid.uuid4())

        try:
            with self.engine.begin() as conn:
                if idempotency_key:
                    existing = conn.execute(
                        text("""SELECT * FROM agent_runs
                                WHERE owner_id = :oid AND idempotency_key = :ikey"""),
                        {"oid": owner_uuid, "ikey": idempotency_key},
                    ).mappings().first()
                    if existing:
                        if not _matches_existing(existing):
                            raise AgentStoreError("Idempotency key was already used with a different command.", 409)
                        return self._format_run(existing), True

                row = conn.execute(
                    text("""INSERT INTO agent_runs(
                                id, owner_id, workflow_version, idempotency_key, payload_hash, prompt,
                                input_source, speech_provenance, router_mode, status, state_version,
                                transition_reason, budget_cap_usd, max_steps, conversation_id, created_at, updated_at
                            ) VALUES (
                                :id, :oid, 'agent-v1', :ikey, :phash, :prompt,
                                :src, :prov, :rmode, 'QUEUED', 1,
                                'submitted', :cap, :max_steps, :cid, :now, :now
                            ) RETURNING *"""),
                    {
                        "id": run_id,
                        "oid": owner_uuid,
                        "ikey": idempotency_key,
                        "phash": payload_hash,
                        "prompt": prompt,
                        "src": input_source,
                        "prov": speech_provenance,
                        "rmode": router_mode,
                        "cap": cap_dec,
                        "max_steps": max_steps,
                        "cid": conv_uuid,
                        "now": now,
                    },
                ).mappings().one()
                self._append_event(conn, run_id, owner_uuid, "QUEUED", {
                    "prompt": prompt,
                    "router_mode": router_mode,
                    "input_source": input_source,
                    "speech_provenance": speech_provenance,
                })
                self._record_audit(
                    conn,
                    owner_id=owner_uuid,
                    run_id=run_id,
                    actor_type="owner",
                    actor_id=owner_uuid,
                    action="run_created",
                    target_type="agent_run",
                    target_id=run_id,
                    to_state="QUEUED",
                    reason="submitted",
                )
                outbox_key = f"run-init:{run_id}"
                conn.execute(
                    text("""INSERT INTO agent_outbox(
                                run_id, owner_id, topic, payload_json, status, idempotency_key, created_at, updated_at
                            ) VALUES (
                                :rid, :oid, 'agent.plan_and_run', '{}'::jsonb, 'PENDING', :okey, :now, :now
                            )"""),
                    {"rid": run_id, "oid": owner_uuid, "okey": outbox_key, "now": now},
                )
                return self._format_run(row), False
        except IntegrityError as exc:
            # Handle race on concurrent identical create_run(idempotency_key=...).
            if idempotency_key:
                with self.engine.connect() as conn:
                    existing = conn.execute(
                        text("""SELECT * FROM agent_runs
                                WHERE owner_id = :oid AND idempotency_key = :ikey"""),
                        {"oid": owner_uuid, "ikey": idempotency_key},
                    ).mappings().first()
                if existing:
                    if not _matches_existing(existing):
                        raise AgentStoreError("Idempotency key was already used with a different command.", 409) from exc
                    return self._format_run(existing), True
            raise AgentStoreError("Failed to create run due to integrity constraint.", 409) from exc

    def list_runs(self, owner_id: str, limit: int = 30) -> list[dict[str, Any]]:
        owner_uuid = _validate_uuid(owner_id, "owner_id")
        with self.engine.connect() as conn:
            rows = conn.execute(
                text("""SELECT * FROM agent_runs
                        WHERE owner_id = :oid
                        ORDER BY created_at DESC, id DESC
                        LIMIT :lim"""),
                {"oid": owner_uuid, "lim": limit},
            ).mappings().all()
        return [self._format_run(r) for r in rows]

    def get_run_bundle(self, owner_id: str, run_id: str) -> dict[str, Any]:
        owner_uuid = _validate_uuid(owner_id, "owner_id")
        run_uuid = _validate_uuid(run_id, "run_id")
        with self.engine.connect() as conn:
            run = conn.execute(
                text("SELECT * FROM agent_runs WHERE owner_id = :oid AND id = :rid"),
                {"oid": owner_uuid, "rid": run_uuid},
            ).mappings().first()
            if not run:
                raise AgentStoreError("Run not found.", 404)
            steps = conn.execute(
                text("SELECT * FROM agent_steps WHERE owner_id = :oid AND run_id = :rid ORDER BY step_index ASC"),
                {"oid": owner_uuid, "rid": run_uuid},
            ).mappings().all()
            events = conn.execute(
                text("SELECT * FROM agent_events WHERE owner_id = :oid AND run_id = :rid ORDER BY event_id ASC"),
                {"oid": owner_uuid, "rid": run_uuid},
            ).mappings().all()
            approvals = conn.execute(
                text("SELECT * FROM agent_approvals WHERE owner_id = :oid AND run_id = :rid ORDER BY created_at ASC"),
                {"oid": owner_uuid, "rid": run_uuid},
            ).mappings().all()
            receipts = conn.execute(
                text("SELECT * FROM agent_receipts WHERE owner_id = :oid AND run_id = :rid ORDER BY id ASC"),
                {"oid": owner_uuid, "rid": run_uuid},
            ).mappings().all()
            intents = conn.execute(
                text("SELECT * FROM provider_intents WHERE owner_id = :oid AND run_id = :rid ORDER BY created_at ASC"),
                {"oid": owner_uuid, "rid": run_uuid},
            ).mappings().all()
            ledger = conn.execute(
                text("SELECT * FROM budget_ledger WHERE owner_id = :oid AND run_id = :rid ORDER BY id ASC"),
                {"oid": owner_uuid, "rid": run_uuid},
            ).mappings().all()
            checkpoints = conn.execute(
                text("SELECT * FROM agent_checkpoints WHERE owner_id = :oid AND run_id = :rid ORDER BY seq ASC"),
                {"oid": owner_uuid, "rid": run_uuid},
            ).mappings().all()
            invocations = conn.execute(
                text("SELECT * FROM agent_tool_invocations WHERE owner_id = :oid AND run_id = :rid ORDER BY started_at ASC, id ASC"),
                {"oid": owner_uuid, "rid": run_uuid},
            ).mappings().all()
            errors = conn.execute(
                text("SELECT * FROM agent_error_records WHERE owner_id = :oid AND run_id = :rid ORDER BY id ASC"),
                {"oid": owner_uuid, "rid": run_uuid},
            ).mappings().all()
            audit = conn.execute(
                text("SELECT * FROM agent_audit_events WHERE owner_id = :oid AND run_id = :rid ORDER BY id ASC"),
                {"oid": owner_uuid, "rid": run_uuid},
            ).mappings().all()

        return {
            "run": self._format_run(run),
            "steps": [
                {
                    "id": _uuid_str(s["id"]),
                    "step_index": int(s["step_index"]),
                    "tool_name": s["tool_name"],
                    "args": _parse_json(s["args_json"], {}),
                    "risk_level": s["risk_level"],
                    "policy": s["policy"],
                    "policy_reason": s["policy_reason"],
                    "status": s["status"],
                    "approval_binding": s["approval_binding"],
                    "untrusted_source": bool(s["untrusted_source"]),
                    "checkpoint": _parse_json(s["checkpoint_json"], {}),
                    "evidence": _parse_json(s["evidence_json"], []),
                    "result": _parse_json(s["result_json"], None),
                    "error": s["error"],
                    "attempt": int(s["attempt"]),
                }
                for s in steps
            ],
            "events": [
                {
                    "event_id": int(e["event_id"]),
                    "event_type": e["event_type"],
                    "payload": _parse_json(e["payload_json"], {}),
                    "created_at": int(e["created_at"]),
                }
                for e in events
            ],
            "approvals": [
                {
                    "token": a["token"],
                    "step_id": _uuid_str(a["step_id"]),
                    "tool_name": a["tool_name"],
                    "target_label": a["target_label"],
                    "before": _parse_json(a["before_json"], {}),
                    "after": _parse_json(a["after_json"], {}),
                    "binding_hash": a["binding_hash"],
                    "estimated_cost_usd": micros_to_usd(_decimal_to_micros(a["estimated_cost_usd"])),
                    "target_task_id": int(a["target_task_id"]) if a["target_task_id"] is not None else None,
                    "target_title": a["target_title"],
                    "target_version": int(a["target_version"]) if a["target_version"] is not None else None,
                    "resource_version": a["resource_version"],
                    "policy_version": a["policy_version"],
                    "expires_at": int(a["expires_at"]),
                    "decision": a["decision"],
                    "decision_reason": a["decision_reason"],
                    "decided_at": int(a["decided_at"]) if a["decided_at"] is not None else None,
                }
                for a in approvals
            ],
            "receipts": [
                {
                    "id": int(r["id"]),
                    "step_id": _uuid_str(r["step_id"]),
                    "tool_name": r["tool_name"],
                    "source": r["source"],
                    "verified": _parse_json(r["verified_json"], {}),
                    "binding_hash": r["binding_hash"],
                    "recorded_at": int(r["recorded_at"]),
                }
                for r in receipts
            ],
            "provider_intents": [
                {
                    "id": _uuid_str(p["id"]),
                    "step_id": _uuid_str(p["step_id"]),
                    "provider_idempotency_key": p["provider_idempotency_key"],
                    "destination": p["destination"],
                    "status": p["status"],
                    "provider_ref": p["provider_ref"],
                    "detail": p["detail"],
                }
                for p in intents
            ],
            "budget_ledger": [
                {
                    "id": int(b["id"]),
                    "entry_type": b["entry_type"],
                    "model": b["model"],
                    "amount_usd": micros_to_usd(_decimal_to_micros(b["amount_usd"])),
                    "input_tokens": int(b["input_tokens"]),
                    "output_tokens": int(b["output_tokens"]),
                    "note": b["note"],
                    "created_at": int(b["created_at"]),
                }
                for b in ledger
            ],
            "checkpoints": [
                {
                    "id": int(c["id"]),
                    "seq": int(c["seq"]),
                    "step_id": _uuid_str(c["step_id"]) or None,
                    "state_version": int(c["state_version"]),
                    "checkpoint": _parse_json(c["checkpoint_json"], {}),
                    "created_at": _ts_value(c["created_at"]),
                }
                for c in checkpoints
            ],
            "tool_invocations": [
                {
                    "id": _uuid_str(t["id"]),
                    "step_id": _uuid_str(t["step_id"]),
                    "attempt": int(t["attempt"]),
                    "tool_name": t["tool_name"],
                    "status": t["status"],
                    "error": t["error"],
                    "started_at": _ts_value(t["started_at"]),
                    "finished_at": _ts_value(t["finished_at"]) if t["finished_at"] else None,
                }
                for t in invocations
            ],
            "error_records": [
                {
                    "id": int(er["id"]),
                    "step_id": _uuid_str(er["step_id"]) or None,
                    "error_type": er["error_type"],
                    "classification": er["classification"],
                    "message": er["message"],
                    "created_at": _ts_value(er["created_at"]),
                }
                for er in errors
            ],
            "audit_events": [
                {
                    "id": int(au["id"]),
                    "actor_type": au["actor_type"],
                    "actor_id": au["actor_id"],
                    "action": au["action"],
                    "from_state": au["from_state"],
                    "to_state": au["to_state"],
                    "reason": au["reason"],
                    "created_at": _ts_value(au["created_at"]),
                }
                for au in audit
            ],
        }

    # ---------- Engine Orchestration Seam (atomic, fenced, state-machine checked) ----------
    def transition_run_state(
        self,
        owner_id: str,
        run_id: str,
        to_state: str,
        *,
        expected_version: int | None = None,
        lease_token: str | None = None,
        reason: str = "",
        error: str | None = None,
        clear_lease: bool = False,
        actor_type: str = "worker",
        actor_id: str = "",
    ) -> dict[str, Any]:
        now = int(time.time())
        with self.engine.begin() as conn:
            run = self._lock_run(conn, owner_id, run_id)
            if not run:
                raise AgentStoreError("Run not found.", 404)
            self._assert_lease(run, lease_token)
            if expected_version is not None and int(run["state_version"]) != expected_version:
                raise AgentStoreError("Run state version conflict (optimistic lock).", 409)
            validate_run_transition(run["status"], to_state)
            err_val = run["error"] if error is None else error
            updated = conn.execute(
                text("""UPDATE agent_runs
                        SET status = :st,
                            state_version = state_version + 1,
                            transition_reason = :reason,
                            error = :err,
                            lease_owner = CASE WHEN :clr THEN NULL ELSE lease_owner END,
                            lease_token = CASE WHEN :clr THEN NULL ELSE lease_token END,
                            lease_expires_at = CASE WHEN :clr THEN NULL ELSE lease_expires_at END,
                            updated_at = :now
                        WHERE id = :rid AND owner_id = :oid
                        RETURNING *"""),
                {
                    "st": to_state,
                    "reason": reason,
                    "err": err_val,
                    "clr": clear_lease,
                    "now": now,
                    "rid": _uuid_str(run["id"]),
                    "oid": _uuid_str(run["owner_id"]),
                },
            ).mappings().one()
            self._append_event(conn, _uuid_str(run["id"]), _uuid_str(run["owner_id"]), to_state, {"reason": reason})
            self._record_audit(
                conn,
                owner_id=_uuid_str(run["owner_id"]),
                run_id=_uuid_str(run["id"]),
                actor_type=actor_type,
                actor_id=actor_id,
                action="state_transition",
                from_state=run["status"],
                to_state=to_state,
                reason=reason,
            )
            return self._format_run(updated)

    def claim_run_lease(
        self,
        owner_id: str,
        run_id: str,
        worker_id: str,
        lease_seconds: int = DEFAULT_LEASE_SECONDS,
    ) -> dict[str, Any]:
        now = int(time.time())
        with self.engine.begin() as conn:
            run = self._lock_run(conn, owner_id, run_id)
            if not run:
                raise AgentStoreError("Run not found.", 404)
            rid, oid = _uuid_str(run["id"]), _uuid_str(run["owner_id"])
            if run["status"] in TERMINAL_RUN_STATES or run["status"] == "RECONCILING":
                return {"skip": True}
            if run["cancel_requested"]:
                validate_run_transition(run["status"], "CANCELLED")
                conn.execute(
                    text("""UPDATE agent_runs
                            SET status = 'CANCELLED', state_version = state_version + 1,
                                transition_reason = 'cancel_requested',
                                lease_owner = NULL, lease_token = NULL, lease_expires_at = NULL,
                                updated_at = :now
                            WHERE id = :rid AND owner_id = :oid"""),
                    {"now": now, "rid": rid, "oid": oid},
                )
                self._append_event(conn, rid, oid, "CANCELLED", {})
                self._record_audit(
                    conn, owner_id=oid, run_id=rid, actor_type="worker", actor_id=worker_id,
                    action="cancelled_before_claim", from_state=run["status"], to_state="CANCELLED",
                )
                return {"skip": True}
            if run["pause_requested"] and run["status"] == "PAUSED":
                return {"skip": True}
            if run["lease_owner"] and run["lease_expires_at"] and int(run["lease_expires_at"]) > now:
                raise AgentStoreError("Another active worker currently holds this run's execution lease.", 409)
            validate_run_transition(run["status"], "PLANNING")
            token = secrets.token_urlsafe(24)
            updated = conn.execute(
                text("""UPDATE agent_runs
                        SET status = 'PLANNING', state_version = state_version + 1,
                            transition_reason = 'lease_claimed',
                            attempt_count = attempt_count + 1,
                            lease_owner = :wid, lease_token = :tok, lease_expires_at = :exp,
                            updated_at = :now
                        WHERE id = :rid AND owner_id = :oid
                        RETURNING *"""),
                {"wid": worker_id, "tok": token, "exp": now + lease_seconds, "now": now, "rid": rid, "oid": oid},
            ).mappings().one()
            steps = conn.execute(
                text("SELECT * FROM agent_steps WHERE owner_id = :oid AND run_id = :rid ORDER BY step_index ASC"),
                {"oid": oid, "rid": rid},
            ).mappings().all()
            self._record_audit(
                conn, owner_id=oid, run_id=rid, actor_type="worker", actor_id=worker_id,
                action="lease_claimed", from_state=run["status"], to_state="PLANNING",
            )
            return {
                "skip": False,
                "run": self._format_run(updated),
                "steps": [self._format_step(s) for s in steps],
                "lease_token": token,
            }

    def save_planned_steps(
        self,
        owner_id: str,
        run_id: str,
        planned_rows: list[dict[str, Any]],
        *,
        lease_token: str | None = None,
    ) -> None:
        now = int(time.time())
        with self.engine.begin() as conn:
            run = self._lock_run(conn, owner_id, run_id)
            if not run:
                raise AgentStoreError("Run not found.", 404)
            self._assert_lease(run, lease_token)
            validate_run_transition(run["status"], "RUNNING")
            rid, oid = _uuid_str(run["id"]), _uuid_str(run["owner_id"])
            for row in planned_rows:
                conn.execute(
                    text("""INSERT INTO agent_steps(
                                id, run_id, owner_id, step_index, tool_name, args_json, risk_level,
                                policy, policy_reason, status, approval_binding, untrusted_source,
                                created_at, updated_at
                            ) VALUES (
                                :id, :rid, :oid, :idx, :tname, CAST(:args AS jsonb), :risk,
                                :policy, :preason, :status, :binding, :untrusted, :now, :now
                            )"""),
                    {
                        "id": row["id"],
                        "rid": rid,
                        "oid": oid,
                        "idx": row["step_index"],
                        "tname": row["tool_name"],
                        "args": row["args_json"],
                        "risk": row["risk_level"],
                        "policy": row["policy"],
                        "preason": row["policy_reason"],
                        "status": row["status"],
                        "binding": row["approval_binding"],
                        "untrusted": bool(row["untrusted_source"]),
                        "now": now,
                    },
                )
                self._append_event(conn, rid, oid, "STEP_PLANNED", {
                    "step_index": row["step_index"],
                    "tool_name": row["tool_name"],
                    "policy": row["policy"],
                    "reason": row["policy_reason"],
                    "untrusted_source": bool(row["untrusted_source"]),
                })
            conn.execute(
                text("""UPDATE agent_runs
                        SET status = 'RUNNING', state_version = state_version + 1,
                            transition_reason = 'plan_saved', updated_at = :now
                        WHERE id = :rid AND owner_id = :oid"""),
                {"now": now, "rid": rid, "oid": oid},
            )
            self._record_audit(
                conn, owner_id=oid, run_id=rid, actor_type="worker", action="plan_saved",
                from_state=run["status"], to_state="RUNNING", metadata={"steps": len(planned_rows)},
            )

    def mark_run_running(self, owner_id: str, run_id: str, *, lease_token: str | None = None) -> None:
        now = int(time.time())
        with self.engine.begin() as conn:
            run = self._lock_run(conn, owner_id, run_id)
            if not run:
                raise AgentStoreError("Run not found.", 404)
            self._assert_lease(run, lease_token)
            validate_run_transition(run["status"], "RUNNING")
            conn.execute(
                text("""UPDATE agent_runs
                        SET status = 'RUNNING', state_version = state_version + 1,
                            transition_reason = 'resuming_steps', updated_at = :now
                        WHERE id = :rid AND owner_id = :oid"""),
                {"now": now, "rid": _uuid_str(run["id"]), "oid": _uuid_str(run["owner_id"])},
            )

    def fail_run(
        self,
        owner_id: str,
        run_id: str,
        error: str,
        *,
        lease_token: str | None = None,
        classification: str = "PERMANENT",
        step_id: str | None = None,
        error_type: str = "AgentError",
    ) -> None:
        now = int(time.time())
        with self.engine.begin() as conn:
            run = self._lock_run(conn, owner_id, run_id)
            if not run:
                return
            self._assert_lease(run, lease_token)
            rid, oid = _uuid_str(run["id"]), _uuid_str(run["owner_id"])
            if run["status"] in TERMINAL_RUN_STATES:
                return
            conn.execute(
                text("""UPDATE agent_runs
                        SET status = 'FAILED', state_version = state_version + 1,
                            transition_reason = 'failed', error = :err,
                            lease_owner = NULL, lease_token = NULL, lease_expires_at = NULL,
                            updated_at = :now
                        WHERE id = :rid AND owner_id = :oid"""),
                {"err": error, "now": now, "rid": rid, "oid": oid},
            )
            self._record_error(
                conn,
                owner_id=oid,
                run_id=rid,
                step_id=step_id,
                error_type=error_type,
                classification=classification,
                message=error,
            )
            self._append_event(conn, rid, oid, "FAILED", {"error": error})
            self._record_audit(
                conn, owner_id=oid, run_id=rid, step_id=step_id, actor_type="worker",
                action="run_failed", from_state=run["status"], to_state="FAILED", reason=error,
            )

    def load_run_and_steps(self, owner_id: str, run_id: str) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
        owner_uuid = _validate_uuid(owner_id, "owner_id")
        run_uuid = _validate_uuid(run_id, "run_id")
        with self.engine.connect() as conn:
            run = conn.execute(
                text("SELECT * FROM agent_runs WHERE owner_id = :oid AND id = :rid"),
                {"oid": owner_uuid, "rid": run_uuid},
            ).mappings().first()
            if not run:
                return None, []
            steps = conn.execute(
                text("SELECT * FROM agent_steps WHERE owner_id = :oid AND run_id = :rid ORDER BY step_index ASC"),
                {"oid": owner_uuid, "rid": run_uuid},
            ).mappings().all()
        return self._format_run(run), [self._format_step(s) for s in steps]

    def check_step_controls(
        self,
        owner_id: str,
        run_id: str,
        step_id: str,
        step_index: int,
        *,
        lease_token: str | None = None,
    ) -> str | None:
        now = int(time.time())
        with self.engine.begin() as conn:
            run = self._lock_run(conn, owner_id, run_id)
            if not run:
                raise AgentStoreError("Run not found.", 404)
            self._assert_lease(run, lease_token)
            rid, oid = _uuid_str(run["id"]), _uuid_str(run["owner_id"])
            if run["cancel_requested"]:
                conn.execute(
                    text("UPDATE agent_steps SET status = 'CANCELLED', updated_at = :now WHERE id = :sid AND owner_id = :oid"),
                    {"now": now, "sid": step_id, "oid": oid},
                )
                conn.execute(
                    text("""UPDATE agent_runs
                            SET status = 'CANCELLED', state_version = state_version + 1,
                                transition_reason = 'cancel_requested',
                                lease_owner = NULL, lease_token = NULL, lease_expires_at = NULL,
                                updated_at = :now
                            WHERE id = :rid AND owner_id = :oid"""),
                    {"now": now, "rid": rid, "oid": oid},
                )
                self._append_event(conn, rid, oid, "CANCELLED", {"at_step": step_index})
                return "CANCELLED"
            if run["pause_requested"]:
                conn.execute(
                    text("""UPDATE agent_runs
                            SET status = 'PAUSED', state_version = state_version + 1,
                                transition_reason = 'pause_requested',
                                lease_owner = NULL, lease_token = NULL, lease_expires_at = NULL,
                                updated_at = :now
                            WHERE id = :rid AND owner_id = :oid"""),
                    {"now": now, "rid": rid, "oid": oid},
                )
                self._append_event(conn, rid, oid, "PAUSED", {"next_step": step_index})
                return "PAUSED"
        return None

    def get_step_approval_context(self, owner_id: str, step_id: str) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        owner_uuid = _validate_uuid(owner_id, "owner_id")
        step_uuid = _validate_uuid(step_id, "step_id")
        with self.engine.connect() as conn:
            intent = conn.execute(
                text("SELECT * FROM provider_intents WHERE owner_id = :oid AND step_id = :sid"),
                {"oid": owner_uuid, "sid": step_uuid},
            ).mappings().first()
            approval = conn.execute(
                text("SELECT * FROM agent_approvals WHERE owner_id = :oid AND step_id = :sid"),
                {"oid": owner_uuid, "sid": step_uuid},
            ).mappings().first()
        return (
            {**dict(intent), "id": _uuid_str(intent["id"]), "step_id": _uuid_str(intent["step_id"])} if intent else None,
            dict(approval) if approval else None,
        )

    def mark_intent_unknown_and_reconciling(
        self,
        owner_id: str,
        run_id: str,
        step_id: str,
        intent_id: str,
        idempotency_key: str,
        detail: str,
        *,
        lease_token: str | None = None,
    ) -> None:
        now = int(time.time())
        with self.engine.begin() as conn:
            run = self._lock_run(conn, owner_id, run_id)
            if not run:
                return
            self._assert_lease(run, lease_token)
            rid, oid = _uuid_str(run["id"]), _uuid_str(run["owner_id"])
            conn.execute(
                text("UPDATE provider_intents SET status = 'UNKNOWN_OUTCOME', detail = :d, updated_at = :now WHERE id = :iid AND owner_id = :oid"),
                {"d": detail, "now": now, "iid": intent_id, "oid": oid},
            )
            conn.execute(
                text("UPDATE agent_steps SET status = 'RECONCILING', error = 'External write outcome unknown.', updated_at = :now WHERE id = :sid AND owner_id = :oid"),
                {"now": now, "sid": step_id, "oid": oid},
            )
            conn.execute(
                text("""UPDATE agent_runs
                        SET status = 'RECONCILING', state_version = state_version + 1,
                            transition_reason = 'external_outcome_unknown',
                            lease_owner = NULL, lease_token = NULL, lease_expires_at = NULL,
                            error = 'External write outcome unknown. Reconcile before retrying.',
                            updated_at = :now
                        WHERE id = :rid AND owner_id = :oid"""),
                {"now": now, "rid": rid, "oid": oid},
            )
            self._record_error(
                conn, owner_id=oid, run_id=rid, step_id=step_id,
                error_type="ExternalOutcomeUnknown", classification="RECONCILIATION", message=detail,
            )
            self._append_event(conn, rid, oid, "RECONCILING", {"intent_id": intent_id, "idempotency_key": idempotency_key})

    def hold_run_awaiting_approval(self, owner_id: str, run_id: str, *, lease_token: str | None = None) -> None:
        now = int(time.time())
        with self.engine.begin() as conn:
            run = self._lock_run(conn, owner_id, run_id)
            if not run:
                return
            self._assert_lease(run, lease_token)
            conn.execute(
                text("""UPDATE agent_runs
                        SET status = 'AWAITING_APPROVAL', state_version = state_version + 1,
                            transition_reason = 'awaiting_existing_approval',
                            lease_owner = NULL, lease_token = NULL, lease_expires_at = NULL,
                            updated_at = :now
                        WHERE id = :rid AND owner_id = :oid"""),
                {"now": now, "rid": _uuid_str(run["id"]), "oid": _uuid_str(run["owner_id"])},
            )

    def execute_allow_step_tx(
        self,
        owner_id: str,
        run_id: str,
        step: dict[str, Any],
        args: dict[str, Any],
        *,
        lease_token: str | None = None,
    ) -> None:
        now = int(time.time())
        step_id = step["id"]
        with self.engine.begin() as conn:
            run = self._lock_run(conn, owner_id, run_id)
            if not run:
                raise AgentStoreError("Run not found.", 404)
            self._assert_lease(run, lease_token)
            rid, oid = _uuid_str(run["id"]), _uuid_str(run["owner_id"])
            updated_step = conn.execute(
                text("""UPDATE agent_steps
                        SET status = 'RUNNING', attempt = attempt + 1, updated_at = :now
                        WHERE id = :sid AND owner_id = :oid
                        RETURNING attempt"""),
                {"now": now, "sid": step_id, "oid": oid},
            ).scalar_one()
            inv_id = str(uuid.uuid4())
            conn.execute(
                text("""INSERT INTO agent_tool_invocations(
                            id, run_id, step_id, owner_id, attempt, tool_name, args_json, status
                        ) VALUES (
                            :id, :rid, :sid, :oid, :att, :tname, CAST(:args AS jsonb), 'STARTED'
                        )"""),
                {
                    "id": inv_id,
                    "rid": rid,
                    "sid": step_id,
                    "oid": oid,
                    "att": int(updated_step),
                    "tname": step["tool_name"],
                    "args": _json_dumps(args),
                },
            )
            self._append_event(conn, rid, oid, "STEP_STARTED", {
                "step_index": step["step_index"],
                "tool_name": step["tool_name"],
            })

            done_at = int(time.time())
            evidence: list[dict[str, Any]] = []
            if step["tool_name"] == "list_tasks":
                st_filter = args.get("status", "all")
                rows = conn.execute(
                    text("""SELECT id, title, status, version, created_at FROM agent_tasks
                            WHERE owner_id = :oid AND (:st = 'all' OR status = :st)
                            ORDER BY id ASC"""),
                    {"oid": oid, "st": st_filter},
                ).mappings().all()
                matches = [
                    {
                        "id": int(r["id"]),
                        "title": r["title"],
                        "status": r["status"],
                        "version": int(r["version"]),
                        "created_at": _ts_value(r["created_at"]),
                    }
                    for r in rows
                ]
                result_payload: dict[str, Any] = {"filter": st_filter, "tasks": matches}
                evidence.append({"source": "agent_tasks", "count": len(matches), "filter": st_filter})
            elif step["tool_name"] == "create_task":
                row = conn.execute(
                    text("""INSERT INTO agent_tasks(owner_id, title)
                            VALUES (:oid, :title)
                            RETURNING id, title, status, version, created_at"""),
                    {"oid": oid, "title": args["title"]},
                ).mappings().one()
                created = {
                    "id": int(row["id"]),
                    "title": row["title"],
                    "status": row["status"],
                    "version": int(row["version"]),
                    "created_at": _ts_value(row["created_at"]),
                }
                result_payload = created
                evidence.append({"source": "agent_tasks", "task_id": created["id"], "version": created["version"]})
            elif step["tool_name"] == "inspect_repo_status":
                result_payload = {"target": args["target"], "command": "git status --short --branch", "status": "allowlisted"}
                evidence.append({"source": "sentinel", "target": args["target"]})
            else:
                raise AgentStoreError(f"Unsupported allow step tool {step['tool_name']!r}.", 422)

            cp = {"verified_at": done_at, "step_index": step["step_index"], "tool_name": step["tool_name"]}
            conn.execute(
                text("""UPDATE agent_steps
                        SET status = 'VERIFIED', checkpoint_json = CAST(:cp AS jsonb),
                            evidence_json = CAST(:ev AS jsonb), result_json = CAST(:res AS jsonb),
                            updated_at = :now
                        WHERE id = :sid AND owner_id = :oid"""),
                {
                    "cp": _json_dumps(cp),
                    "ev": _json_dumps(evidence),
                    "res": _json_dumps(result_payload),
                    "now": done_at,
                    "sid": step_id,
                    "oid": oid,
                },
            )
            conn.execute(
                text("""UPDATE agent_tool_invocations
                        SET status = 'SUCCEEDED', result_json = CAST(:res AS jsonb), finished_at = now()
                        WHERE id = :id"""),
                {"res": _json_dumps(result_payload), "id": inv_id},
            )
            self._record_checkpoint(
                conn, owner_id=oid, run_id=rid, step_id=step_id,
                state_version=int(run["state_version"]), checkpoint=cp,
            )
            conn.execute(
                text("""INSERT INTO agent_receipts(
                            run_id, step_id, owner_id, tool_name, source, verified_json, binding_hash, recorded_at
                        ) VALUES (
                            :rid, :sid, :oid, :tname, 'agent-engine', CAST(:res AS jsonb), :binding, :now
                        )"""),
                {
                    "rid": rid, "sid": step_id, "oid": oid, "tname": step["tool_name"],
                    "res": _json_dumps(result_payload), "binding": step["approval_binding"], "now": done_at,
                },
            )
            conn.execute(
                text("UPDATE agent_runs SET steps_completed = steps_completed + 1, updated_at = :now WHERE id = :rid AND owner_id = :oid"),
                {"now": done_at, "rid": rid, "oid": oid},
            )
            self._append_event(conn, rid, oid, "STEP_VERIFIED", {
                "step_index": step["step_index"],
                "tool_name": step["tool_name"],
                "evidence": evidence,
            })
            self._record_audit(
                conn, owner_id=oid, run_id=rid, step_id=step_id, actor_type="worker",
                action="step_verified", target_type="tool", target_id=step["tool_name"],
                from_state="RUNNING", to_state="VERIFIED",
            )

    def open_approval_tx(
        self,
        owner_id: str,
        run_id: str,
        step: dict[str, Any],
        args: dict[str, Any],
        *,
        lease_token: str | None = None,
    ) -> bool:
        now = int(time.time())
        target_task_id: int | None = None
        target_title: str | None = None
        target_version: int | None = None
        resource_version: str | None = None
        target_label = step["tool_name"]
        before: dict[str, Any] = {}
        after: dict[str, Any] = {}

        if step["tool_name"] == "complete_task":
            open_tasks = self.list_tasks(owner_id, "open")
            if args.get("task_id") is not None:
                matches = [t for t in open_tasks if t["id"] == args["task_id"]]
            else:
                matches = [t for t in open_tasks if t["title"].casefold() == str(args.get("title", "")).casefold()]
            if len(matches) != 1:
                reason = (
                    "Multiple open tasks match that title. Specify an exact task ID."
                    if len(matches) > 1
                    else "No unique open task found for completion."
                )
                with self.engine.begin() as conn:
                    run = self._lock_run(conn, owner_id, run_id)
                    if not run:
                        raise AgentStoreError("Run not found.", 404)
                    self._assert_lease(run, lease_token)
                    if run["status"] in TERMINAL_RUN_STATES:
                        return False
                    rid, oid = _uuid_str(run["id"]), _uuid_str(run["owner_id"])
                    conn.execute(
                        text("UPDATE agent_steps SET status = 'FAILED', error = :err, updated_at = :now WHERE id = :sid AND owner_id = :oid"),
                        {"err": reason, "now": now, "sid": step["id"], "oid": oid},
                    )
                    conn.execute(
                        text("""UPDATE agent_runs
                                SET status = 'FAILED', state_version = state_version + 1,
                                    transition_reason = 'approval_target_invalid', error = :err,
                                    lease_owner = NULL, lease_token = NULL, lease_expires_at = NULL,
                                    updated_at = :now
                                WHERE id = :rid AND owner_id = :oid"""),
                        {"err": reason, "now": now, "rid": rid, "oid": oid},
                    )
                    self._record_error(
                        conn, owner_id=oid, run_id=rid, step_id=step["id"],
                        error_type="ApprovalTargetError", classification="PERMANENT", message=reason,
                    )
                    self._append_event(conn, rid, oid, "FAILED", {"error": reason})
                    self._record_audit(
                        conn, owner_id=oid, run_id=rid, step_id=step["id"], actor_type="worker",
                        action="run_failed", from_state=run["status"], to_state="FAILED", reason=reason,
                    )
                return False
            t = matches[0]
            target_task_id, target_title, target_version = t["id"], t["title"], t["version"]
            resource_version = f"v{t['version']}"
            target_label = f"Complete #{t['id']} · {t['title']}"
            before = {"id": t["id"], "title": t["title"], "status": "open", "version": t["version"]}
            after = {"id": t["id"], "title": t["title"], "status": "completed", "version": t["version"] + 1}
        elif step["tool_name"] == "notify_external_webhook":
            target_label = f"Send update to {args['destination']}"
            before = {"destination": args["destination"], "dispatched": False}
            after = {"destination": args["destination"], "summary": args["summary"], "idempotency_key": args["idempotency_key"]}

        token = secrets.token_urlsafe(32)
        with self.engine.begin() as conn:
            run = self._lock_run(conn, owner_id, run_id)
            if not run:
                raise AgentStoreError("Run not found.", 404)
            self._assert_lease(run, lease_token)
            rid, oid = _uuid_str(run["id"]), _uuid_str(run["owner_id"])
            validate_run_transition(run["status"], "AWAITING_APPROVAL")
            # Compute binding against the resolved target version (covers title-based complete_task).
            binding = compute_approval_binding(
                oid,
                rid,
                step["id"],
                step["tool_name"],
                args,
                target_version,
                policy_version=POLICY_VERSION,
                resource_version=resource_version,
            )
            conn.execute(
                text("UPDATE agent_steps SET approval_binding = :b WHERE id = :sid AND owner_id = :oid"),
                {"b": binding, "sid": step["id"], "oid": oid},
            )
            conn.execute(
                text("""INSERT INTO agent_approvals(
                            token, run_id, step_id, owner_id, tool_name, target_label,
                            before_json, after_json, binding_hash, estimated_cost_usd,
                            target_task_id, target_title, target_version, resource_version,
                            policy_version, expires_at, decision, created_at
                        ) VALUES (
                            :tok, :rid, :sid, :oid, :tname, :label,
                            CAST(:before AS jsonb), CAST(:after AS jsonb), :binding, 0,
                            :ttid, :ttitle, :tver, :rver,
                            :pver, :exp, 'PENDING', :now
                        )"""),
                {
                    "tok": token, "rid": rid, "sid": step["id"], "oid": oid, "tname": step["tool_name"],
                    "label": target_label, "before": _json_dumps(before), "after": _json_dumps(after),
                    "binding": binding,
                    "ttid": target_task_id, "ttitle": target_title, "tver": target_version,
                    "rver": resource_version, "pver": POLICY_VERSION,
                    "exp": now + APPROVAL_TTL_SECONDS, "now": now,
                },
            )
            conn.execute(
                text("UPDATE agent_steps SET status = 'AWAITING_APPROVAL', updated_at = :now WHERE id = :sid AND owner_id = :oid"),
                {"now": now, "sid": step["id"], "oid": oid},
            )
            conn.execute(
                text("""UPDATE agent_runs
                        SET status = 'AWAITING_APPROVAL', state_version = state_version + 1,
                            transition_reason = 'approval_requested',
                            lease_owner = NULL, lease_token = NULL, lease_expires_at = NULL,
                            updated_at = :now
                        WHERE id = :rid AND owner_id = :oid"""),
                {"now": now, "rid": rid, "oid": oid},
            )
            self._append_event(conn, rid, oid, "AWAITING_APPROVAL", {
                "step_index": step["step_index"],
                "tool_name": step["tool_name"],
                "target_label": target_label,
                "expires_at": now + APPROVAL_TTL_SECONDS,
            })
            self._record_audit(
                conn, owner_id=oid, run_id=rid, step_id=step["id"], actor_type="policy",
                action="approval_requested", target_type="agent_approval", target_id=step["id"],
                from_state=run["status"], to_state="AWAITING_APPROVAL",
            )
        return True

    def finalize_run_verified(self, owner_id: str, run_id: str, *, lease_token: str | None = None) -> None:
        now = int(time.time())
        with self.engine.begin() as conn:
            run = self._lock_run(conn, owner_id, run_id)
            if not run:
                raise AgentStoreError("Run not found.", 404)
            self._assert_lease(run, lease_token)
            rid, oid = _uuid_str(run["id"]), _uuid_str(run["owner_id"])
            validate_run_transition(run["status"], "VERIFIED")
            verified_count = int(conn.execute(
                text("SELECT COUNT(*) FROM agent_steps WHERE owner_id = :oid AND run_id = :rid AND status = 'VERIFIED'"),
                {"oid": oid, "rid": rid},
            ).scalar_one())
            summary = f"Completed and verified {verified_count} {'step' if verified_count == 1 else 'steps'}."
            conn.execute(
                text("""UPDATE agent_runs
                        SET status = 'VERIFIED', state_version = state_version + 1,
                            transition_reason = 'all_steps_verified',
                            steps_completed = :cnt, summary = :summary,
                            lease_owner = NULL, lease_token = NULL, lease_expires_at = NULL,
                            updated_at = :now
                        WHERE id = :rid AND owner_id = :oid"""),
                {"cnt": verified_count, "summary": summary, "now": now, "rid": rid, "oid": oid},
            )
            self._append_event(conn, rid, oid, "VERIFIED", {"summary": summary, "steps_verified": verified_count})
            self._record_audit(
                conn, owner_id=oid, run_id=rid, actor_type="worker", action="run_verified",
                from_state=run["status"], to_state="VERIFIED", reason=summary,
            )

    def decide_approval_tx(
        self,
        owner_id: str,
        run_id: str,
        token: str,
        decision: str,
        *,
        idempotency_key: str | None = None,
    ) -> tuple[str, dict[str, Any] | None]:
        if decision not in ("APPROVED", "REJECTED"):
            raise AgentStoreError("Decision must be APPROVED or REJECTED.", 422)
        now = int(time.time())
        stale_err: str | None = None
        expired_err: str | None = None
        with self.engine.begin() as conn:
            run = self._lock_run(conn, owner_id, run_id)
            if not run:
                raise AgentStoreError("Run not found.", 404)
            rid, oid = _uuid_str(run["id"]), _uuid_str(run["owner_id"])

            pin = conn.execute(
                text("""SELECT * FROM agent_approvals
                        WHERE token = :tok AND owner_id = :oid AND run_id = :rid
                        FOR UPDATE"""),
                {"tok": token, "oid": oid, "rid": rid},
            ).mappings().first()
            if not pin:
                raise AgentStoreError("Approval not found for this owner.", 404)

            if (
                idempotency_key
                and pin["idempotency_key"] == idempotency_key
                and pin["decision"] != "PENDING"
            ):
                if pin["decision"] == decision:
                    return "REPLAYED", None
                raise AgentStoreError("Idempotency key was already used with a different approval decision.", 409)

            if run["status"] == "PAUSED" or run["pause_requested"]:
                raise AgentStoreError("Run is paused. Resume the run before deciding this approval.", 409)
            if run["status"] == "CANCELLED" or run["cancel_requested"]:
                raise AgentStoreError("Run was cancelled. No approval can be executed.", 409)
            if pin["decision"] != "PENDING":
                raise AgentStoreError(f"Approval already finalized ({pin['decision']}).", 409)

            if int(pin["expires_at"]) <= now:
                conn.execute(
                    text("""UPDATE agent_approvals
                            SET decision = 'EXPIRED', decided_at = :now, decision_reason = 'ttl_expired',
                                idempotency_key = :ikey
                            WHERE token = :tok"""),
                    {"now": now, "ikey": idempotency_key, "tok": token},
                )
                conn.execute(
                    text("UPDATE agent_steps SET status = 'FAILED', error = 'Approval expired.', updated_at = :now WHERE id = :sid"),
                    {"now": now, "sid": pin["step_id"]},
                )
                conn.execute(
                    text("""UPDATE agent_runs
                            SET status = 'FAILED', state_version = state_version + 1,
                                transition_reason = 'approval_expired', error = 'Approval expired.',
                                updated_at = :now
                            WHERE id = :rid"""),
                    {"now": now, "rid": rid},
                )
                expired_err = "Approval expired. Start a new run."
            else:
                step = conn.execute(
                    text("SELECT * FROM agent_steps WHERE id = :sid AND owner_id = :oid FOR UPDATE"),
                    {"sid": pin["step_id"], "oid": oid},
                ).mappings().one()
                if decision == "REJECTED":
                    conn.execute(
                        text("""UPDATE agent_approvals
                                SET decision = 'REJECTED', decided_at = :now, decision_reason = 'owner_rejected',
                                    idempotency_key = :ikey
                                WHERE token = :tok"""),
                        {"now": now, "ikey": idempotency_key, "tok": token},
                    )
                    conn.execute(
                        text("UPDATE agent_steps SET status = 'CANCELLED', updated_at = :now WHERE id = :sid"),
                        {"now": now, "sid": pin["step_id"]},
                    )
                    conn.execute(
                        text("""UPDATE agent_runs
                                SET status = 'CANCELLED', state_version = state_version + 1,
                                    transition_reason = 'approval_rejected', summary = 'Cancelled by owner.',
                                    updated_at = :now
                                WHERE id = :rid"""),
                        {"now": now, "rid": rid},
                    )
                    self._append_event(conn, rid, oid, "CANCELLED", {"decision": "REJECTED", "tool_name": pin["tool_name"]})
                    self._record_audit(
                        conn, owner_id=oid, run_id=rid, step_id=_uuid_str(pin["step_id"]),
                        actor_type="owner", actor_id=oid, action="approval_rejected",
                        from_state=run["status"], to_state="CANCELLED",
                    )
                    return "CANCELLED", None

                # Verify immutable approval binding matches current persisted step args + versions!
                step_args = _parse_json(step["args_json"], {})
                recomputed = compute_approval_binding(
                    oid,
                    rid,
                    _uuid_str(pin["step_id"]),
                    pin["tool_name"],
                    step_args,
                    int(pin["target_version"]) if pin["target_version"] is not None else None,
                    policy_version=pin["policy_version"],
                    resource_version=pin["resource_version"],
                )
                if recomputed != pin["binding_hash"]:
                    conn.execute(
                        text("""UPDATE agent_approvals
                                SET decision = 'STALE', decided_at = :now, decision_reason = 'binding_mismatch',
                                    idempotency_key = :ikey
                                WHERE token = :tok"""),
                        {"now": now, "ikey": idempotency_key, "tok": token},
                    )
                    conn.execute(
                        text("UPDATE agent_steps SET status = 'FAILED', error = 'Approval binding mismatch.', updated_at = :now WHERE id = :sid"),
                        {"now": now, "sid": pin["step_id"]},
                    )
                    conn.execute(
                        text("""UPDATE agent_runs
                                SET status = 'FAILED', state_version = state_version + 1,
                                    transition_reason = 'binding_mismatch', error = 'Approval arguments were altered.',
                                    updated_at = :now
                                WHERE id = :rid"""),
                        {"now": now, "rid": rid},
                    )
                    stale_err = "Approval binding mismatch; execution blocked."
                elif pin["tool_name"] == "complete_task":
                    changed = conn.execute(
                        text("""UPDATE agent_tasks SET status = 'completed', version = version + 1
                                WHERE owner_id = :oid AND id = :tid AND title = :title
                                  AND version = :ver AND status = 'open'"""),
                        {
                            "oid": oid,
                            "tid": pin["target_task_id"],
                            "title": pin["target_title"],
                            "ver": pin["target_version"],
                        },
                    ).rowcount
                    if changed != 1:
                        conn.execute(
                            text("""UPDATE agent_approvals
                                    SET decision = 'STALE', decided_at = :now, decision_reason = 'target_changed',
                                        idempotency_key = :ikey
                                    WHERE token = :tok"""),
                            {"now": now, "ikey": idempotency_key, "tok": token},
                        )
                        conn.execute(
                            text("UPDATE agent_steps SET status = 'FAILED', error = 'Task changed before approval.', updated_at = :now WHERE id = :sid"),
                            {"now": now, "sid": pin["step_id"]},
                        )
                        conn.execute(
                            text("""UPDATE agent_runs
                                    SET status = 'FAILED', state_version = state_version + 1,
                                        transition_reason = 'target_changed', error = 'Task changed before approval.',
                                        updated_at = :now
                                    WHERE id = :rid"""),
                            {"now": now, "rid": rid},
                        )
                        stale_err = "Task changed before confirmation. Review and retry."
                    else:
                        conn.execute(
                            text("""UPDATE agent_approvals
                                    SET decision = 'APPROVED', decided_at = :now, decision_reason = 'owner_approved',
                                        idempotency_key = :ikey
                                    WHERE token = :tok"""),
                            {"now": now, "ikey": idempotency_key, "tok": token},
                        )
                        verified_row = conn.execute(
                            text("SELECT id, title, status, version FROM agent_tasks WHERE owner_id = :oid AND id = :tid"),
                            {"oid": oid, "tid": pin["target_task_id"]},
                        ).mappings().first()
                        expected = {
                            "id": int(pin["target_task_id"]),
                            "title": pin["target_title"],
                            "status": "completed",
                            "version": int(pin["target_version"]) + 1,
                        }
                        actual = (
                            {
                                "id": int(verified_row["id"]),
                                "title": verified_row["title"],
                                "status": verified_row["status"],
                                "version": int(verified_row["version"]),
                            }
                            if verified_row
                            else None
                        )
                        if actual != expected:
                            # Raising inside engine.begin() rolls back task update, approval decision, and receipt!
                            raise AgentStoreError("Verification mismatch; database transaction rolled back.", 409)
                        cp = {"verified_at": now, "task_id": actual["id"], "version": actual["version"]}
                        evidence = [{"source": "agent_tasks", "task_id": actual["id"], "version": actual["version"]}]
                        conn.execute(
                            text("""UPDATE agent_steps
                                    SET status = 'VERIFIED', checkpoint_json = CAST(:cp AS jsonb),
                                        result_json = CAST(:res AS jsonb), evidence_json = CAST(:ev AS jsonb),
                                        updated_at = :now
                                    WHERE id = :sid"""),
                            {
                                "cp": _json_dumps(cp),
                                "res": _json_dumps(actual),
                                "ev": _json_dumps(evidence),
                                "now": now,
                                "sid": pin["step_id"],
                            },
                        )
                        self._record_checkpoint(
                            conn, owner_id=oid, run_id=rid, step_id=_uuid_str(pin["step_id"]),
                            state_version=int(run["state_version"]) + 1, checkpoint=cp,
                        )
                        conn.execute(
                            text("""INSERT INTO agent_receipts(
                                        run_id, step_id, owner_id, tool_name, source, verified_json, binding_hash, recorded_at
                                    ) VALUES (
                                        :rid, :sid, :oid, 'complete_task', 'owner-approval',
                                        CAST(:res AS jsonb), :binding, :now
                                    )"""),
                            {
                                "rid": rid, "sid": pin["step_id"], "oid": oid,
                                "res": _json_dumps(actual), "binding": pin["binding_hash"], "now": now,
                            },
                        )
                        cont_token = secrets.token_urlsafe(24)
                        conn.execute(
                            text("""UPDATE agent_runs
                                    SET steps_completed = steps_completed + 1, status = 'RUNNING',
                                        state_version = state_version + 1, transition_reason = 'approval_approved',
                                        lease_owner = 'approval-continuation', lease_token = :ltok,
                                        lease_expires_at = :lexp, updated_at = :now
                                    WHERE id = :rid"""),
                            {"ltok": cont_token, "lexp": now + DEFAULT_LEASE_SECONDS, "now": now, "rid": rid},
                        )
                        self._append_event(conn, rid, oid, "STEP_VERIFIED", {
                            "step_index": int(step["step_index"]),
                            "tool_name": "complete_task",
                            "target_id": actual["id"],
                        })
                        self._record_audit(
                            conn, owner_id=oid, run_id=rid, step_id=_uuid_str(pin["step_id"]),
                            actor_type="owner", actor_id=oid, action="approval_approved",
                            from_state=run["status"], to_state="RUNNING",
                        )
                        return "ADVANCED", {"lease_token": cont_token}
                elif pin["tool_name"] == "notify_external_webhook":
                    conn.execute(
                        text("""UPDATE agent_approvals
                                SET decision = 'APPROVED', decided_at = :now, decision_reason = 'owner_approved',
                                    idempotency_key = :ikey
                                WHERE token = :tok"""),
                        {"now": now, "ikey": idempotency_key, "tok": token},
                    )
                    intent_id = str(uuid.uuid4())
                    conn.execute(
                        text("""INSERT INTO provider_intents(
                                    id, run_id, step_id, owner_id, provider_idempotency_key,
                                    destination, payload_json, status, created_at, updated_at
                                ) VALUES (
                                    :id, :rid, :sid, :oid, :pkey, :dest, CAST(:payload AS jsonb),
                                    'PENDING', :now, :now
                                )"""),
                        {
                            "id": intent_id, "rid": rid, "sid": pin["step_id"], "oid": oid,
                            "pkey": step_args["idempotency_key"], "dest": step_args["destination"],
                            "payload": _json_dumps(step_args), "now": now,
                        },
                    )
                    conn.execute(
                        text("UPDATE agent_steps SET status = 'RUNNING', updated_at = :now WHERE id = :sid"),
                        {"now": now, "sid": pin["step_id"]},
                    )
                    conn.execute(
                        text("""UPDATE agent_runs
                                SET status = 'RUNNING', state_version = state_version + 1,
                                    transition_reason = 'external_intent_persisted', updated_at = :now
                                WHERE id = :rid"""),
                        {"now": now, "rid": rid},
                    )
                    self._record_audit(
                        conn, owner_id=oid, run_id=rid, step_id=_uuid_str(pin["step_id"]),
                        actor_type="owner", actor_id=oid, action="approval_approved_external",
                        from_state=run["status"], to_state="RUNNING",
                    )
                    return "DISPATCH_EXTERNAL", {
                        "step_id": _uuid_str(pin["step_id"]),
                        "binding_hash": pin["binding_hash"],
                    }

        if expired_err:
            raise AgentStoreError(expired_err, 409)
        if stale_err:
            raise AgentStoreError(stale_err, 409)
        return "ADVANCED", None

    def begin_external_dispatch(self, owner_id: str, run_id: str, step_id: str) -> dict[str, Any] | None:
        now = int(time.time())
        with self.engine.begin() as conn:
            run = self._lock_run(conn, owner_id, run_id)
            if not run:
                return None
            oid = _uuid_str(run["owner_id"])
            sid = _validate_uuid(step_id, "step_id")
            intent = conn.execute(
                text("""SELECT * FROM provider_intents
                        WHERE owner_id = :oid AND step_id = :sid FOR UPDATE"""),
                {"oid": oid, "sid": sid},
            ).mappings().first()
            if not intent:
                return None
            if intent["status"] == "UNKNOWN_OUTCOME":
                raise AgentStoreError("Outcome unknown after timeout; reconcile before retrying.", 409)
            if intent["status"] != "PENDING":
                return None
            if run["status"] in ("CANCELLED", "CANCELLATION_REQUESTED") or run["cancel_requested"]:
                conn.execute(
                    text("""UPDATE provider_intents
                            SET status = 'FAILED', detail = 'Cancelled before external dispatch.', updated_at = :now
                            WHERE id = :iid AND status = 'PENDING'"""),
                    {"now": now, "iid": intent["id"]},
                )
                conn.execute(
                    text("UPDATE agent_steps SET status = 'CANCELLED', updated_at = :now WHERE id = :sid AND owner_id = :oid"),
                    {"now": now, "sid": sid, "oid": oid},
                )
                return None
            if run["status"] == "PAUSED" or run["pause_requested"]:
                return None
            updated = conn.execute(
                text("""UPDATE provider_intents
                        SET status = 'DISPATCHED', updated_at = :now
                        WHERE id = :iid AND status = 'PENDING'"""),
                {"now": now, "iid": intent["id"]},
            ).rowcount
            if updated != 1:
                return None
            # Attach a bounded lease expiry so crash after dispatch enters RECONCILING via reclaim_expired_leases.
            conn.execute(
                text("""UPDATE agent_runs
                        SET lease_owner = 'external-dispatch',
                            lease_expires_at = :exp,
                            updated_at = :now
                        WHERE id = :rid AND owner_id = :oid"""),
                {"exp": now + DEFAULT_LEASE_SECONDS, "now": now, "rid": _uuid_str(run["id"]), "oid": oid},
            )
            return {
                **dict(intent),
                "id": _uuid_str(intent["id"]),
                "run_id": _uuid_str(intent["run_id"]),
                "step_id": _uuid_str(intent["step_id"]),
                "owner_id": _uuid_str(intent["owner_id"]),
                "payload_json": _json_dumps(_parse_json(intent["payload_json"], {})),
            }

    def finish_external_dispatch(
        self,
        owner_id: str,
        run_id: str,
        step_id: str,
        intent: dict[str, Any],
        binding_hash: str,
        outcome: dict[str, Any],
    ) -> str:
        now = int(time.time())
        status = outcome.get("status", "FAILED")
        if status == "CONFIRMED":
            with self.engine.begin() as conn:
                run = self._lock_run(conn, owner_id, run_id)
                conn.execute(
                    text("""UPDATE provider_intents
                            SET status = 'CONFIRMED', provider_ref = :pref, detail = :detail, updated_at = :now
                            WHERE id = :iid"""),
                    {"pref": outcome.get("provider_ref"), "detail": outcome.get("detail", ""), "now": now, "iid": intent["id"]},
                )
                verified = {
                    "provider_ref": outcome.get("provider_ref"),
                    "destination": intent["destination"],
                    "idempotency_key": intent["provider_idempotency_key"],
                }
                conn.execute(
                    text("UPDATE agent_steps SET status = 'VERIFIED', result_json = CAST(:res AS jsonb), updated_at = :now WHERE id = :sid"),
                    {"res": _json_dumps(verified), "now": now, "sid": step_id},
                )
                conn.execute(
                    text("""INSERT INTO agent_receipts(
                                run_id, step_id, owner_id, tool_name, source, verified_json, binding_hash, recorded_at
                            ) VALUES (
                                :rid, :sid, :oid, 'notify_external_webhook', 'provider-confirmed',
                                CAST(:res AS jsonb), :binding, :now
                            )"""),
                    {"rid": run_id, "sid": step_id, "oid": owner_id, "res": _json_dumps(verified), "binding": binding_hash, "now": now},
                )
                cancelled = bool(
                    run and (run["status"] in ("CANCELLED", "CANCELLATION_REQUESTED") or run["cancel_requested"])
                )
                if run and not cancelled:
                    conn.execute(
                        text("""UPDATE agent_runs
                                SET status = 'RUNNING', state_version = state_version + 1,
                                    lease_owner = NULL, lease_token = NULL, lease_expires_at = NULL,
                                    steps_completed = steps_completed + 1, updated_at = :now
                                WHERE id = :rid"""),
                        {"now": now, "rid": run_id},
                    )
                elif run and cancelled:
                    conn.execute(
                        text("""UPDATE agent_runs
                                SET lease_owner = NULL, lease_token = NULL, lease_expires_at = NULL,
                                    steps_completed = steps_completed + 1, updated_at = :now
                                WHERE id = :rid"""),
                        {"now": now, "rid": run_id},
                    )
                self._append_event(conn, run_id, owner_id, "STEP_VERIFIED", {
                    "tool_name": "notify_external_webhook",
                    "provider_ref": outcome.get("provider_ref"),
                    "completed_after_cancel": cancelled,
                })
                return "CONFIRMED_CANCELLED" if cancelled else "CONFIRMED"
        detail = outcome.get("detail", "Dispatch failed")
        with self.engine.begin() as conn:
            conn.execute(
                text("UPDATE provider_intents SET status = 'FAILED', detail = :d, updated_at = :now WHERE id = :iid"),
                {"d": detail, "now": now, "iid": intent["id"]},
            )
            conn.execute(
                text("UPDATE agent_steps SET status = 'FAILED', error = :d, updated_at = :now WHERE id = :sid"),
                {"d": detail, "now": now, "sid": step_id},
            )
        self.fail_run(owner_id, run_id, detail, step_id=step_id, classification="TRANSIENT")
        return "FAILED"

    def reconcile_intent_tx(
        self,
        owner_id: str,
        run_id: str,
        intent_id: str,
        provider_confirmed: bool,
        provider_ref: str = "",
    ) -> bool:
        now = int(time.time())
        with self.engine.begin() as conn:
            run = self._lock_run(conn, owner_id, run_id)
            if not run:
                raise AgentStoreError("Run not found.", 404)
            rid, oid = _uuid_str(run["id"]), _uuid_str(run["owner_id"])
            intent = conn.execute(
                text("""SELECT * FROM provider_intents
                        WHERE owner_id = :oid AND run_id = :rid AND id = :iid FOR UPDATE"""),
                {"oid": oid, "rid": rid, "iid": _validate_uuid(intent_id, "intent_id")},
            ).mappings().first()
            if not intent:
                raise AgentStoreError("Provider intent not found.", 404)
            if intent["status"] != "UNKNOWN_OUTCOME":
                raise AgentStoreError("Intent does not require reconciliation.", 409)
            step = conn.execute(
                text("SELECT * FROM agent_steps WHERE id = :sid"),
                {"sid": intent["step_id"]},
            ).mappings().one()
            if provider_confirmed:
                verified = {
                    "provider_ref": provider_ref or "reconciled",
                    "destination": intent["destination"],
                    "idempotency_key": intent["provider_idempotency_key"],
                }
                conn.execute(
                    text("""UPDATE provider_intents
                            SET status = 'CONFIRMED', provider_ref = :pref,
                                detail = 'Reconciled as confirmed', updated_at = :now
                            WHERE id = :iid"""),
                    {"pref": verified["provider_ref"], "now": now, "iid": intent["id"]},
                )
                conn.execute(
                    text("""UPDATE agent_steps
                            SET status = 'VERIFIED', result_json = CAST(:res AS jsonb), error = '', updated_at = :now
                            WHERE id = :sid"""),
                    {"res": _json_dumps(verified), "now": now, "sid": intent["step_id"]},
                )
                conn.execute(
                    text("""INSERT INTO agent_receipts(
                                run_id, step_id, owner_id, tool_name, source, verified_json, binding_hash, recorded_at
                            ) VALUES (
                                :rid, :sid, :oid, 'notify_external_webhook', 'provider-reconciled',
                                CAST(:res AS jsonb), :binding, :now
                            )"""),
                    {"rid": rid, "sid": intent["step_id"], "oid": oid, "res": _json_dumps(verified), "binding": step["approval_binding"], "now": now},
                )
                cancelled = run["status"] in ("CANCELLED", "CANCELLATION_REQUESTED") or bool(run["cancel_requested"])
                if not cancelled:
                    conn.execute(
                        text("""UPDATE agent_runs
                                SET status = 'RUNNING', state_version = state_version + 1,
                                    transition_reason = 'reconciled_confirmed', error = '',
                                    steps_completed = steps_completed + 1, updated_at = :now
                                WHERE id = :rid"""),
                        {"now": now, "rid": rid},
                    )
                else:
                    conn.execute(
                        text("UPDATE agent_runs SET steps_completed = steps_completed + 1, updated_at = :now WHERE id = :rid"),
                        {"now": now, "rid": rid},
                    )
                self._append_event(conn, rid, oid, "RECONCILED", {
                    "intent_id": _uuid_str(intent["id"]),
                    "confirmed": True,
                    "completed_after_cancel": cancelled,
                })
                return not cancelled
            conn.execute(
                text("UPDATE provider_intents SET status = 'FAILED', detail = 'Reconciled as not delivered', updated_at = :now WHERE id = :iid"),
                {"now": now, "iid": intent["id"]},
            )
            conn.execute(
                text("UPDATE agent_steps SET status = 'FAILED', error = 'Reconciled as not delivered.', updated_at = :now WHERE id = :sid"),
                {"now": now, "sid": intent["step_id"]},
            )
            conn.execute(
                text("""UPDATE agent_runs
                        SET status = 'FAILED', state_version = state_version + 1,
                            transition_reason = 'reconciled_absent',
                            error = 'External write confirmed absent after reconciliation.',
                            updated_at = :now
                        WHERE id = :rid"""),
                {"now": now, "rid": rid},
            )
            self._append_event(conn, rid, oid, "RECONCILED", {"intent_id": _uuid_str(intent["id"]), "confirmed": False})
            return False

    def pause_run_tx(self, owner_id: str, run_id: str) -> None:
        now = int(time.time())
        with self.engine.begin() as conn:
            run = self._lock_run(conn, owner_id, run_id)
            if not run:
                raise AgentStoreError("Run not found.", 404)
            if run["status"] in ("VERIFIED", "CANCELLED", "FAILED", "TIMED_OUT"):
                raise AgentStoreError("Cannot pause a finalized run.", 409)
            rid, oid = _uuid_str(run["id"]), _uuid_str(run["owner_id"])
            conn.execute(
                text("""UPDATE agent_runs
                        SET pause_requested = true, status = 'PAUSED',
                            state_version = state_version + 1, transition_reason = 'owner_paused',
                            updated_at = :now
                        WHERE id = :rid AND owner_id = :oid"""),
                {"now": now, "rid": rid, "oid": oid},
            )
            self._append_event(conn, rid, oid, "PAUSED", {"requested_by": "owner"})
            self._record_audit(
                conn, owner_id=oid, run_id=rid, actor_type="owner", actor_id=oid,
                action="run_paused", from_state=run["status"], to_state="PAUSED",
            )

    def resume_run_tx(self, owner_id: str, run_id: str) -> None:
        now = int(time.time())
        with self.engine.begin() as conn:
            run = self._lock_run(conn, owner_id, run_id)
            if not run:
                raise AgentStoreError("Run not found.", 404)
            if run["status"] not in ("PAUSED", "INTERRUPTED"):
                raise AgentStoreError("Only paused or interrupted runs can resume.", 409)
            if run["lease_owner"] and run["lease_expires_at"] and int(run["lease_expires_at"]) > now:
                raise AgentStoreError("Run still has an active execution lease. Wait for it to finish before resuming.", 409)
            rid, oid = _uuid_str(run["id"]), _uuid_str(run["owner_id"])
            conn.execute(
                text("""UPDATE agent_runs
                        SET pause_requested = false, error = '',
                            state_version = state_version + 1, transition_reason = 'owner_resumed',
                            updated_at = :now
                        WHERE id = :rid AND owner_id = :oid"""),
                {"now": now, "rid": rid, "oid": oid},
            )
            self._append_event(conn, rid, oid, "RESUMED", {"from_status": run["status"]})
            self._record_audit(
                conn, owner_id=oid, run_id=rid, actor_type="owner", actor_id=oid,
                action="run_resumed", from_state=run["status"], to_state=run["status"],
            )

    def cancel_run_tx(self, owner_id: str, run_id: str) -> None:
        now = int(time.time())
        with self.engine.begin() as conn:
            run = self._lock_run(conn, owner_id, run_id)
            if not run:
                raise AgentStoreError("Run not found.", 404)
            if run["status"] in ("VERIFIED", "CANCELLED"):
                return
            rid, oid = _uuid_str(run["id"]), _uuid_str(run["owner_id"])
            conn.execute(
                text("""UPDATE agent_approvals
                        SET decision = 'REJECTED', decided_at = :now, decision_reason = 'run_cancelled'
                        WHERE owner_id = :oid AND run_id = :rid AND decision = 'PENDING'"""),
                {"now": now, "oid": oid, "rid": rid},
            )
            conn.execute(
                text("""UPDATE agent_steps
                        SET status = 'CANCELLED', updated_at = :now
                        WHERE owner_id = :oid AND run_id = :rid AND status IN ('PLANNED', 'AWAITING_APPROVAL')"""),
                {"now": now, "oid": oid, "rid": rid},
            )
            conn.execute(
                text("""UPDATE agent_runs
                        SET cancel_requested = true, status = 'CANCELLED',
                            state_version = state_version + 1, transition_reason = 'owner_cancelled',
                            lease_owner = NULL, lease_token = NULL, lease_expires_at = NULL,
                            summary = 'Cancelled by owner.', updated_at = :now
                        WHERE id = :rid AND owner_id = :oid"""),
                {"now": now, "rid": rid, "oid": oid},
            )
            self._append_event(conn, rid, oid, "CANCELLED", {"requested_by": "owner"})
            self._record_audit(
                conn, owner_id=oid, run_id=rid, actor_type="owner", actor_id=oid,
                action="run_cancelled", from_state=run["status"], to_state="CANCELLED",
            )
