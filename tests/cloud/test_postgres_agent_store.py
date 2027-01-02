"""Real PostgreSQL 16 integration tests for Phase 4.2 Milestone A (PostgresAgentStore + migration 0006).

Requires DATABASE_URL pointing at a disposable PostgreSQL instance. Skips cleanly
when DATABASE_URL is absent so offline SQLite suites do not falsely claim Postgres passed.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit, urlunsplit
import uuid

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.ci_safety import assert_safe_destructive_cloud_env  # noqa: E402

RAW_DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
IS_POSTGRES = RAW_DATABASE_URL.casefold().startswith(("postgresql://", "postgresql+psycopg://"))
DATABASE_URL = (
    "postgresql+psycopg://" + RAW_DATABASE_URL[len("postgresql://"):]
    if RAW_DATABASE_URL.casefold().startswith("postgresql://")
    else RAW_DATABASE_URL
)

if IS_POSTGRES:
    from fastapi.testclient import TestClient
    from sqlalchemy import create_engine, text
    from sqlalchemy.exc import IntegrityError, DBAPIError

    from backend import agent_api, storage
    from backend.cloud.agent_engine import AgentEngine
    from backend.cloud.agent_states import can_transition_run
    from backend.cloud.agent_store import AgentStore, AgentStoreError
    from backend.cloud.postgres_agent_store import PostgresAgentStore, normalize_postgres_url
    from backend.cloud.pricing import compute_actual_cost_usd
    from backend.main import app


def _guard_postgres_target() -> None:
    assert_safe_destructive_cloud_env(
        require_redis=False,
        extra_postgres_urls=(("DATABASE_URL(imported)", DATABASE_URL),),
    )


def _reset_tables(store: PostgresAgentStore) -> None:
    _guard_postgres_target()
    with store.engine.begin() as conn:
        conn.execute(text("DROP TRIGGER IF EXISTS trg_pg_corrupt_task ON agent_tasks"))
        conn.execute(text("DROP FUNCTION IF EXISTS pg_corrupt_task()"))
        conn.execute(text("""
            TRUNCATE TABLE
                worker_heartbeats,
                agent_audit_events,
                agent_error_records,
                agent_checkpoints,
                agent_tool_invocations,
                agent_conversation_messages,
                provider_intents,
                budget_ledger,
                agent_receipts,
                agent_approvals,
                agent_outbox,
                agent_events,
                agent_steps,
                agent_runs,
                agent_conversations,
                agent_tasks,
                owner_sessions,
                owners
            RESTART IDENTITY CASCADE
        """))


def _run_alembic(db_url: str, *args: str) -> None:
    env = {**os.environ, "DATABASE_URL": db_url}
    res = subprocess.run(
        [sys.executable, "-m", "alembic", *args],
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
    )
    if res.returncode != 0:
        raise AssertionError(f"alembic {' '.join(args)} failed:\n{res.stdout}\n{res.stderr}")


def _swap_dbname(db_url: str, dbname: str) -> str:
    parsed = urlsplit(db_url)
    return urlunsplit((parsed.scheme, parsed.netloc, f"/{dbname}", parsed.query, parsed.fragment))


@unittest.skipUnless(IS_POSTGRES, "DATABASE_URL not set to PostgreSQL; real Postgres tests skipped")
class PostgresAgentStoreIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _guard_postgres_target()
        _run_alembic(DATABASE_URL, "upgrade", "head")
        cls.store = PostgresAgentStore(DATABASE_URL)

    @classmethod
    def tearDownClass(cls):
        cls.store.dispose()

    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(storage.use_data(Path(tmp)))
        _reset_tables(self.store)
        self.engine = AgentEngine(self.store)
        self.alice = self.store.create_owner("alice")
        self.bob = self.store.create_owner("bob")

    def test_01_fresh_install_upgrade_from_0005_and_rollback(self):
        temp_db = f"bv_mig_{uuid.uuid4().hex[:8]}"
        admin_url = _swap_dbname(DATABASE_URL, "postgres")
        temp_url = _swap_dbname(DATABASE_URL, temp_db)
        admin_engine = create_engine(admin_url, isolation_level="AUTOCOMMIT")
        try:
            with admin_engine.connect() as conn:
                conn.execute(text(f'CREATE DATABASE "{temp_db}"'))
            # Upgrade to 0005, seed rows, then upgrade to 0006 and verify data survives.
            _run_alembic(temp_url, "upgrade", "0005")
            tmp_engine = create_engine(temp_url)
            oid = str(uuid.uuid4())
            rid = str(uuid.uuid4())
            with tmp_engine.begin() as conn:
                conn.execute(
                    text("INSERT INTO owners(id, username, token_hash, token_salt) VALUES (:id, 'legacy', 'h', 's')"),
                    {"id": oid},
                )
                conn.execute(
                    text("""INSERT INTO agent_runs(
                                id, owner_id, payload_hash, prompt, input_source, router_mode,
                                status, created_at, updated_at
                            ) VALUES (
                                :rid, :oid, 'ph', 'legacy run', 'text', 'rules', 'VERIFIED', 1, 1
                            )"""),
                    {"rid": rid, "oid": oid},
                )
            _run_alembic(temp_url, "upgrade", "0006")
            with tmp_engine.connect() as conn:
                row = conn.execute(
                    text("SELECT status, state_version FROM agent_runs WHERE id = :rid"),
                    {"rid": rid},
                ).mappings().one()
                self.assertEqual(row["status"], "VERIFIED")
                self.assertEqual(int(row["state_version"]), 1)
            # Rollback to 0005 and re-upgrade to 0006 cleanly.
            _run_alembic(temp_url, "downgrade", "0005")
            _run_alembic(temp_url, "upgrade", "0006")
            tmp_engine.dispose()
        finally:
            with admin_engine.connect() as conn:
                conn.execute(text(f"""
                    SELECT pg_terminate_backend(pid) FROM pg_stat_activity
                    WHERE datname = '{temp_db}' AND pid <> pg_backend_pid()
                """))
                conn.execute(text(f'DROP DATABASE IF EXISTS "{temp_db}"'))
            admin_engine.dispose()

    def test_02_session_persistence_and_revocation_across_restart(self):
        fresh = PostgresAgentStore(DATABASE_URL)
        try:
            auth = fresh.authenticate_session(self.alice["session_token"])
            self.assertIsNotNone(auth)
            self.assertEqual(auth["owner_id"], self.alice["owner_id"])
            fresh.revoke_session(self.alice["session_token"])
            self.assertIsNone(self.store.authenticate_session(self.alice["session_token"]))
        finally:
            fresh.dispose()

    def test_03_conversation_persistence_isolation_and_delete_set_null(self):
        conv = self.store.create_conversation(self.alice["owner_id"], "Morning planning")
        run_bundle = self.engine.submit_and_run(
            owner_id=self.alice["owner_id"],
            prompt="Add task Draft roadmap",
            conversation_id=conv["id"],
        )
        msg = self.store.append_message(
            self.alice["owner_id"],
            conv["id"],
            "user",
            "Draft roadmap",
            run_id=run_bundle["run"]["id"],
        )
        self.assertEqual(msg["conversation_id"], conv["id"])
        self.assertEqual(len(self.store.list_messages(self.alice["owner_id"], conv["id"])), 1)

        # Bob cannot access or write into Alice's conversation.
        with self.assertRaises(AgentStoreError) as ctx:
            self.store.list_messages(self.bob["owner_id"], conv["id"])
        self.assertEqual(ctx.exception.status_code, 404)
        with self.assertRaises(AgentStoreError) as ctx2:
            self.store.append_message(self.bob["owner_id"], conv["id"], "user", "spoof")
        self.assertEqual(ctx2.exception.status_code, 404)

        # Composite DB foreign key blocks cross-owner message insert even directly in SQL.
        with self.assertRaises(IntegrityError):
            with self.store.engine.begin() as conn:
                conn.execute(
                    text("""INSERT INTO agent_conversation_messages(conversation_id, owner_id, role, content)
                            VALUES (:cid, :oid, 'user', 'cross-tenant sql')"""),
                    {"cid": conv["id"], "oid": self.bob["owner_id"]},
                )

        # Deleting conversation nulls ONLY conversation_id while keeping owner_id intact.
        with self.store.engine.begin() as conn:
            conn.execute(text("DELETE FROM agent_conversations WHERE id = :cid"), {"cid": conv["id"]})
        after_run = self.store.get_run_bundle(self.alice["owner_id"], run_bundle["run"]["id"])["run"]
        self.assertIsNone(after_run["conversation_id"])
        self.assertEqual(after_run["owner_id"], self.alice["owner_id"])

    def test_04_execution_checkpoints_invocations_receipts_and_audit(self):
        bundle = self.engine.submit_and_run(
            owner_id=self.alice["owner_id"],
            prompt="Add task Write spec and list tasks",
        )
        self.assertEqual(bundle["run"]["status"], "VERIFIED")
        self.assertEqual(len(bundle["steps"]), 2)
        self.assertEqual(len(bundle["receipts"]), 2)
        self.assertEqual(len(bundle["checkpoints"]), 2)
        self.assertEqual(len(bundle["tool_invocations"]), 2)
        self.assertGreaterEqual(len(bundle["audit_events"]), 4)
        self.assertTrue(all(inv["status"] == "SUCCEEDED" for inv in bundle["tool_invocations"]))
        self.assertGreater(bundle["run"]["state_version"], 1)

    def test_05_approval_persistence_immutability_trigger_and_tamper_detection(self):
        task = self.store.create_task(self.alice["owner_id"], "Submit deck")
        # Test title-based complete_task binding resolution too!
        bundle = self.engine.submit_and_run(
            owner_id=self.alice["owner_id"],
            prompt="Complete Submit deck",
        )
        self.assertEqual(bundle["run"]["status"], "AWAITING_APPROVAL")
        token = bundle["approvals"][0]["token"]
        run_id = bundle["run"]["id"]

        # DB trigger blocks altering snapshot fields even while PENDING!
        for col, val in (
            ("tool_name", "'delete_all'"),
            ("target_title", "'Hacked title'"),
            ("expires_at", "9999999999"),
            ("binding_hash", "'deadbeef'"),
            ("policy_version", "'policy-evil'"),
        ):
            with self.subTest(col=col):
                with self.assertRaises(DBAPIError):
                    with self.store.engine.begin() as conn:
                        conn.execute(
                            text(f"UPDATE agent_approvals SET {col} = {val} WHERE token = :tok"),
                            {"tok": token},
                        )

        # Simulated restart: fresh PostgresAgentStore still reads pending approval.
        restarted_store = PostgresAgentStore(DATABASE_URL)
        try:
            reloaded = restarted_store.get_run_bundle(self.alice["owner_id"], run_id)
            self.assertEqual(reloaded["approvals"][0]["token"], token)
            self.assertEqual(reloaded["approvals"][0]["target_task_id"], task["id"])
        finally:
            restarted_store.dispose()

        # Idempotent approval decision returns consistent replay; conflicting decision returns 409.
        approved = self.engine.decide_approval(
            self.alice["owner_id"], run_id, token, "APPROVED", idempotency_key="appr-idem-001"
        )
        self.assertEqual(approved["run"]["status"], "VERIFIED")
        replayed = self.engine.decide_approval(
            self.alice["owner_id"], run_id, token, "APPROVED", idempotency_key="appr-idem-001"
        )
        self.assertTrue(replayed["idempotent_replay"])
        self.assertEqual(replayed["run"]["status"], "VERIFIED")
        with self.assertRaises(AgentStoreError) as conflict_ctx:
            self.engine.decide_approval(
                self.alice["owner_id"], run_id, token, "REJECTED", idempotency_key="appr-idem-001"
            )
        self.assertEqual(conflict_ctx.exception.status_code, 409)

        # Trigger blocks any update once decided.
        with self.assertRaises(DBAPIError):
            with self.store.engine.begin() as conn:
                conn.execute(
                    text("UPDATE agent_approvals SET decision = 'REJECTED' WHERE token = :tok"),
                    {"tok": token},
                )

        # Altering step args while approval is PENDING triggers binding mismatch and blocks execution!
        t2 = self.store.create_task(self.alice["owner_id"], "Second task")
        b2 = self.engine.submit_and_run(owner_id=self.alice["owner_id"], prompt=f"Complete task {t2['id']}")
        with self.store.engine.begin() as conn:
            conn.execute(
                text("""UPDATE agent_steps SET args_json = CAST(:args AS jsonb) WHERE id = :sid"""),
                {"args": f'{{"task_id": {t2["id"] + 999}}}', "sid": b2["steps"][0]["id"]},
            )
        with self.assertRaises(AgentStoreError) as tamper_ctx:
            self.engine.decide_approval(
                self.alice["owner_id"], b2["run"]["id"], b2["approvals"][0]["token"], "APPROVED"
            )
        self.assertEqual(tamper_ctx.exception.status_code, 409)
        tasks_after = {t["id"]: t for t in self.store.list_tasks(self.alice["owner_id"])}
        self.assertEqual(tasks_after[t2["id"]]["status"], "open")

    def test_06_concurrent_approvals_only_one_wins(self):
        self.store.create_task(self.alice["owner_id"], "Race task")
        bundle = self.engine.submit_and_run(owner_id=self.alice["owner_id"], prompt="Complete task 1")
        token = bundle["approvals"][0]["token"]
        run_id = bundle["run"]["id"]

        def attempt(_idx):
            try:
                self.engine.decide_approval(self.alice["owner_id"], run_id, token, "APPROVED")
                return 200
            except AgentStoreError as exc:
                return exc.status_code

        with ThreadPoolExecutor(max_workers=3) as pool:
            codes = sorted(pool.map(attempt, range(3)))
        self.assertEqual(codes, [200, 409, 409])
        after = self.store.get_run_bundle(self.alice["owner_id"], run_id)
        self.assertEqual(len(after["receipts"]), 1)

    def test_07_transaction_rollback_on_verification_mismatch(self):
        self.store.create_task(self.alice["owner_id"], "Integrity PG")
        bundle = self.engine.submit_and_run(owner_id=self.alice["owner_id"], prompt="Complete task 1")
        token = bundle["approvals"][0]["token"]
        with self.store.engine.begin() as conn:
            conn.execute(text("""
                CREATE FUNCTION pg_corrupt_task() RETURNS trigger AS $$
                BEGIN
                    NEW.title := 'TAMPERED';
                    RETURN NEW;
                END;
                $$ LANGUAGE plpgsql
            """))
            conn.execute(text("""
                CREATE TRIGGER trg_pg_corrupt_task
                BEFORE UPDATE OF status ON agent_tasks
                FOR EACH ROW EXECUTE FUNCTION pg_corrupt_task()
            """))
        with self.assertRaises(AgentStoreError) as ctx:
            self.engine.decide_approval(self.alice["owner_id"], bundle["run"]["id"], token, "APPROVED")
        self.assertEqual(ctx.exception.status_code, 409)
        t = self.store.list_tasks(self.alice["owner_id"])[0]
        self.assertEqual(t["status"], "open")
        self.assertEqual(t["title"], "Integrity PG")
        b_after = self.store.get_run_bundle(self.alice["owner_id"], bundle["run"]["id"])
        self.assertEqual(b_after["receipts"], [])
        self.assertEqual(b_after["approvals"][0]["decision"], "PENDING")

    def test_08_concurrent_leases_stale_worker_fencing_and_optimistic_lock(self):
        run, _ = self.store.create_run(owner_id=self.alice["owner_id"], prompt="Add task Fenced")

        def claim(worker):
            try:
                res = self.store.claim_run_lease(self.alice["owner_id"], run["id"], worker)
                return ("ok", res["lease_token"])
            except AgentStoreError as exc:
                return (str(exc.status_code), None)

        with ThreadPoolExecutor(max_workers=3) as pool:
            outcomes = list(pool.map(claim, ["w1", "w2", "w3"]))
        winners = [o for o in outcomes if o[0] == "ok"]
        conflicts = [o for o in outcomes if o[0] == "409"]
        self.assertEqual(len(winners), 1)
        self.assertEqual(len(conflicts), 2)
        live_token = winners[0][1]

        # Stale worker with wrong lease_token cannot transition state!
        with self.assertRaises(AgentStoreError) as stale_ctx:
            self.store.transition_run_state(
                self.alice["owner_id"], run["id"], "RUNNING", lease_token="stale-token"
            )
        self.assertEqual(stale_ctx.exception.status_code, 409)

        # Wrong optimistic state_version is rejected!
        with self.assertRaises(AgentStoreError) as ver_ctx:
            self.store.transition_run_state(
                self.alice["owner_id"], run["id"], "RUNNING", lease_token=live_token, expected_version=999
            )
        self.assertEqual(ver_ctx.exception.status_code, 409)

        # Valid lease + version succeeds!
        updated = self.store.transition_run_state(
            self.alice["owner_id"], run["id"], "RUNNING", lease_token=live_token, expected_version=2
        )
        self.assertEqual(updated["status"], "RUNNING")
        self.assertEqual(updated["state_version"], 3)

    def test_09_invalid_state_transitions_rejected(self):
        self.assertFalse(can_transition_run("VERIFIED", "RUNNING"))
        self.assertFalse(can_transition_run("CANCELLED", "RUNNING"))
        self.assertFalse(can_transition_run("QUEUED", "VERIFIED"))
        bundle = self.engine.submit_and_run(owner_id=self.alice["owner_id"], prompt="Add task Done")
        self.assertEqual(bundle["run"]["status"], "VERIFIED")
        with self.assertRaises(AgentStoreError) as ctx:
            self.store.transition_run_state(self.alice["owner_id"], bundle["run"]["id"], "RUNNING")
        self.assertEqual(ctx.exception.status_code, 409)

    def test_10_duplicate_idempotency_and_concurrent_budget_reservations(self):
        def submit(_idx):
            return self.store.create_run(
                owner_id=self.alice["owner_id"],
                prompt="Add task Single",
                idempotency_key="pg-idem-001",
                budget_cap_usd=0.01,
            )

        with ThreadPoolExecutor(max_workers=3) as pool:
            results = list(pool.map(submit, range(3)))
        ids = {r[0]["id"] for r in results}
        self.assertEqual(len(ids), 1)
        run_id = next(iter(ids))

        # Changed payload with same idempotency key fails with 409.
        with self.assertRaises(AgentStoreError) as ctx:
            self.store.create_run(
                owner_id=self.alice["owner_id"],
                prompt="Add task Different",
                idempotency_key="pg-idem-001",
            )
        self.assertEqual(ctx.exception.status_code, 409)

        # Concurrent budget reservations enforce shared cap via FOR UPDATE.
        def reserve(_idx):
            try:
                self.store.reserve_budget(self.alice["owner_id"], run_id, "claude-haiku-4-5", Decimal("0.006"))
                return "ok"
            except AgentStoreError as exc:
                return str(exc.status_code)

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = sorted(pool.map(reserve, range(2)))
        self.assertEqual(outcomes, ["402", "ok"])

        actual = compute_actual_cost_usd("claude-haiku-4-5", 1000, 200)
        self.store.settle_budget(self.alice["owner_id"], run_id, "claude-haiku-4-5", 6000, actual, 1000, 200)
        r = self.store.get_run_bundle(self.alice["owner_id"], run_id)["run"]
        self.assertEqual(r["reserved_usd"], 0.0)
        self.assertAlmostEqual(r["settled_usd"], float(actual), places=6)

    def test_11_database_constraints_and_http_api_two_user_isolation(self):
        # CHECK constraint on invalid status rejected by PostgreSQL.
        with self.assertRaises(IntegrityError):
            with self.store.engine.begin() as conn:
                conn.execute(
                    text("""INSERT INTO agent_runs(
                                id, owner_id, payload_hash, prompt, input_source, router_mode,
                                status, created_at, updated_at
                            ) VALUES (
                                :rid, :oid, 'ph', 'bad', 'text', 'rules', 'NOT_A_STATE', 1, 1
                            )"""),
                    {"rid": str(uuid.uuid4()), "oid": self.alice["owner_id"]},
                )

        # Open owner registration must be blocked (403) by default on PostgreSQL!
        agent_api._CACHE_KEY = None
        agent_api._STORE = None
        agent_api._ENGINE = None
        with patch.dict(os.environ, {"BRANCHVOICE_ALLOW_OPEN_OWNER_REGISTRATION": "false"}):
            with TestClient(app, base_url="http://127.0.0.1:8001") as client:
                self.assertEqual(client.get("/api/agent/status").json()["backend"], "postgres-durable")
                self.assertEqual(client.post("/api/agent/owners", json={"username": "evil"}).status_code, 403)

        # Authenticated two-user isolation across conversations, runs, approvals, receipts, and events.
        with TestClient(app, base_url="http://127.0.0.1:8001") as client:
            a_hdr = {"Authorization": f"Bearer {self.alice['session_token']}"}
            b_hdr = {"Authorization": f"Bearer {self.bob['session_token']}"}
            conv = client.post("/api/agent/conversations", json={"title": "Alice PG"}, headers=a_hdr).json()["conversation"]
            client.post("/api/agent/tasks", json={"title": "Secret task"}, headers=a_hdr)
            run_resp = client.post(
                "/api/agent/runs",
                json={"prompt": "Complete task 1", "conversation_id": conv["id"]},
                headers=a_hdr,
            )
            self.assertEqual(run_resp.status_code, 200)
            run_data = run_resp.json()
            rid = run_data["run"]["id"]
            tok = run_data["approvals"][0]["token"]

            self.assertEqual(client.get("/api/agent/conversations", headers=b_hdr).json()["conversations"], [])
            self.assertEqual(client.get(f"/api/agent/conversations/{conv['id']}/messages", headers=b_hdr).status_code, 404)
            self.assertEqual(client.get("/api/agent/tasks", headers=b_hdr).json()["tasks"], [])
            self.assertEqual(client.get("/api/agent/runs", headers=b_hdr).json()["runs"], [])
            self.assertEqual(client.get(f"/api/agent/runs/{rid}", headers=b_hdr).status_code, 404)
            self.assertEqual(client.get(f"/api/agent/runs/{rid}/events", headers=b_hdr).status_code, 404)
            self.assertEqual(
                client.post(f"/api/agent/runs/{rid}/approval", json={"token": tok, "decision": "APPROVED"}, headers=b_hdr).status_code,
                404,
            )
            # Clean up cached API engine pool before tearDownClass.
            if agent_api._STORE is not None and hasattr(agent_api._STORE, "dispose"):
                agent_api._STORE.dispose()
            agent_api._CACHE_KEY = None
            agent_api._STORE = None
            agent_api._ENGINE = None

    def test_12_coderabbit_milestone_a_regressions(self):
        # 1. Plain postgresql:// URL normalizes cleanly to psycopg v3 driver.
        plain_url = "postgresql://" + DATABASE_URL[len("postgresql+psycopg://"):]
        self.assertEqual(normalize_postgres_url(plain_url), DATABASE_URL)
        plain_store = PostgresAgentStore(plain_url)
        try:
            self.assertEqual(plain_store.list_tasks(self.alice["owner_id"]), [])
        finally:
            plain_store.dispose()

        # 2. conversation_id participates in idempotency payload hash.
        c1 = self.store.create_conversation(self.alice["owner_id"], "Conv A")
        c2 = self.store.create_conversation(self.alice["owner_id"], "Conv B")
        self.store.create_run(
            owner_id=self.alice["owner_id"], prompt="Add task Same", idempotency_key="conv-idem-01", conversation_id=c1["id"]
        )
        with self.assertRaises(AgentStoreError) as conv_ctx:
            self.store.create_run(
                owner_id=self.alice["owner_id"], prompt="Add task Same", idempotency_key="conv-idem-01", conversation_id=c2["id"]
            )
        self.assertEqual(conv_ctx.exception.status_code, 409)

        # 3. list_messages pagination reaches beyond 200 messages cleanly.
        for i in range(205):
            self.store.append_message(self.alice["owner_id"], c1["id"], "user", f"msg-{i}")
        page1 = self.store.list_messages(self.alice["owner_id"], c1["id"], after_id=0, limit=200)
        page2 = self.store.list_messages(self.alice["owner_id"], c1["id"], after_id=page1[-1]["id"], limit=200)
        self.assertEqual(len(page1), 200)
        self.assertEqual(len(page2), 5)
        self.assertEqual(page2[-1]["content"], "msg-204")

        # 4. Concurrent ensure_owner with same username recovers via savepoint cleanly.
        def ensure_once(_idx):
            return self.store.ensure_owner("race-owner")[0]

        with ThreadPoolExecutor(max_workers=3) as pool:
            owner_ids = set(pool.map(ensure_once, range(3)))
        self.assertEqual(len(owner_ids), 1)

        # 5. mark_restarted() default preserves live pending approvals & unexpired leases.
        self.store.create_task(self.alice["owner_id"], "Live approval")
        awaiting = self.engine.submit_and_run(owner_id=self.alice["owner_id"], prompt="Complete task 1")
        live_tok = awaiting["approvals"][0]["token"]
        self.assertEqual(self.store.mark_restarted()["revoked_approvals"], 0)
        still_pending = self.store.get_run_bundle(self.alice["owner_id"], awaiting["run"]["id"])
        self.assertEqual(still_pending["approvals"][0]["decision"], "PENDING")
        # Explicit global recovery after executors stopped still revokes it.
        self.assertEqual(self.store.mark_restarted(allow_global_recovery=True)["revoked_approvals"], 1)
        revoked = self.store.get_run_bundle(self.alice["owner_id"], awaiting["run"]["id"])
        self.assertEqual(revoked["approvals"][0]["decision"], "RESTART")
        self.assertEqual(revoked["approvals"][0]["token"], live_tok)

        # 6. Stale worker in open_approval_tx no-match branch cannot overwrite recovery worker's step.
        run_nf, _ = self.store.create_run(owner_id=self.alice["owner_id"], prompt="Complete task 999")
        claim = self.store.claim_run_lease(self.alice["owner_id"], run_nf["id"], "w-live")
        step_id = str(uuid.uuid4())
        self.store.save_planned_steps(
            self.alice["owner_id"],
            run_nf["id"],
            [{
                "id": step_id, "step_index": 0, "tool_name": "complete_task",
                "args_json": '{"task_id":999}', "risk_level": "LOCAL_WRITE",
                "policy": "ASK", "policy_reason": "test", "status": "PLANNED",
                "approval_binding": "b", "untrusted_source": False,
            }],
            lease_token=claim["lease_token"],
        )
        with self.assertRaises(AgentStoreError) as stale_open_ctx:
            self.store.open_approval_tx(
                self.alice["owner_id"], run_nf["id"],
                {"id": step_id, "step_index": 0, "tool_name": "complete_task"},
                {"task_id": 999}, lease_token="wrong-stale-token",
            )
        self.assertEqual(stale_open_ctx.exception.status_code, 409)
        unchanged = self.store.get_run_bundle(self.alice["owner_id"], run_nf["id"])
        self.assertEqual(unchanged["steps"][0]["status"], "PLANNED")

        # 7. begin_external_dispatch rejects non-PENDING intents & respects CANCELLED;
        #    finish_external_dispatch preserves CANCELLED without reopening run!
        wh = self.engine.submit_and_run(owner_id=self.alice["owner_id"], prompt="notify ops: Hello")
        wh_rid = wh["run"]["id"]
        wh_sid = wh["steps"][0]["id"]
        wh_tok = wh["approvals"][0]["token"]
        wh_binding = wh["steps"][0]["approval_binding"]
        with self.store.engine.begin() as conn:
            conn.execute(text("UPDATE agent_approvals SET decision = 'APPROVED' WHERE token = :t"), {"t": wh_tok})
            conn.execute(
                text("""INSERT INTO provider_intents(
                            id, run_id, step_id, owner_id, provider_idempotency_key,
                            destination, payload_json, status, created_at, updated_at
                        ) VALUES (:id, :rid, :sid, :oid, 'wh-cr-01', 'ops', '{}'::jsonb, 'PENDING', 1, 1)"""),
                {"id": str(uuid.uuid4()), "rid": wh_rid, "sid": wh_sid, "oid": self.alice["owner_id"]},
            )
        dispatched = self.store.begin_external_dispatch(self.alice["owner_id"], wh_rid, wh_sid)
        self.assertIsNotNone(dispatched)
        # Second dispatch attempt while DISPATCHED must return None!
        self.assertIsNone(self.store.begin_external_dispatch(self.alice["owner_id"], wh_rid, wh_sid))
        # Owner cancels while external call is in flight; confirmation records receipt WITHOUT reopening run!
        self.store.cancel_run_tx(self.alice["owner_id"], wh_rid)
        res_state = self.store.finish_external_dispatch(
            self.alice["owner_id"], wh_rid, wh_sid, dispatched, wh_binding,
            {"status": "CONFIRMED", "provider_ref": "ref-after-cancel"},
        )
        self.assertEqual(res_state, "CONFIRMED_CANCELLED")
        after_wh = self.store.get_run_bundle(self.alice["owner_id"], wh_rid)
        self.assertEqual(after_wh["run"]["status"], "CANCELLED")
        self.assertEqual(after_wh["receipts"][0]["verified"]["provider_ref"], "ref-after-cancel")

        # 8. Unauthenticated POST /api/agent/session returns 403 in PostgreSQL mode.
        agent_api._CACHE_KEY = None
        agent_api._STORE = None
        agent_api._ENGINE = None
        with patch.dict(os.environ, {"BRANCHVOICE_ALLOW_OPEN_OWNER_REGISTRATION": "false"}):
            with TestClient(app, base_url="http://127.0.0.1:8001") as client:
                self.assertEqual(client.post("/api/agent/session", json={}).status_code, 403)
                # Authenticated pagination works via API.
                a_hdr = {"Authorization": f"Bearer {self.alice['session_token']}"}
                r1 = client.get(f"/api/agent/conversations/{c1['id']}/messages?after_id=0&limit=200", headers=a_hdr).json()
                self.assertEqual(len(r1["messages"]), 200)
                self.assertIsNotNone(r1["next_cursor"])
                r2 = client.get(
                    f"/api/agent/conversations/{c1['id']}/messages?after_id={r1['next_cursor']}&limit=200",
                    headers=a_hdr,
                ).json()
                self.assertEqual(len(r2["messages"]), 5)
                self.assertIsNone(r2["next_cursor"])
            if agent_api._STORE is not None and hasattr(agent_api._STORE, "dispose"):
                agent_api._STORE.dispose()
            agent_api._CACHE_KEY = None
            agent_api._STORE = None
            agent_api._ENGINE = None

        # 9. SQLite AgentEngine rejects conversation_id explicitly (501), never TypeError.
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp:
            sq = AgentStore(Path(tmp) / "sq.sqlite3")
            sq_owner = sq.create_owner("sq-user")
            sq_eng = AgentEngine(sq)
            with self.assertRaises(AgentStoreError) as sq_ctx:
                sq_eng.submit_and_run(
                    owner_id=sq_owner["owner_id"], prompt="Add task X", conversation_id=c1["id"]
                )
            self.assertEqual(sq_ctx.exception.status_code, 501)

    def test_13_coderabbit_round2_dispatch_lease_legacy_hash_and_terminal_guard(self):
        # 1. Legacy idempotency hash (without conversation_id) remains replayable when conversation matches,
        #    and rejects when conversation differs.
        import hashlib
        import json
        legacy_base = {
            "prompt": "Add task Legacy",
            "input_source": "text",
            "router_mode": "rules",
            "budget_cap_usd": 0.05,
            "max_steps": 5,
        }
        legacy_hash = hashlib.sha256(
            json.dumps(legacy_base, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        legacy_rid = str(uuid.uuid4())
        with self.store.engine.begin() as conn:
            conn.execute(
                text("""INSERT INTO agent_runs(
                            id, owner_id, payload_hash, prompt, input_source, router_mode,
                            status, idempotency_key, budget_cap_usd, max_steps, created_at, updated_at
                        ) VALUES (
                            :id, :oid, :ph, 'Add task Legacy', 'text', 'rules',
                            'VERIFIED', 'legacy-idem-01', 0.05, 5, 1, 1
                        )"""),
                {"id": legacy_rid, "oid": self.alice["owner_id"], "ph": legacy_hash},
            )
        replayed_run, was_replayed = self.store.create_run(
            owner_id=self.alice["owner_id"], prompt="Add task Legacy", idempotency_key="legacy-idem-01"
        )
        self.assertTrue(was_replayed)
        self.assertEqual(replayed_run["id"], legacy_rid)
        conv = self.store.create_conversation(self.alice["owner_id"], "Other")
        with self.assertRaises(AgentStoreError) as diff_ctx:
            self.store.create_run(
                owner_id=self.alice["owner_id"], prompt="Add task Legacy",
                idempotency_key="legacy-idem-01", conversation_id=conv["id"],
            )
        self.assertEqual(diff_ctx.exception.status_code, 409)

        # 2. Approval-triggered DISPATCHED intent gets a lease expiry and enters RECONCILING on reclaim_expired_leases().
        wh = self.engine.submit_and_run(owner_id=self.alice["owner_id"], prompt="notify ops: Crash test")
        wh_rid, wh_sid, wh_tok = wh["run"]["id"], wh["steps"][0]["id"], wh["approvals"][0]["token"]
        with self.store.engine.begin() as conn:
            conn.execute(text("UPDATE agent_approvals SET decision = 'APPROVED' WHERE token = :t"), {"t": wh_tok})
            conn.execute(text("UPDATE agent_runs SET status = 'RUNNING' WHERE id = :r"), {"r": wh_rid})
            conn.execute(
                text("""INSERT INTO provider_intents(
                            id, run_id, step_id, owner_id, provider_idempotency_key,
                            destination, payload_json, status, created_at, updated_at
                        ) VALUES (:id, :rid, :sid, :oid, 'wh-crash-02', 'ops', '{}'::jsonb, 'PENDING', 1, 1)"""),
                {"id": str(uuid.uuid4()), "rid": wh_rid, "sid": wh_sid, "oid": self.alice["owner_id"]},
            )
        self.assertIsNotNone(self.store.begin_external_dispatch(self.alice["owner_id"], wh_rid, wh_sid))
        reclaimed = self.store.reclaim_expired_leases(now=int(time.time()) + 120)
        self.assertIn(wh_rid, reclaimed)
        after = self.store.get_run_bundle(self.alice["owner_id"], wh_rid)
        self.assertEqual(after["run"]["status"], "RECONCILING")
        self.assertEqual(after["provider_intents"][0]["status"], "UNKNOWN_OUTCOME")

        # 3. Terminal CANCELLED run is preserved when open_approval_tx hits no matching open task.
        cancelled_run, _ = self.store.create_run(owner_id=self.alice["owner_id"], prompt="Complete task 888")
        claim = self.store.claim_run_lease(self.alice["owner_id"], cancelled_run["id"], "w1")
        sid = str(uuid.uuid4())
        self.store.save_planned_steps(
            self.alice["owner_id"],
            cancelled_run["id"],
            [{
                "id": sid, "step_index": 0, "tool_name": "complete_task",
                "args_json": '{"task_id":888}', "risk_level": "LOCAL_WRITE",
                "policy": "ASK", "policy_reason": "test", "status": "PLANNED",
                "approval_binding": "b", "untrusted_source": False,
            }],
            lease_token=claim["lease_token"],
        )
        # Release the worker lease (idle run) before owner cancel -> immediate CANCELLED.
        with self.store.engine.begin() as conn:
            conn.execute(
                text("UPDATE agent_runs SET lease_owner = NULL, lease_token = NULL, lease_expires_at = NULL WHERE id = :r"),
                {"r": cancelled_run["id"]},
            )
        self.store.cancel_run_tx(self.alice["owner_id"], cancelled_run["id"])
        ok = self.store.open_approval_tx(
            self.alice["owner_id"], cancelled_run["id"],
            {"id": sid, "step_index": 0, "tool_name": "complete_task"},
            {"task_id": 888},
        )
        self.assertFalse(ok)
        self.assertEqual(self.store.get_run_bundle(self.alice["owner_id"], cancelled_run["id"])["run"]["status"], "CANCELLED")

    def test_14_premerge_audit_regressions(self):
        # 1. SQLite reclaim_expired_leases clears lease_token AND _assert_lease rejects null expiry.
        with tempfile.TemporaryDirectory() as tmp:
            sq = AgentStore(Path(tmp) / "sq.sqlite3")
            owner = sq.create_owner("sq-lease")
            run, _ = sq.create_run(owner_id=owner["owner_id"], prompt="Add task Fence")
            claim = sq.claim_run_lease(owner["owner_id"], run["id"], "w-dead")
            old_tok = claim["lease_token"]
            with sq.tx() as db:
                db.execute(
                    "UPDATE agent_runs SET lease_expires_at=? WHERE id=?",
                    (int(time.time()) - 10, run["id"]),
                )
            self.assertEqual(sq.reclaim_expired_leases(), [run["id"]])
            with self.assertRaises(AgentStoreError) as stale_ctx:
                sq.save_planned_steps(owner["owner_id"], run["id"], [], lease_token=old_tok)
            self.assertEqual(stale_ctx.exception.status_code, 409)
            # Direct null-expiry row with matching token must still fail closed.
            with sq.tx() as db:
                db.execute(
                    "UPDATE agent_runs SET lease_token=?, lease_expires_at=NULL WHERE id=?",
                    ("orphan-tok", run["id"]),
                )
            with self.assertRaises(AgentStoreError) as null_exp_ctx:
                sq.mark_run_running(owner["owner_id"], run["id"], lease_token="orphan-tok")
            self.assertEqual(null_exp_ctx.exception.status_code, 409)

        # 2. PostgreSQL decide_approval_tx commits a recoverable continuation lease atomically.
        self.store.create_task(self.alice["owner_id"], "Step one")
        multi = self.engine.submit_and_run(
            owner_id=self.alice["owner_id"],
            prompt="Complete task 1 and add task Followup",
        )
        self.assertEqual(multi["run"]["status"], "AWAITING_APPROVAL")
        action, meta = self.store.decide_approval_tx(
            self.alice["owner_id"], multi["run"]["id"], multi["approvals"][0]["token"], "APPROVED"
        )
        self.assertEqual(action, "ADVANCED")
        self.assertIsNotNone((meta or {}).get("lease_token"))
        # Simulate crash before _advance_steps finishes step 2: lease expiry triggers reclaim!
        reclaimed = self.store.reclaim_expired_leases(now=int(time.time()) + 120)
        self.assertIn(multi["run"]["id"], reclaimed)
        interrupted = self.store.get_run_bundle(self.alice["owner_id"], multi["run"]["id"])
        self.assertEqual(interrupted["run"]["status"], "INTERRUPTED")
        resumed = self.engine.resume_run(self.alice["owner_id"], multi["run"]["id"])
        self.assertEqual(resumed["run"]["status"], "VERIFIED")
        titles = sorted(t["title"] for t in self.store.list_tasks(self.alice["owner_id"]))
        self.assertEqual(titles, ["Followup", "Step one"])
        self.assertEqual(len(resumed["receipts"]), 2)

        # 3. agent_api cache key stays untouched when PostgreSQL initialization fails.
        with tempfile.TemporaryDirectory() as tmp:
            with storage.use_data(Path(tmp)):
                agent_api._CACHE_KEY = None
                agent_api._STORE = None
                agent_api._ENGINE = None
                with patch.dict(os.environ, {"DATABASE_URL": ""}):
                    sqlite_store = agent_api.get_default_store()
                    prev_key = agent_api._CACHE_KEY
                with patch.dict(os.environ, {"DATABASE_URL": "postgresql://localhost:not-a-port/branchvoice"}):
                    with self.assertRaises(ValueError):
                        agent_api.get_default_store()
                self.assertIs(agent_api._STORE, sqlite_store)
                self.assertEqual(agent_api._CACHE_KEY, prev_key)
                agent_api._CACHE_KEY = None
                agent_api._STORE = None
                agent_api._ENGINE = None
