"""Durable Phase 4 persistence layer (local SQLite runtime + PostgreSQL schema parity).

Uses integer micro-USD (`1 USD = 1_000_000 micros`) internally so concurrent budget
reservations never drift due to floating-point rounding. Every read and write is
strictly owner-scoped.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import time
import uuid
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path
from typing import Any

MICROS = 1_000_000
DEFAULT_LEASE_SECONDS = 30
APPROVAL_TTL_SECONDS = 300


class AgentStoreError(Exception):
    def __init__(self, detail: str, status_code: int = 409):
        super().__init__(detail)
        self.detail = detail
        self.status_code = status_code


def usd_to_micros(value: Decimal | float | str) -> int:
    return int((Decimal(str(value)) * MICROS).to_integral_value())


def micros_to_usd(value: int) -> float:
    return round(value / MICROS, 6)


def hash_secret(raw: str, salt_hex: str | None = None) -> tuple[str, str]:
    salt = bytes.fromhex(salt_hex) if salt_hex else secrets.token_bytes(16)
    derived = hashlib.scrypt(raw.encode("utf-8"), salt=salt, n=2**14, r=8, p=1, dklen=32)
    return derived.hex(), salt.hex()


def verify_secret(raw: str, expected_hash: str, salt_hex: str) -> bool:
    computed, _ = hash_secret(raw, salt_hex)
    return hmac.compare_digest(computed, expected_hash)


def _json_dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


class AgentStore:
    """Owner-isolated durable store backed by SQLite (PostgreSQL parity with migration 0005)."""

    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.initialize()

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.db_path, timeout=10, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        try:
            yield db
        finally:
            db.close()

    @contextmanager
    def tx(self, immediate: bool = True):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE" if immediate else "BEGIN")
            try:
                yield db
                db.execute("COMMIT")
            except Exception:
                db.execute("ROLLBACK")
                raise

    def initialize(self) -> None:
        with self.connect() as db:
            db.execute("PRAGMA journal_mode = WAL")
            db.executescript("""
            CREATE TABLE IF NOT EXISTS owners (
                id TEXT PRIMARY KEY,
                username TEXT NOT NULL UNIQUE,
                token_hash TEXT NOT NULL,
                token_salt TEXT NOT NULL,
                created_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS owner_sessions (
                session_id TEXT PRIMARY KEY,
                owner_id TEXT NOT NULL REFERENCES owners(id) ON DELETE CASCADE,
                token_hash TEXT NOT NULL,
                token_salt TEXT NOT NULL,
                expires_at INTEGER NOT NULL,
                revoked INTEGER NOT NULL DEFAULT 0,
                created_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS agent_tasks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                owner_id TEXT NOT NULL REFERENCES owners(id) ON DELETE CASCADE,
                title TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'open' CHECK(status IN ('open','completed')),
                version INTEGER NOT NULL DEFAULT 1,
                created_at INTEGER NOT NULL
            );
            CREATE INDEX IF NOT EXISTS ix_agent_tasks_owner ON agent_tasks(owner_id, id);

            CREATE TABLE IF NOT EXISTS agent_runs (
                id TEXT PRIMARY KEY,
                owner_id TEXT NOT NULL REFERENCES owners(id) ON DELETE CASCADE,
                workflow_version TEXT NOT NULL DEFAULT 'agent-v1',
                idempotency_key TEXT,
                payload_hash TEXT NOT NULL,
                prompt TEXT NOT NULL,
                input_source TEXT NOT NULL CHECK(input_source IN ('text','voice')),
                speech_provenance TEXT NOT NULL DEFAULT 'text',
                router_mode TEXT NOT NULL CHECK(router_mode IN ('rules','claude')),
                status TEXT NOT NULL CHECK(status IN (
                    'QUEUED','PLANNING','RUNNING','PAUSED','AWAITING_APPROVAL',
                    'RECONCILING','VERIFIED','FAILED','CANCELLED','INTERRUPTED'
                )),
                budget_cap_micros INTEGER NOT NULL DEFAULT 0,
                reserved_micros INTEGER NOT NULL DEFAULT 0,
                settled_micros INTEGER NOT NULL DEFAULT 0,
                infra_cost_micros INTEGER NOT NULL DEFAULT 0,
                input_tokens INTEGER NOT NULL DEFAULT 0,
                output_tokens INTEGER NOT NULL DEFAULT 0,
                max_steps INTEGER NOT NULL DEFAULT 5,
                steps_completed INTEGER NOT NULL DEFAULT 0,
                pause_requested INTEGER NOT NULL DEFAULT 0,
                cancel_requested INTEGER NOT NULL DEFAULT 0,
                lease_owner TEXT,
                lease_expires_at INTEGER,
                summary TEXT NOT NULL DEFAULT '',
                error TEXT NOT NULL DEFAULT '',
                created_at INTEGER NOT NULL,
                updated_at INTEGER NOT NULL,
                UNIQUE(owner_id, idempotency_key)
            );
            CREATE INDEX IF NOT EXISTS ix_agent_runs_owner ON agent_runs(owner_id, created_at DESC);

            CREATE TABLE IF NOT EXISTS agent_steps (
                id TEXT PRIMARY KEY,
                run_id TEXT NOT NULL REFERENCES agent_runs(id) ON DELETE CASCADE,
                owner_id TEXT NOT NULL REFERENCES owners(id) ON DELETE CASCADE,
                step_index INTEGER NOT NULL,
                tool_name TEXT NOT NULL,
                args_json TEXT NOT NULL DEFAULT '{}',
                risk_level TEXT NOT NULL CHECK(risk_level IN ('READ','LOCAL_WRITE','EXTERNAL_WRITE','DESTRUCTIVE')),
                policy TEXT NOT NULL CHECK(policy IN ('ALLOW','ASK','DENY')),
                policy_reason TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL CHECK(status IN (
                    'PLANNED','RUNNING','AWAITING_APPROVAL','RECONCILING',
                    'VERIFIED','DENIED','FAILED','CANCELLED','SKIPPED'
                )),
                approval_binding TEXT,
                untrusted_source INTEGER NOT NULL DEFAULT 0,
                checkpoint_json TEXT NOT NULL DEFAULT '{}',
                evidence_json TEXT NOT NULL DEFAULT '[]',
                result_json TEXT,
                error TEXT NOT NULL DEFAULT '',
                attempt INTEGER NOT NULL DEFAULT 0,
                created_at INTEGER NOT NULL,
                updated_at INTEGER NOT NULL,
                UNIQUE(run_id, step_index)
            );
            CREATE TABLE IF NOT EXISTS agent_events (
                event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                run_id TEXT NOT NULL REFERENCES agent_runs(id) ON DELETE CASCADE,
                owner_id TEXT NOT NULL REFERENCES owners(id) ON DELETE CASCADE,
                event_type TEXT NOT NULL,
                payload_json TEXT NOT NULL DEFAULT '{}',
                created_at INTEGER NOT NULL
            );
            CREATE INDEX IF NOT EXISTS ix_agent_events_cursor ON agent_events(run_id, event_id);

            CREATE TABLE IF NOT EXISTS agent_outbox (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                run_id TEXT NOT NULL REFERENCES agent_runs(id) ON DELETE CASCADE,
                owner_id TEXT NOT NULL REFERENCES owners(id) ON DELETE CASCADE,
                topic TEXT NOT NULL,
                payload_json TEXT NOT NULL DEFAULT '{}',
                status TEXT NOT NULL DEFAULT 'PENDING' CHECK(status IN ('PENDING','CLAIMED','DELIVERED','FAILED')),
                worker_id TEXT,
                lease_expires_at INTEGER,
                attempts INTEGER NOT NULL DEFAULT 0,
                created_at INTEGER NOT NULL,
                updated_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS agent_approvals (
                token TEXT PRIMARY KEY,
                run_id TEXT NOT NULL REFERENCES agent_runs(id) ON DELETE CASCADE,
                step_id TEXT NOT NULL UNIQUE REFERENCES agent_steps(id) ON DELETE CASCADE,
                owner_id TEXT NOT NULL REFERENCES owners(id) ON DELETE CASCADE,
                tool_name TEXT NOT NULL,
                target_label TEXT NOT NULL,
                before_json TEXT NOT NULL DEFAULT '{}',
                after_json TEXT NOT NULL DEFAULT '{}',
                binding_hash TEXT NOT NULL,
                estimated_cost_micros INTEGER NOT NULL DEFAULT 0,
                target_task_id INTEGER,
                target_title TEXT,
                target_version INTEGER,
                expires_at INTEGER NOT NULL,
                decision TEXT NOT NULL DEFAULT 'PENDING' CHECK(decision IN ('PENDING','APPROVED','REJECTED','EXPIRED','STALE','RESTART')),
                decided_at INTEGER,
                created_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS agent_receipts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                run_id TEXT NOT NULL REFERENCES agent_runs(id) ON DELETE CASCADE,
                step_id TEXT NOT NULL UNIQUE REFERENCES agent_steps(id) ON DELETE CASCADE,
                owner_id TEXT NOT NULL REFERENCES owners(id) ON DELETE CASCADE,
                tool_name TEXT NOT NULL,
                source TEXT NOT NULL,
                verified_json TEXT NOT NULL,
                binding_hash TEXT,
                recorded_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS budget_ledger (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                run_id TEXT NOT NULL REFERENCES agent_runs(id) ON DELETE CASCADE,
                owner_id TEXT NOT NULL REFERENCES owners(id) ON DELETE CASCADE,
                entry_type TEXT NOT NULL CHECK(entry_type IN ('RESERVE','SETTLE','RELEASE')),
                model TEXT NOT NULL,
                amount_micros INTEGER NOT NULL,
                input_tokens INTEGER NOT NULL DEFAULT 0,
                output_tokens INTEGER NOT NULL DEFAULT 0,
                note TEXT NOT NULL DEFAULT '',
                created_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS provider_intents (
                id TEXT PRIMARY KEY,
                run_id TEXT NOT NULL REFERENCES agent_runs(id) ON DELETE CASCADE,
                step_id TEXT NOT NULL UNIQUE REFERENCES agent_steps(id) ON DELETE CASCADE,
                owner_id TEXT NOT NULL REFERENCES owners(id) ON DELETE CASCADE,
                provider_idempotency_key TEXT NOT NULL UNIQUE,
                destination TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                status TEXT NOT NULL CHECK(status IN ('PENDING','DISPATCHED','CONFIRMED','UNKNOWN_OUTCOME','FAILED')),
                provider_ref TEXT,
                detail TEXT NOT NULL DEFAULT '',
                created_at INTEGER NOT NULL,
                updated_at INTEGER NOT NULL
            );
            """)

    # ---------- Owner Auth & Session Isolation ----------
    def ensure_owner(self, username: str) -> tuple[str, str]:
        """Return (owner_id, fresh_session_token) creating owner if absent."""
        clean = username.strip()
        if not clean:
            raise AgentStoreError("Username is required.", 422)
        now = int(time.time())
        with self.tx() as db:
            row = db.execute("SELECT id FROM owners WHERE username=?", (clean,)).fetchone()
            if row is None:
                owner_id = str(uuid.uuid4())
                owner_secret = secrets.token_urlsafe(32)
                h, s = hash_secret(owner_secret)
                db.execute(
                    "INSERT INTO owners(id, username, token_hash, token_salt, created_at) VALUES(?,?,?,?,?)",
                    (owner_id, clean, h, s, now),
                )
            else:
                owner_id = row["id"]
            session_id = str(uuid.uuid4())
            raw_token = f"{session_id}.{secrets.token_urlsafe(32)}"
            sh, ss = hash_secret(raw_token)
            db.execute(
                """INSERT INTO owner_sessions(session_id, owner_id, token_hash, token_salt, expires_at, created_at)
                   VALUES(?,?,?,?,?,?)""",
                (session_id, owner_id, sh, ss, now + 86400 * 7, now),
            )
            return owner_id, raw_token

    def create_owner(self, username: str) -> dict[str, str]:
        clean = username.strip()
        if not clean or len(clean) > 64:
            raise AgentStoreError("Provide a username between 1 and 64 characters.", 422)
        now = int(time.time())
        with self.tx() as db:
            if db.execute("SELECT 1 FROM owners WHERE username=?", (clean,)).fetchone():
                raise AgentStoreError("Owner already exists.", 409)
            owner_id = str(uuid.uuid4())
            owner_secret = secrets.token_urlsafe(32)
            h, s = hash_secret(owner_secret)
            db.execute(
                "INSERT INTO owners(id, username, token_hash, token_salt, created_at) VALUES(?,?,?,?,?)",
                (owner_id, clean, h, s, now),
            )
            session_id = str(uuid.uuid4())
            raw_token = f"{session_id}.{secrets.token_urlsafe(32)}"
            sh, ss = hash_secret(raw_token)
            db.execute(
                """INSERT INTO owner_sessions(session_id, owner_id, token_hash, token_salt, expires_at, created_at)
                   VALUES(?,?,?,?,?,?)""",
                (session_id, owner_id, sh, ss, now + 86400 * 7, now),
            )
            return {"owner_id": owner_id, "username": clean, "session_token": raw_token}

    def authenticate_session(self, raw_token: str | None) -> dict[str, str] | None:
        if not raw_token or "." not in raw_token:
            return None
        session_id = raw_token.split(".", 1)[0]
        now = int(time.time())
        with self.connect() as db:
            row = db.execute(
                """SELECT s.owner_id, s.token_hash, s.token_salt, s.expires_at, s.revoked, o.username
                   FROM owner_sessions s JOIN owners o ON o.id = s.owner_id
                   WHERE s.session_id=?""",
                (session_id,),
            ).fetchone()
        if not row or row["revoked"] or row["expires_at"] <= now:
            return None
        if not verify_secret(raw_token, row["token_hash"], row["token_salt"]):
            return None
        return {"owner_id": row["owner_id"], "username": row["username"], "session_id": session_id}

    def revoke_session(self, raw_token: str | None) -> None:
        if not raw_token or "." not in raw_token:
            return
        session_id = raw_token.split(".", 1)[0]
        with self.tx() as db:
            db.execute("UPDATE owner_sessions SET revoked=1 WHERE session_id=?", (session_id,))

    # ---------- Restart / Crash Recovery ----------
    def mark_restarted(self) -> dict[str, int]:
        """Revoke undecided approvals after restart and transition affected runs explicitly."""
        now = int(time.time())
        with self.tx() as db:
            pending_rows = db.execute(
                "SELECT token, run_id, step_id, owner_id FROM agent_approvals WHERE decision='PENDING'"
            ).fetchall()
            for row in pending_rows:
                db.execute("UPDATE agent_approvals SET decision='RESTART', decided_at=? WHERE token=?", (now, row["token"]))
                db.execute(
                    "UPDATE agent_steps SET status='FAILED', error='Approval revoked on server restart.', updated_at=? WHERE id=?",
                    (now, row["step_id"]),
                )
                db.execute(
                    """UPDATE agent_runs
                       SET status='FAILED', pause_requested=0, lease_owner=NULL, lease_expires_at=NULL,
                           error='Pending approval was revoked on server restart. Start a new run to approve again.',
                           updated_at=?
                       WHERE id=? AND status IN ('AWAITING_APPROVAL','PAUSED')""",
                    (now, row["run_id"]),
                )
                self._append_event(db, row["run_id"], row["owner_id"], "FAILED", {"reason": "approval_revoked_on_restart"})

            # Any external intent left DISPATCHED across a restart has an uncertain outcome.
            uncertain = db.execute(
                "SELECT id, run_id, step_id, owner_id, provider_idempotency_key FROM provider_intents WHERE status='DISPATCHED'"
            ).fetchall()
            for intent in uncertain:
                db.execute(
                    "UPDATE provider_intents SET status='UNKNOWN_OUTCOME', detail='Process restarted after dispatch; reconcile before retry.', updated_at=? WHERE id=?",
                    (now, intent["id"]),
                )
                db.execute(
                    "UPDATE agent_steps SET status='RECONCILING', error='Restarted after external dispatch; outcome unknown.', updated_at=? WHERE id=?",
                    (now, intent["step_id"]),
                )
                db.execute(
                    "UPDATE agent_runs SET status='RECONCILING', lease_owner=NULL, lease_expires_at=NULL, error='External write outcome unknown after restart. Reconcile before retrying.', updated_at=? WHERE id=?",
                    (now, intent["run_id"]),
                )
                self._append_event(db, intent["run_id"], intent["owner_id"], "RECONCILING", {
                    "intent_id": intent["id"],
                    "idempotency_key": intent["provider_idempotency_key"],
                    "reason": "restart_after_dispatch",
                })

            runs = db.execute(
                """UPDATE agent_runs
                   SET status='INTERRUPTED', lease_owner=NULL, lease_expires_at=NULL,
                       error='Process restarted before execution finished. Review and recover safely.',
                       updated_at=?
                   WHERE status IN ('RUNNING','PLANNING')""",
                (now,),
            ).rowcount
            outbox = db.execute(
                "UPDATE agent_outbox SET status='PENDING', worker_id=NULL, lease_expires_at=NULL, updated_at=? WHERE status='CLAIMED'",
                (now,),
            ).rowcount
            return {"revoked_approvals": len(pending_rows), "interrupted_runs": runs, "requeued_outbox": outbox}

    def reclaim_expired_leases(self, now: int | None = None) -> list[str]:
        cutoff = int(time.time()) if now is None else now
        with self.tx() as db:
            stale = db.execute(
                """SELECT id, owner_id FROM agent_runs
                   WHERE status IN ('RUNNING','PLANNING') AND lease_expires_at IS NOT NULL AND lease_expires_at <= ?""",
                (cutoff,),
            ).fetchall()
            reclaimed: list[str] = []
            for row in stale:
                db.execute(
                    """UPDATE agent_runs SET status='INTERRUPTED', lease_owner=NULL, lease_expires_at=NULL,
                       error='Worker lease expired. Use Recover to resume from last checkpoint.', updated_at=?
                       WHERE id=?""",
                    (cutoff, row["id"]),
                )
                self._append_event(db, row["id"], row["owner_id"], "INTERRUPTED", {"reason": "worker_lease_expired"})
                reclaimed.append(row["id"])
            db.execute(
                """UPDATE agent_outbox SET status='PENDING', worker_id=NULL, lease_expires_at=NULL, updated_at=?
                   WHERE status='CLAIMED' AND lease_expires_at IS NOT NULL AND lease_expires_at <= ?""",
                (cutoff, cutoff),
            )
            return reclaimed

    # ---------- Events & Outbox ----------
    def _append_event(self, db: sqlite3.Connection, run_id: str, owner_id: str, event_type: str, payload: dict[str, Any]) -> int:
        return int(db.execute(
            """INSERT INTO agent_events(run_id, owner_id, event_type, payload_json, created_at)
               VALUES(?,?,?,?,?)""",
            (run_id, owner_id, event_type, _json_dumps(payload), int(time.time())),
        ).lastrowid)

    def events_after(self, owner_id: str, run_id: str, cursor: int = 0) -> list[dict[str, Any]]:
        with self.connect() as db:
            rows = db.execute(
                """SELECT event_id, run_id, event_type, payload_json, created_at
                   FROM agent_events
                   WHERE owner_id=? AND run_id=? AND event_id > ?
                   ORDER BY event_id ASC LIMIT 256""",
                (owner_id, run_id, cursor),
            ).fetchall()
        return [
            {
                "event_id": r["event_id"],
                "run_id": r["run_id"],
                "event_type": r["event_type"],
                "payload": json.loads(r["payload_json"]),
                "created_at": r["created_at"],
            }
            for r in rows
        ]

    def claim_next_outbox(self, worker_id: str, lease_seconds: int = DEFAULT_LEASE_SECONDS) -> dict[str, Any] | None:
        now = int(time.time())
        with self.tx() as db:
            row = db.execute(
                """SELECT * FROM agent_outbox
                   WHERE status='PENDING'
                      OR (status='CLAIMED' AND lease_expires_at IS NOT NULL AND lease_expires_at <= ?)
                   ORDER BY id ASC LIMIT 1""",
                (now,),
            ).fetchone()
            if not row:
                return None
            db.execute(
                """UPDATE agent_outbox
                   SET status='CLAIMED', worker_id=?, lease_expires_at=?, attempts=attempts+1, updated_at=?
                   WHERE id=?""",
                (worker_id, now + lease_seconds, now, row["id"]),
            )
            return dict(row)

    def complete_outbox(self, outbox_id: int, status: str = "DELIVERED") -> None:
        with self.tx() as db:
            db.execute(
                "UPDATE agent_outbox SET status=?, lease_expires_at=NULL, updated_at=? WHERE id=?",
                (status, int(time.time()), outbox_id),
            )

    # ---------- Owner-Scoped Tasks ----------
    def list_tasks(self, owner_id: str, status: str = "all") -> list[dict[str, Any]]:
        with self.connect() as db:
            rows = db.execute(
                "SELECT id, title, status, version, created_at FROM agent_tasks WHERE owner_id=? AND (?='all' OR status=?) ORDER BY id",
                (owner_id, status, status),
            ).fetchall()
        return [dict(r) for r in rows]

    def create_task(self, owner_id: str, title: str) -> dict[str, Any]:
        with self.tx() as db:
            key = db.execute(
                "INSERT INTO agent_tasks(owner_id, title, created_at) VALUES(?,?,?)",
                (owner_id, title, int(time.time())),
            ).lastrowid
            row = db.execute(
                "SELECT id, title, status, version, created_at FROM agent_tasks WHERE owner_id=? AND id=?",
                (owner_id, key),
            ).fetchone()
            return dict(row)

    # ---------- Budget Ledger (Atomic, Fail-Closed) ----------
    def reserve_budget(self, owner_id: str, run_id: str, model: str, amount_usd: Decimal, note: str = "") -> int:
        micros = usd_to_micros(amount_usd)
        if micros < 0:
            raise AgentStoreError("Budget reservation must be non-negative.", 422)
        with self.tx() as db:
            run = db.execute(
                "SELECT budget_cap_micros, reserved_micros, settled_micros FROM agent_runs WHERE owner_id=? AND id=?",
                (owner_id, run_id),
            ).fetchone()
            if not run:
                raise AgentStoreError("Unknown run.", 404)
            projected = run["reserved_micros"] + run["settled_micros"] + micros
            if projected > run["budget_cap_micros"]:
                raise AgentStoreError(
                    f"Budget cap exceeded: need ${micros_to_usd(projected):.6f}, cap is ${micros_to_usd(run['budget_cap_micros']):.6f}.",
                    402,
                )
            now = int(time.time())
            db.execute(
                "UPDATE agent_runs SET reserved_micros=reserved_micros+?, updated_at=? WHERE owner_id=? AND id=?",
                (micros, now, owner_id, run_id),
            )
            db.execute(
                """INSERT INTO budget_ledger(run_id, owner_id, entry_type, model, amount_micros, note, created_at)
                   VALUES(?,?,?,?,?,?,?)""",
                (run_id, owner_id, "RESERVE", model, micros, note, now),
            )
            self._append_event(db, run_id, owner_id, "BUDGET_RESERVED", {"model": model, "amount_usd": micros_to_usd(micros)})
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
        now = int(time.time())
        with self.tx() as db:
            run = db.execute(
                "SELECT reserved_micros FROM agent_runs WHERE owner_id=? AND id=?",
                (owner_id, run_id),
            ).fetchone()
            if not run:
                raise AgentStoreError("Unknown run.", 404)
            release = min(reserved_micros, run["reserved_micros"])
            db.execute(
                """UPDATE agent_runs
                   SET reserved_micros=reserved_micros-?,
                       settled_micros=settled_micros+?,
                       input_tokens=input_tokens+?,
                       output_tokens=output_tokens+?,
                       updated_at=?
                   WHERE owner_id=? AND id=?""",
                (release, actual_micros, input_tokens, output_tokens, now, owner_id, run_id),
            )
            db.execute(
                """INSERT INTO budget_ledger(run_id, owner_id, entry_type, model, amount_micros, input_tokens, output_tokens, note, created_at)
                   VALUES(?,?,?,?,?,?,?,?,?)""",
                (run_id, owner_id, "SETTLE", model, actual_micros, input_tokens, output_tokens, note, now),
            )
            if release > actual_micros:
                db.execute(
                    """INSERT INTO budget_ledger(run_id, owner_id, entry_type, model, amount_micros, note, created_at)
                       VALUES(?,?,?,?,?,?,?)""",
                    (run_id, owner_id, "RELEASE", model, release - actual_micros, "Unused reservation released", now),
                )

    def release_budget(self, owner_id: str, run_id: str, model: str, reserved_micros: int, note: str = "") -> None:
        if reserved_micros <= 0:
            return
        now = int(time.time())
        with self.tx() as db:
            run = db.execute(
                "SELECT reserved_micros FROM agent_runs WHERE owner_id=? AND id=?",
                (owner_id, run_id),
            ).fetchone()
            if not run:
                return
            release = min(reserved_micros, run["reserved_micros"])
            db.execute(
                "UPDATE agent_runs SET reserved_micros=reserved_micros-?, updated_at=? WHERE owner_id=? AND id=?",
                (release, now, owner_id, run_id),
            )
            db.execute(
                """INSERT INTO budget_ledger(run_id, owner_id, entry_type, model, amount_micros, note, created_at)
                   VALUES(?,?,?,?,?,?,?)""",
                (run_id, owner_id, "RELEASE", model, release, note, now),
            )

    # ---------- Run Creation & Serialization ----------
    def _format_run(self, row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "owner_id": row["owner_id"],
            "workflow_version": row["workflow_version"],
            "idempotency_key": row["idempotency_key"],
            "prompt": row["prompt"],
            "input_source": row["input_source"],
            "speech_provenance": row["speech_provenance"],
            "router_mode": row["router_mode"],
            "status": row["status"],
            "budget_cap_usd": micros_to_usd(row["budget_cap_micros"]),
            "reserved_usd": micros_to_usd(row["reserved_micros"]),
            "settled_usd": micros_to_usd(row["settled_micros"]),
            "infra_cost_usd": micros_to_usd(row["infra_cost_micros"]),
            "input_tokens": row["input_tokens"],
            "output_tokens": row["output_tokens"],
            "max_steps": row["max_steps"],
            "steps_completed": row["steps_completed"],
            "pause_requested": bool(row["pause_requested"]),
            "cancel_requested": bool(row["cancel_requested"]),
            "lease_owner": row["lease_owner"],
            "summary": row["summary"],
            "error": row["error"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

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
    ) -> tuple[dict[str, Any], bool]:
        """Create a run + initial outbox row atomically. Returns (run, replayed)."""
        payload_hash = hashlib.sha256(
            _json_dumps({
                "prompt": prompt,
                "input_source": input_source,
                "router_mode": router_mode,
                "budget_cap_usd": round(budget_cap_usd, 6),
                "max_steps": max_steps,
            }).encode("utf-8")
        ).hexdigest()
        now = int(time.time())
        cap_micros = usd_to_micros(max(0.0, budget_cap_usd))
        with self.tx() as db:
            if idempotency_key:
                existing = db.execute(
                    "SELECT * FROM agent_runs WHERE owner_id=? AND idempotency_key=?",
                    (owner_id, idempotency_key),
                ).fetchone()
                if existing:
                    if existing["payload_hash"] != payload_hash:
                        raise AgentStoreError("Idempotency key was already used with a different command.", 409)
                    return self._format_run(existing), True

            run_id = str(uuid.uuid4())
            db.execute(
                """INSERT INTO agent_runs(
                    id, owner_id, workflow_version, idempotency_key, payload_hash, prompt,
                    input_source, speech_provenance, router_mode, status, budget_cap_micros,
                    max_steps, created_at, updated_at
                ) VALUES(?,?,?,?,?,?,?,?,?,'QUEUED',?,?,?,?)""",
                (
                    run_id, owner_id, "agent-v1", idempotency_key, payload_hash, prompt,
                    input_source, speech_provenance, router_mode, cap_micros, max_steps, now, now,
                ),
            )
            self._append_event(db, run_id, owner_id, "QUEUED", {
                "prompt": prompt,
                "router_mode": router_mode,
                "input_source": input_source,
                "speech_provenance": speech_provenance,
            })
            db.execute(
                """INSERT INTO agent_outbox(run_id, owner_id, topic, payload_json, status, created_at, updated_at)
                   VALUES(?,?, 'agent.plan_and_run', '{}', 'PENDING', ?, ?)""",
                (run_id, owner_id, now, now),
            )
            row = db.execute("SELECT * FROM agent_runs WHERE owner_id=? AND id=?", (owner_id, run_id)).fetchone()
            return self._format_run(row), False

    def list_runs(self, owner_id: str, limit: int = 30) -> list[dict[str, Any]]:
        with self.connect() as db:
            rows = db.execute(
                "SELECT * FROM agent_runs WHERE owner_id=? ORDER BY created_at DESC, rowid DESC LIMIT ?",
                (owner_id, limit),
            ).fetchall()
        return [self._format_run(r) for r in rows]

    def get_run_bundle(self, owner_id: str, run_id: str) -> dict[str, Any]:
        with self.connect() as db:
            run = db.execute("SELECT * FROM agent_runs WHERE owner_id=? AND id=?", (owner_id, run_id)).fetchone()
            if not run:
                raise AgentStoreError("Run not found.", 404)
            steps = db.execute(
                "SELECT * FROM agent_steps WHERE owner_id=? AND run_id=? ORDER BY step_index ASC",
                (owner_id, run_id),
            ).fetchall()
            events = db.execute(
                "SELECT * FROM agent_events WHERE owner_id=? AND run_id=? ORDER BY event_id ASC",
                (owner_id, run_id),
            ).fetchall()
            approvals = db.execute(
                "SELECT * FROM agent_approvals WHERE owner_id=? AND run_id=? ORDER BY created_at ASC",
                (owner_id, run_id),
            ).fetchall()
            receipts = db.execute(
                "SELECT * FROM agent_receipts WHERE owner_id=? AND run_id=? ORDER BY id ASC",
                (owner_id, run_id),
            ).fetchall()
            intents = db.execute(
                "SELECT * FROM provider_intents WHERE owner_id=? AND run_id=? ORDER BY created_at ASC",
                (owner_id, run_id),
            ).fetchall()
            ledger = db.execute(
                "SELECT * FROM budget_ledger WHERE owner_id=? AND run_id=? ORDER BY id ASC",
                (owner_id, run_id),
            ).fetchall()

        return {
            "run": self._format_run(run),
            "steps": [
                {
                    "id": s["id"],
                    "step_index": s["step_index"],
                    "tool_name": s["tool_name"],
                    "args": json.loads(s["args_json"]),
                    "risk_level": s["risk_level"],
                    "policy": s["policy"],
                    "policy_reason": s["policy_reason"],
                    "status": s["status"],
                    "approval_binding": s["approval_binding"],
                    "untrusted_source": bool(s["untrusted_source"]),
                    "checkpoint": json.loads(s["checkpoint_json"]),
                    "evidence": json.loads(s["evidence_json"]),
                    "result": json.loads(s["result_json"]) if s["result_json"] else None,
                    "error": s["error"],
                    "attempt": s["attempt"],
                }
                for s in steps
            ],
            "events": [
                {
                    "event_id": e["event_id"],
                    "event_type": e["event_type"],
                    "payload": json.loads(e["payload_json"]),
                    "created_at": e["created_at"],
                }
                for e in events
            ],
            "approvals": [
                {
                    "token": a["token"],
                    "step_id": a["step_id"],
                    "tool_name": a["tool_name"],
                    "target_label": a["target_label"],
                    "before": json.loads(a["before_json"]),
                    "after": json.loads(a["after_json"]),
                    "binding_hash": a["binding_hash"],
                    "estimated_cost_usd": micros_to_usd(a["estimated_cost_micros"]),
                    "target_task_id": a["target_task_id"],
                    "target_version": a["target_version"],
                    "expires_at": a["expires_at"],
                    "decision": a["decision"],
                    "decided_at": a["decided_at"],
                }
                for a in approvals
            ],
            "receipts": [
                {
                    "id": r["id"],
                    "step_id": r["step_id"],
                    "tool_name": r["tool_name"],
                    "source": r["source"],
                    "verified": json.loads(r["verified_json"]),
                    "binding_hash": r["binding_hash"],
                    "recorded_at": r["recorded_at"],
                }
                for r in receipts
            ],
            "provider_intents": [
                {
                    "id": p["id"],
                    "step_id": p["step_id"],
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
                    "id": b["id"],
                    "entry_type": b["entry_type"],
                    "model": b["model"],
                    "amount_usd": micros_to_usd(b["amount_micros"]),
                    "input_tokens": b["input_tokens"],
                    "output_tokens": b["output_tokens"],
                    "note": b["note"],
                    "created_at": b["created_at"],
                }
                for b in ledger
            ],
        }
