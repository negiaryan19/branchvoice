"""Real PostgreSQL + Redis + Celery + Dispatcher + Supervisor integration & failure-injection suite.

Requires live disposable PostgreSQL (`DATABASE_URL=postgresql+psycopg://...`) and
Redis (`REDIS_URL=redis://...`) with NO external dispatcher/worker/supervisor processes
sharing the same DB/Redis so controlled failure-injection tests own scheduling.
Never uses mocked Redis, mocked Celery, or SQLite.
"""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from fastapi.testclient import TestClient
from redis import Redis
from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError

from backend import agent_api, storage
from backend.cloud import agent_app, agent_tasks, dispatch, health, supervisor
from backend.cloud.agent_engine import AgentEngine
from backend.cloud.agent_store import AgentStoreError
from backend.cloud.postgres_agent_store import PostgresAgentStore, normalize_postgres_url

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.ci_safety import assert_safe_destructive_cloud_env  # noqa: E402

RAW_DB_URL = os.getenv("TEST_POSTGRES_URL") or os.getenv("DATABASE_URL", "")
REDIS_URL = os.getenv("TEST_REDIS_URL") or os.getenv("REDIS_URL", "")
IS_CLOUD_READY = bool(
    RAW_DB_URL.strip().casefold().startswith(("postgresql://", "postgresql+psycopg://"))
    and REDIS_URL.strip().casefold().startswith(("redis://", "rediss://"))
)
DATABASE_URL = normalize_postgres_url(RAW_DB_URL) if IS_CLOUD_READY else ""


def _swap_dbname(db_url: str, dbname: str) -> str:
    parsed = urlsplit(db_url)
    return urlunsplit((parsed.scheme, parsed.netloc, f"/{dbname}", parsed.query, parsed.fragment))


def _run_alembic(db_url: str, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "DATABASE_URL": db_url, "REDIS_URL": REDIS_URL}
    res = subprocess.run(
        [sys.executable, "-m", "alembic", *args],
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
    )
    if check and res.returncode != 0:
        raise AssertionError(f"alembic {' '.join(args)} failed:\n{res.stdout}\n{res.stderr}")
    return res


def _guard_cloud_targets() -> None:
    assert_safe_destructive_cloud_env(
        require_redis=True,
        extra_postgres_urls=(("DATABASE_URL(imported)", DATABASE_URL),),
        extra_redis_urls=(("REDIS_URL(imported)", REDIS_URL),),
    )


def _reset_cloud(store: PostgresAgentStore) -> None:
    _guard_cloud_targets()
    with store.engine.begin() as conn:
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
    if REDIS_URL:
        with Redis.from_url(REDIS_URL, socket_connect_timeout=2, socket_timeout=2) as r:
            r.flushdb()


def _wait_until(predicate, timeout: float = 20.0, interval: float = 0.1, desc: str = "condition"):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        val = predicate()
        if val:
            return val
        time.sleep(interval)
    raise AssertionError(f"Timed out after {timeout}s waiting for {desc}")


class _MockExternalLedger:
    """Deterministic mock external provider with a persistent side-effect ledger."""

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.ledger: dict[str, dict] = {}
        self.mode = "confirm"  # confirm | timeout_after_write | unknown_outcome

    def dispatch(self, intent: dict) -> dict:
        key = intent["provider_idempotency_key"]
        self.calls.append(key)
        if key in self.ledger:
            return {"status": "CONFIRMED", "provider_ref": self.ledger[key]["ref"], "detail": "idempotent replay"}
        if self.mode == "timeout_after_write":
            self.ledger[key] = {"ref": f"ext-{len(self.ledger) + 1}", "dest": intent["destination"]}
            raise TimeoutError("simulated timeout after remote side effect")
        if self.mode == "unknown_outcome":
            return {"status": "UNKNOWN_OUTCOME", "detail": "provider 502; outcome unknown"}
        ref = f"ext-{len(self.ledger) + 1}"
        self.ledger[key] = {"ref": ref, "dest": intent["destination"]}
        return {"status": "CONFIRMED", "provider_ref": ref, "detail": "delivered"}


@unittest.skipUnless(IS_CLOUD_READY, "Live PostgreSQL and Redis required for Phase 4.2B E2E tests")
class DurableCeleryE2ETests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _guard_cloud_targets()
        cls._saved_env = {
            k: os.environ.get(k)
            for k in (
                "DATABASE_URL",
                "REDIS_URL",
                "BRANCHVOICE_AGENT_EXECUTION_MODE",
                "BRANCHVOICE_ALLOW_OPEN_OWNER_REGISTRATION",
            )
        }
        os.environ["DATABASE_URL"] = DATABASE_URL
        os.environ["REDIS_URL"] = REDIS_URL
        os.environ["BRANCHVOICE_AGENT_EXECUTION_MODE"] = "celery"
        os.environ["BRANCHVOICE_ALLOW_OPEN_OWNER_REGISTRATION"] = "false"
        _run_alembic(DATABASE_URL, "upgrade", "head")
        cls.store = PostgresAgentStore(DATABASE_URL)

    @classmethod
    def tearDownClass(cls):
        cls.store.dispose()
        if agent_api._STORE is not None and hasattr(agent_api._STORE, "dispose"):
            agent_api._STORE.dispose()
        agent_api._STORE = None
        agent_api._ENGINE = None
        agent_api._CACHE_KEY = None
        for k, v in cls._saved_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(storage.use_data(Path(tmp)))
        _reset_cloud(self.store)
        self.alice = self.store.create_owner("alice")
        self.bob = self.store.create_owner("bob")
        self.env = {
            **os.environ,
            "DATABASE_URL": DATABASE_URL,
            "REDIS_URL": REDIS_URL,
            "BRANCHVOICE_AGENT_EXECUTION_MODE": "celery",
            "BRANCHVOICE_ALLOW_OPEN_OWNER_REGISTRATION": "false",
            "BRANCHVOICE_AGENT_LEASE_SECONDS": "12",
            "BRANCHVOICE_DISPATCH_POLL_SECONDS": "0.1",
            "BRANCHVOICE_SUPERVISOR_INTERVAL_SECONDS": "1",
        }
        self._procs: list[subprocess.Popen[str]] = []

    def tearDown(self):
        for p in self._procs:
            if p.poll() is None:
                p.terminate()
                try:
                    p.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    p.kill()
                    p.wait(timeout=5)

    def _start_worker(self, name: str) -> subprocess.Popen[str]:
        env = {**self.env, "BRANCHVOICE_WORKER_ID": name}
        proc = subprocess.Popen(
            [
                sys.executable, "-m", "celery",
                "-A", "backend.cloud.celery_app:app",
                "worker", "--pool=solo", "--loglevel=INFO",
                "-Q", "celery,agent,recovery",
                "--hostname", f"{name}@%h",
                "--without-mingle", "--without-gossip",
            ],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        self._procs.append(proc)
        _wait_until(
            lambda: any(h["worker_id"] == name and h["alive"] for h in self.store.list_worker_heartbeats(max_age_seconds=30)),
            timeout=25.0,
            desc=f"Celery worker {name} heartbeat ONLINE",
        )
        return proc

    def _start_dispatcher(self, name: str) -> subprocess.Popen[str]:
        env = {**self.env, "BRANCHVOICE_DISPATCHER_ID": name}
        proc = subprocess.Popen(
            [sys.executable, "-m", "backend.cloud.dispatch"],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        self._procs.append(proc)
        _wait_until(
            lambda: any(h["worker_id"] == name and h["alive"] for h in self.store.list_worker_heartbeats(max_age_seconds=30)),
            timeout=15.0,
            desc=f"dispatcher {name} heartbeat ONLINE",
        )
        return proc

    # ---------------- Workstream A: Migration 0007 & 0008 ----------------
    def test_01_migration_0007_composite_fks_audit_and_0008_roundtrip(self):
        temp_db = f"bv_m07_{uuid.uuid4().hex[:8]}"
        admin_url = _swap_dbname(DATABASE_URL, "postgres")
        temp_url = _swap_dbname(DATABASE_URL, temp_db)
        admin_eng = create_engine(admin_url, isolation_level="AUTOCOMMIT")
        try:
            with admin_eng.connect() as conn:
                conn.execute(text(f'CREATE DATABASE "{temp_db}"'))
            _run_alembic(temp_url, "upgrade", "0006")
            tmp_eng = create_engine(temp_url)
            o1, o2, r1, s1 = (str(uuid.uuid4()) for _ in range(4))
            with tmp_eng.begin() as conn:
                conn.execute(text("INSERT INTO owners(id, username, token_hash, token_salt) VALUES (:a,'a','h','s'), (:b,'b','h','s')"), {"a": o1, "b": o2})
                conn.execute(text("""INSERT INTO agent_runs(id, owner_id, payload_hash, prompt, input_source, router_mode, status, created_at, updated_at)
                                     VALUES (:r1, :o1, 'ph', 'ok', 'text', 'rules', 'QUEUED', 1, 1)"""), {"r1": r1, "o1": o1})
                conn.execute(text("""INSERT INTO agent_steps(id, run_id, owner_id, step_index, tool_name, risk_level, policy, status, created_at, updated_at)
                                     VALUES (:s1, :r1, :o1, 0, 'list_tasks', 'READ', 'ALLOW', 'PLANNED', 1, 1)"""), {"s1": s1, "r1": r1, "o1": o1})
            # Inject an incompatible cross-owner row at 0006 and prove 0007 aborts explicitly without deleting data.
            with tmp_eng.begin() as conn:
                conn.execute(text("""INSERT INTO agent_events(run_id, owner_id, event_type, created_at)
                                     VALUES (:r1, :o2, 'BAD', 2)"""), {"r1": r1, "o2": o2})
            bad = _run_alembic(temp_url, "upgrade", "0007", check=False)
            self.assertNotEqual(bad.returncode, 0)
            self.assertIn("agent_events", bad.stderr + bad.stdout)
            with tmp_eng.connect() as conn:
                self.assertEqual(conn.execute(text("SELECT COUNT(*) FROM agent_events")).scalar_one(), 1)

            # Remove the test mismatch explicitly, then verify 0006 -> 0007 -> 0008 -> 0007 -> 0006 -> 0008.
            with tmp_eng.begin() as conn:
                conn.execute(text("DELETE FROM agent_events WHERE owner_id = :o2"), {"o2": o2})
            _run_alembic(temp_url, "upgrade", "0007")
            _run_alembic(temp_url, "upgrade", "0008")
            _run_alembic(temp_url, "downgrade", "0007")
            _run_alembic(temp_url, "downgrade", "0006")
            _run_alembic(temp_url, "upgrade", "head")
            tmp_eng.dispose()
        finally:
            with admin_eng.connect() as conn:
                conn.execute(text(f"""
                    SELECT pg_terminate_backend(pid) FROM pg_stat_activity
                    WHERE datname = '{temp_db}' AND pid <> pg_backend_pid()
                """))
                conn.execute(text(f'DROP DATABASE IF EXISTS "{temp_db}"'))
            admin_eng.dispose()

    def test_02_cross_tenant_sql_insert_update_and_finish_dispatch_blocked(self):
        a_id, b_id = self.alice["owner_id"], self.bob["owner_id"]
        r_a, _ = self.store.create_run(owner_id=a_id, prompt="Add task Alpha")
        r_b, _ = self.store.create_run(owner_id=b_id, prompt="Add task Beta")
        s_a = str(uuid.uuid4())
        s_b = str(uuid.uuid4())
        with self.store.engine.begin() as conn:
            conn.execute(text("""INSERT INTO agent_steps(id, run_id, owner_id, step_index, tool_name, risk_level, policy, status, created_at, updated_at)
                                 VALUES (:sa, :ra, :oa, 0, 'list_tasks', 'READ', 'ALLOW', 'PLANNED', 1, 1),
                                        (:sb, :rb, :ob, 0, 'list_tasks', 'READ', 'ALLOW', 'PLANNED', 1, 1)"""),
                         {"sa": s_a, "ra": r_a["id"], "oa": a_id, "sb": s_b, "rb": r_b["id"], "ob": b_id})

        # Every legacy 0005 table rejects mismatched (run_id, owner_id) inserts.
        bad_inserts = [
            ("INSERT INTO agent_steps(id, run_id, owner_id, step_index, tool_name, risk_level, policy, status, created_at, updated_at) VALUES (:id,:ra,:ob,1,'list_tasks','READ','ALLOW','PLANNED',1,1)",
             {"id": str(uuid.uuid4()), "ra": r_a["id"], "ob": b_id}),
            ("INSERT INTO agent_events(run_id, owner_id, event_type, created_at) VALUES (:ra,:ob,'X',1)",
             {"ra": r_a["id"], "ob": b_id}),
            ("INSERT INTO agent_outbox(run_id, owner_id, topic, status, created_at, updated_at) VALUES (:ra,:ob,'t','PENDING',1,1)",
             {"ra": r_a["id"], "ob": b_id}),
            ("INSERT INTO budget_ledger(run_id, owner_id, entry_type, model, amount_usd, created_at) VALUES (:ra,:ob,'RESERVE','m',0.01,1)",
             {"ra": r_a["id"], "ob": b_id}),
            ("INSERT INTO agent_approvals(token, run_id, step_id, owner_id, tool_name, target_label, binding_hash, expires_at, created_at) VALUES (:tok,:ra,:sa,:ob,'complete_task','t','bh',9999999999,1)",
             {"tok": f"tok-{uuid.uuid4().hex}", "ra": r_a["id"], "sa": s_a, "ob": b_id}),
            # Cross-run step mismatch even within same owner rejected by uq_agent_steps_id_run_owner.
            ("INSERT INTO agent_receipts(run_id, step_id, owner_id, tool_name, source, verified_json, recorded_at) VALUES (:ra,:sb,:ob,'t','s','{}'::jsonb,1)",
             {"ra": r_a["id"], "sb": s_b, "ob": b_id}),
            ("INSERT INTO provider_intents(id, run_id, step_id, owner_id, provider_idempotency_key, destination, payload_json, status, created_at, updated_at) VALUES (:id,:ra,:sa,:ob,:pk,'d','{}'::jsonb,'PENDING',1,1)",
             {"id": str(uuid.uuid4()), "ra": r_a["id"], "sa": s_a, "ob": b_id, "pk": f"pk-{uuid.uuid4().hex}"}),
        ]
        for sql, params in bad_inserts:
            with self.assertRaises(IntegrityError, msg=sql):
                with self.store.engine.begin() as conn:
                    conn.execute(text(sql), params)

        # Cross-tenant UPDATE attempting to reparent agent_steps.owner_id fails.
        with self.assertRaises(IntegrityError):
            with self.store.engine.begin() as conn:
                conn.execute(text("UPDATE agent_steps SET owner_id = :ob WHERE id = :sa"), {"ob": b_id, "sa": s_a})

        # finish_external_dispatch rejects wrong owner_id cleanly without mutating Alice's records.
        with self.assertRaises(AgentStoreError) as ctx:
            self.store.finish_external_dispatch(
                b_id, r_a["id"], s_a,
                {"id": str(uuid.uuid4()), "destination": "d", "provider_idempotency_key": "k"},
                "bh",
                {"status": "CONFIRMED", "provider_ref": "x"},
            )
        self.assertEqual(ctx.exception.status_code, 404)

    # ---------------- Workstreams B/C/D/F/I/K: Full 20-step E2E Demo ----------------
    def test_03_full_e2e_celery_worker_kill_restart_approval_duplicate_and_isolation(self):
        worker1 = self._start_worker("w-e2e-1")
        dispatcher = self._start_dispatcher("disp-e2e-1")
        supervisor.run_once(self.store, worker_id="sup-e2e-1")
        _ = dispatcher

        t1 = self.store.create_task(self.alice["owner_id"], "Existing anchor")
        self.assertEqual(t1["id"], 1)

        headers_a = {"Authorization": f"Bearer {self.alice['session_token']}"}
        headers_b = {"Authorization": f"Bearer {self.bob['session_token']}"}

        # Verify real readiness endpoint reports READY with migration 0008, Redis ping, Celery worker, agent queue, dispatcher, supervisor.
        with TestClient(agent_app.app) as client:
            ready = client.get("/api/agent/ready")
            self.assertEqual(ready.status_code, 200, ready.text)
            body = ready.json()
            self.assertTrue(body["execution_ready"])
            self.assertEqual(body["postgres"]["migration_current"], "0008")
            self.assertGreaterEqual(body["workers"]["celery_online"], 1)
            self.assertGreaterEqual(body["workers"]["dispatcher_online"], 1)
            self.assertGreaterEqual(body["workers"]["supervisor_online"], 1)
            self.assertTrue(body["workers"]["worker_task_registered"])
            self.assertTrue(body["workers"]["worker_consumes_agent_queue"])

            # Submit authenticated background execution -> HTTP 202 (non-blocking).
            sub = client.post(
                "/api/agent/runs",
                json={"prompt": "Add task Review spec and complete task #1"},
                headers=headers_a,
            )
            self.assertEqual(sub.status_code, 202, sub.text)
            run_id = sub.json()["run"]["id"]

            # Real Celery worker claims, executes step 0 (create_task), checkpoints, then pauses for approval on step 1.
            bundle = _wait_until(
                lambda: (
                    b if (b := client.get(f"/api/agent/runs/{run_id}", headers=headers_a).json())["run"]["status"] == "AWAITING_APPROVAL"
                    else None
                ),
                timeout=20.0,
                desc="run reaching AWAITING_APPROVAL via real Celery worker",
            )
            self.assertEqual(len(bundle["approvals"]), 1)
            self.assertGreaterEqual(len(bundle["checkpoints"]), 1)
            approval_tok = bundle["approvals"][0]["token"]

            # Kill worker1 forcefully (SIGKILL) and verify task #1 is still open and approval persists.
            worker1.send_signal(signal.SIGKILL)
            worker1.wait(timeout=5)
            # Restart API client by disposing cache & spinning up fresh worker2.
            agent_api.get_default_store().dispose()
            agent_api._STORE = None
            agent_api._CACHE_KEY = None
            worker2 = self._start_worker("w-e2e-2")
            _ = worker2

        # Fresh API instance after restart retrieves the exact persisted approval.
        with TestClient(agent_app.app) as client2:
            pending = client2.get("/api/agent/approvals/pending", headers=headers_a)
            self.assertEqual(pending.status_code, 200)
            self.assertEqual(len(pending.json()["approvals"]), 1)
            self.assertEqual(pending.json()["approvals"][0]["token"], approval_tok)

            # Bob cannot read Alice's run, checkpoints, receipts, or approve her action.
            self.assertEqual(client2.get(f"/api/agent/runs/{run_id}", headers=headers_b).status_code, 404)
            self.assertEqual(client2.get(f"/api/agent/runs/{run_id}/checkpoints", headers=headers_b).status_code, 404)
            self.assertEqual(client2.get(f"/api/agent/runs/{run_id}/receipts", headers=headers_b).status_code, 404)
            self.assertEqual(
                client2.post(
                    f"/api/agent/runs/{run_id}/approval",
                    json={"token": approval_tok, "decision": "APPROVED"},
                    headers=headers_b,
                ).status_code,
                404,
            )

            # Approve exact action -> enqueues durable outbox continuation -> worker2 finishes run.
            dec = client2.post(
                f"/api/agent/runs/{run_id}/approval",
                json={"token": approval_tok, "decision": "APPROVED", "idempotency_key": f"idem-ap-{uuid.uuid4().hex[:8]}"},
                headers=headers_a,
            )
            self.assertEqual(dec.status_code, 200, dec.text)
            self.assertEqual(dec.json()["run"]["status"], "QUEUED")

            final = _wait_until(
                lambda: (
                    b if (b := client2.get(f"/api/agent/runs/{run_id}", headers=headers_a).json())["run"]["status"] == "VERIFIED"
                    else None
                ),
                timeout=20.0,
                desc="run finishing VERIFIED on replacement worker2",
            )
            self.assertEqual(len(final["receipts"]), 2)
            # Duplicate queue message delivery must NOT duplicate task creation or receipts.
            self.assertTrue(agent_tasks.dispatch_agent_run_celery(run_id, self.alice["owner_id"]))
            time.sleep(1.5)
            after_dup = client2.get(f"/api/agent/runs/{run_id}", headers=headers_a).json()
            self.assertEqual(after_dup["run"]["status"], "VERIFIED")
            self.assertEqual(len(after_dup["receipts"]), 2)
            alice_tasks = client2.get("/api/agent/tasks", headers=headers_a).json()["tasks"]
            self.assertEqual(len(alice_tasks), 2)
            self.assertEqual({t["title"]: t["status"] for t in alice_tasks}, {"Existing anchor": "completed", "Review spec": "open"})

    # ---------------- Workstreams C/D/G/H: Failure Injection Matrix ----------------
    def test_04_outbox_backoff_deadletter_requeue_expired_claim_and_stranded_queued(self):
        run, _ = self.store.create_run(owner_id=self.alice["owner_id"], prompt="Add task Outbox retry")

        # 1. Simulate broker unavailable during publish -> exponential backoff retry, then FAILED dead-letter.
        def broken_publish(_rid, _oid, topic="agent.execute_run"):
            raise ConnectionError("redis down")

        for _ in range(5):
            # Force next_attempt_at eligible immediately to verify exact max_attempts=5 dead-letter transition.
            with self.store.engine.begin() as conn:
                conn.execute(text("UPDATE agent_outbox SET next_attempt_at = 0 WHERE run_id = :rid"), {"rid": run["id"]})
            self.assertTrue(dispatch.dispatch_one_agent_outbox(worker_id="d1", store=self.store, publisher=broken_publish))

        failed = self.store.list_failed_outbox(owner_id=self.alice["owner_id"])
        self.assertEqual(len(failed), 1)
        self.assertEqual(failed[0]["attempts"], 5)
        self.assertIn("ConnectionError", failed[0]["last_error"])

        # Requeue dead-letter and simulate expired dispatcher claim -> supervisor recovers it cleanly.
        self.assertTrue(self.store.requeue_failed_outbox(failed[0]["id"], owner_id=self.alice["owner_id"]))
        claimed = self.store.claim_next_outbox("d-crashed", lease_seconds=1)
        self.assertIsNotNone(claimed)
        with self.store.engine.begin() as conn:
            conn.execute(text("UPDATE agent_outbox SET lease_expires_at = 1 WHERE id = :id"), {"id": claimed["id"]})
        sweep = self.store.run_recovery_sweep(now=int(time.time()))
        self.assertGreaterEqual(sweep["expired_outbox"], 1)

        published: list[tuple[str, str, str]] = []
        self.assertTrue(dispatch.dispatch_one_agent_outbox(
            worker_id="d2",
            store=self.store,
            publisher=lambda rid, oid, topic="agent.execute_run": (published.append((rid, oid, topic)) or True),
        ))
        self.assertEqual(published, [(run["id"], self.alice["owner_id"], "agent.plan_and_run")])

        # 2. Stranded QUEUED run (no pending outbox intent) recovered automatically by supervisor sweep.
        stranded_run, _ = self.store.create_run(owner_id=self.alice["owner_id"], prompt="Add task Stranded")
        with self.store.engine.begin() as conn:
            conn.execute(text("DELETE FROM agent_outbox WHERE run_id = :rid"), {"rid": stranded_run["id"]})
            conn.execute(text("UPDATE agent_runs SET updated_at = :old WHERE id = :rid"), {"old": int(time.time()) - 120, "rid": stranded_run["id"]})
        sweep2 = self.store.run_recovery_sweep(now=int(time.time()))
        self.assertGreaterEqual(sweep2["stranded_queued"], 1)
        reclaimed_intent = self.store.claim_next_outbox("d3")
        self.assertIsNotNone(reclaimed_intent)
        self.assertEqual(reclaimed_intent["run_id"], stranded_run["id"])

    def test_05_worker_lease_recovery_checkpoint_reuse_retry_deadline_and_cancel(self):
        # 1. Lease expiry after checkpoint -> stale worker rejected -> resume completes without duplicating step 0.
        run, _ = self.store.create_run(owner_id=self.alice["owner_id"], prompt="Add task StepZero and list tasks")
        claim1 = self.store.claim_run_lease(self.alice["owner_id"], run["id"], "w-old", lease_seconds=5)
        old_tok = claim1["lease_token"]
        step0_id, step1_id = str(uuid.uuid4()), str(uuid.uuid4())
        self.store.save_planned_steps(self.alice["owner_id"], run["id"], [
            {"id": step0_id, "step_index": 0, "tool_name": "create_task", "args_json": json.dumps({"title": "StepZero"}), "risk_level": "LOCAL_WRITE", "policy": "ALLOW", "policy_reason": "ok", "status": "PLANNED", "approval_binding": None, "untrusted_source": False},
            {"id": step1_id, "step_index": 1, "tool_name": "list_tasks", "args_json": json.dumps({"status": "all"}), "risk_level": "READ", "policy": "ALLOW", "policy_reason": "ok", "status": "PLANNED", "approval_binding": None, "untrusted_source": False},
        ], lease_token=old_tok)
        self.store.execute_allow_step_tx(
            self.alice["owner_id"], run["id"],
            {"id": step0_id, "step_index": 0, "tool_name": "create_task"},
            {"title": "StepZero"}, lease_token=old_tok,
        )
        # Simulate worker crash & lease expiry.
        with self.store.engine.begin() as conn:
            conn.execute(text("UPDATE agent_runs SET lease_expires_at = 1 WHERE id = :rid"), {"rid": run["id"]})
        sweep = self.store.run_recovery_sweep(now=int(time.time()))
        self.assertIn(run["id"], sweep["reclaimed_run_ids"])
        # Stale worker MUST be rejected.
        with self.assertRaises(AgentStoreError) as ctx:
            self.store.finalize_run_verified(self.alice["owner_id"], run["id"], lease_token=old_tok)
        self.assertEqual(ctx.exception.status_code, 409)
        # Resume from checkpoint completes step 1 only; exactly 1 task "StepZero" exists!
        self.store.resume_run_tx(self.alice["owner_id"], run["id"], enqueue_continuation=False)
        resumed = AgentEngine(self.store).execute_run(self.alice["owner_id"], run["id"], worker_id="w-new")
        self.assertEqual(resumed["run"]["status"], "VERIFIED")
        self.assertEqual(len([t for t in self.store.list_tasks(self.alice["owner_id"]) if t["title"] == "StepZero"]), 1)

        # 2. Persistent RETRY_SCHEDULED survives Redis flush and promotes via supervisor sweep.
        r_retry, _ = self.store.create_run(owner_id=self.alice["owner_id"], prompt="Add task RetryMe", max_attempts=3)
        c = self.store.claim_run_lease(self.alice["owner_id"], r_retry["id"], "w-r", lease_seconds=30)
        st = self.store.schedule_retry_tx(self.alice["owner_id"], r_retry["id"], "rate limited", lease_token=c["lease_token"], delay_seconds=0)
        self.assertEqual(st, "RETRY_SCHEDULED")
        _guard_cloud_targets()
        with Redis.from_url(REDIS_URL) as r:
            r.flushdb()
        sweep_r = self.store.run_recovery_sweep(now=int(time.time()) + 5)
        self.assertGreaterEqual(sweep_r["due_retries"], 1)
        self.assertEqual(self.store.get_run_bundle(self.alice["owner_id"], r_retry["id"])["run"]["status"], "QUEUED")

        # 3. Deadline expiry transitions to TIMED_OUT; active-lease cancel sets CANCELLATION_REQUESTED.
        r_dl, _ = self.store.create_run(owner_id=self.alice["owner_id"], prompt="Add task Slow", deadline_seconds=1)
        with self.store.engine.begin() as conn:
            conn.execute(text("UPDATE agent_runs SET deadline_at = 1 WHERE id = :rid"), {"rid": r_dl["id"]})
        self.assertGreaterEqual(self.store.run_recovery_sweep(now=int(time.time()))["timed_out_runs"], 1)
        self.assertEqual(self.store.get_run_bundle(self.alice["owner_id"], r_dl["id"])["run"]["status"], "TIMED_OUT")

        r_cancel, _ = self.store.create_run(owner_id=self.alice["owner_id"], prompt="Add task ActiveCancel")
        self.store.claim_run_lease(self.alice["owner_id"], r_cancel["id"], "w-live", lease_seconds=60)
        self.store.cancel_run_tx(self.alice["owner_id"], r_cancel["id"])
        self.assertEqual(self.store.get_run_bundle(self.alice["owner_id"], r_cancel["id"])["run"]["status"], "CANCELLATION_REQUESTED")
        # open_approval_tx must preserve CANCELLATION_REQUESTED rather than flipping it to FAILED.
        sid_c = str(uuid.uuid4())
        with self.store.engine.begin() as conn:
            conn.execute(text("""INSERT INTO agent_steps(id, run_id, owner_id, step_index, tool_name, args_json, risk_level, policy, policy_reason, status, approval_binding, untrusted_source, created_at, updated_at)
                                 VALUES (:sid, :rid, :oid, 0, 'complete_task', CAST(:args AS jsonb), 'LOCAL_WRITE', 'ASK', 'test', 'PLANNED', 'b', false, 1, 1)"""),
                         {"sid": sid_c, "rid": r_cancel["id"], "oid": self.alice["owner_id"], "args": '{"task_id":999}'})
        self.assertFalse(self.store.open_approval_tx(
            self.alice["owner_id"], r_cancel["id"],
            {"id": sid_c, "step_index": 0, "tool_name": "complete_task"}, {"task_id": 999},
        ))
        self.assertEqual(self.store.get_run_bundle(self.alice["owner_id"], r_cancel["id"])["run"]["status"], "CANCELLATION_REQUESTED")

        # 4. Budget idempotency, tool limit, concurrency cap, and unknown external outcome reconciliation.
        r_bud, _ = self.store.create_run(owner_id=self.alice["owner_id"], prompt="Add task BudgetTest", budget_cap_usd=0.02)
        res_m = self.store.reserve_budget(self.alice["owner_id"], r_bud["id"], "claude-haiku-4-5", Decimal("0.01"), idempotency_key="res-1")
        self.assertEqual(res_m, self.store.reserve_budget(self.alice["owner_id"], r_bud["id"], "claude-haiku-4-5", Decimal("0.01"), idempotency_key="res-1"))
        self.store.settle_budget(self.alice["owner_id"], r_bud["id"], "claude-haiku-4-5", res_m, Decimal("0.004"), 100, 20, idempotency_key="set-1")
        self.store.settle_budget(self.alice["owner_id"], r_bud["id"], "claude-haiku-4-5", res_m, Decimal("0.004"), 100, 20, idempotency_key="set-1")
        self.assertAlmostEqual(self.store.get_run_bundle(self.alice["owner_id"], r_bud["id"])["run"]["settled_usd"], 0.004, places=6)

        mock_ext = _MockExternalLedger()
        mock_ext.mode = "timeout_after_write"
        eng_ext = AgentEngine(self.store, external_dispatcher=mock_ext.dispatch)
        b_ext = eng_ext.submit_and_run(owner_id=self.alice["owner_id"], prompt="notify hooks.example.test: deploy done")
        self.assertEqual(b_ext["run"]["status"], "AWAITING_APPROVAL")
        tok = b_ext["approvals"][0]["token"]
        b_rec = eng_ext.decide_approval(self.alice["owner_id"], b_ext["run"]["id"], tok, "APPROVED")
        self.assertEqual(b_rec["run"]["status"], "RECONCILING")
        # Manual retry MUST be blocked while external outcome is UNKNOWN_OUTCOME.
        with self.assertRaises(AgentStoreError) as ctx_r:
            self.store.retry_run_tx(self.alice["owner_id"], b_ext["run"]["id"])
        self.assertEqual(ctx_r.exception.status_code, 409)
        intent = b_rec["provider_intents"][0]
        self.assertEqual(len(mock_ext.calls), 1)
        b_done = eng_ext.reconcile_intent(
            self.alice["owner_id"], b_ext["run"]["id"], intent["id"], True,
            provider_ref=mock_ext.ledger[intent["provider_idempotency_key"]]["ref"],
        )
        self.assertEqual(b_done["run"]["status"], "VERIFIED")
        self.assertEqual(len(mock_ext.calls), 1)  # NO blind retry!

    def test_06_malformed_queue_message_and_supervisor_cli_once(self):
        with self.assertRaises(ValueError):
            agent_tasks.execute_agent_run_impl("not-a-uuid", self.alice["owner_id"])
        with self.assertRaises(ValueError):
            agent_tasks.dispatch_agent_run_celery("not-a-uuid", self.alice["owner_id"])

        summary = supervisor.run_once(self.store, worker_id="sup-test-1")
        self.assertIn("reclaimed_leases", summary)
        self.assertTrue(any(h["worker_id"] == "sup-test-1" and h["kind"] == "supervisor" and h["alive"] for h in self.store.list_worker_heartbeats()))

    def test_07_coderabbit_phase42b_regressions(self):
        from concurrent.futures import ThreadPoolExecutor
        from unittest.mock import patch

        # [2] agent_app fails closed on missing or non-PostgreSQL DATABASE_URL.
        for bad_url in ("", "sqlite:///tmp/bad.db"):
            with patch.dict(os.environ, {"DATABASE_URL": bad_url}):
                with self.assertRaises(agent_tasks.CloudAgentBackendUnavailableError):
                    with TestClient(agent_app.app):
                        pass

        # [4] reset_worker_store_after_fork clears lock without deadlocking when old lock is held.
        old_lock = agent_tasks._WORKER_STORE_LOCK
        old_lock.acquire()
        try:
            agent_tasks.reset_worker_store_after_fork()
            self.assertIsNot(agent_tasks._WORKER_STORE_LOCK, old_lock)
            self.assertTrue(agent_tasks._WORKER_STORE_LOCK.acquire(blocking=False))
            agent_tasks._WORKER_STORE_LOCK.release()
        finally:
            old_lock.release()

        # [5] & [6] health requires both 'agent' queue consumption and an online supervisor.
        self.store.record_worker_heartbeat("disp-h1", "dispatcher", status="ONLINE")
        self.store.record_worker_heartbeat(
            "cel-no-q", "celery", status="ONLINE",
            registered_tasks=["branchvoice.agent.execute_run"],
            metadata={"queues": ["celery"]},
        )
        self.store.record_worker_heartbeat("sup-h1", "supervisor", status="ONLINE")
        h1 = health.probe_cloud_dependencies()
        self.assertFalse(h1["execution_ready"])
        self.assertIn("worker_not_consuming_agent_queue", h1["reasons"])
        self.store.record_worker_heartbeat(
            "cel-with-q", "celery", status="ONLINE",
            registered_tasks=["branchvoice.agent.execute_run"],
            metadata={"queues": ["celery", "agent"]},
        )
        with self.store.engine.begin() as conn:
            conn.execute(text("DELETE FROM worker_heartbeats WHERE kind = 'supervisor'"))
        h2 = health.probe_cloud_dependencies()
        self.assertFalse(h2["execution_ready"])
        self.assertIn("no_online_supervisor", h2["reasons"])

        # [7] Concurrent admission cap serialized by owner row lock.
        with patch.dict(os.environ, {"BRANCHVOICE_MAX_CONCURRENT_RUNS_PER_OWNER": "2"}):
            def _try_submit(idx: int) -> str:
                try:
                    self.store.create_run(owner_id=self.bob["owner_id"], prompt=f"Add task Cap {idx}")
                    return "ok"
                except AgentStoreError as exc:
                    return str(exc.status_code)

            with ThreadPoolExecutor(max_workers=5) as ex:
                outcomes = sorted(ex.map(_try_submit, range(5)))
            self.assertEqual(outcomes, ["429", "429", "429", "ok", "ok"])

        # [8] Idempotency hash includes deadline_seconds and max_attempts.
        r_idem, _ = self.store.create_run(
            owner_id=self.alice["owner_id"], prompt="Add task Idem",
            idempotency_key="idem-dl-1", deadline_seconds=30, max_attempts=2,
        )
        self.assertEqual(r_idem["max_attempts"], 2)
        with self.assertRaises(AgentStoreError) as ctx_id:
            self.store.create_run(
                owner_id=self.alice["owner_id"], prompt="Add task Idem",
                idempotency_key="idem-dl-1", deadline_seconds=120, max_attempts=5,
            )
        self.assertEqual(ctx_id.exception.status_code, 409)

        # [9] Deadline sweep expires pending approvals & decide_approval_tx rejects TIMED_OUT runs.
        t1 = self.store.create_task(self.alice["owner_id"], "Late task")
        eng = AgentEngine(self.store)
        b_dl = eng.submit_and_run(
            owner_id=self.alice["owner_id"], prompt=f"Complete task #{t1['id']}", deadline_seconds=60
        )
        tok_dl = b_dl["approvals"][0]["token"]
        with self.store.engine.begin() as conn:
            conn.execute(text("UPDATE agent_runs SET deadline_at = 1 WHERE id = :rid"), {"rid": b_dl["run"]["id"]})
        self.assertGreaterEqual(self.store.run_recovery_sweep(now=int(time.time()))["timed_out_runs"], 1)
        after_dl = self.store.get_run_bundle(self.alice["owner_id"], b_dl["run"]["id"])
        self.assertEqual(after_dl["run"]["status"], "TIMED_OUT")
        self.assertEqual(after_dl["approvals"][0]["decision"], "EXPIRED")
        with self.assertRaises(AgentStoreError) as ctx_dl:
            self.store.decide_approval_tx(self.alice["owner_id"], b_dl["run"]["id"], tok_dl, "APPROVED")
        self.assertEqual(ctx_dl.exception.status_code, 409)

        # [13] resume_run_tx(enqueue_continuation=True) transitions PAUSED -> QUEUED.
        r_pause, _ = self.store.create_run(owner_id=self.alice["owner_id"], prompt="Add task PauseQ")
        self.store.pause_run_tx(self.alice["owner_id"], r_pause["id"])
        self.store.resume_run_tx(self.alice["owner_id"], r_pause["id"], enqueue_continuation=True)
        self.assertEqual(self.store.get_run_bundle(self.alice["owner_id"], r_pause["id"])["run"]["status"], "QUEUED")

        # [14] retry_run_tx clears expired deadline (or applies replacement deadline_seconds).
        r_tmo, _ = self.store.create_run(owner_id=self.alice["owner_id"], prompt="Add task RetryTmo", deadline_seconds=5)
        with self.store.engine.begin() as conn:
            conn.execute(text("UPDATE agent_runs SET status = 'TIMED_OUT', deadline_at = 1 WHERE id = :rid"), {"rid": r_tmo["id"]})
        retried = self.store.retry_run_tx(self.alice["owner_id"], r_tmo["id"])
        self.assertEqual(retried["status"], "QUEUED")
        self.assertIsNone(retried["deadline_at"])

        # [15] reclaim_expired_leases moves exhausted outbox claim (attempts >= max_attempts) to FAILED.
        r_ob, _ = self.store.create_run(owner_id=self.alice["owner_id"], prompt="Add task OutboxDead")
        with self.store.engine.begin() as conn:
            conn.execute(
                text("UPDATE agent_outbox SET status = 'CLAIMED', attempts = max_attempts, lease_expires_at = 1 WHERE run_id = :rid"),
                {"rid": r_ob["id"]},
            )
        self.store.reclaim_expired_leases(now=int(time.time()))
        self.assertEqual(len(self.store.list_failed_outbox(owner_id=self.alice["owner_id"])), 1)

        # [18] retry_run_tx refuses runs with FAILED external provider_intents.
        r_ext, _ = self.store.create_run(owner_id=self.alice["owner_id"], prompt="notify ops: fail")
        sid_ext = str(uuid.uuid4())
        with self.store.engine.begin() as conn:
            conn.execute(text("UPDATE agent_runs SET status = 'FAILED' WHERE id = :rid"), {"rid": r_ext["id"]})
            conn.execute(text("""INSERT INTO agent_steps(id, run_id, owner_id, step_index, tool_name, risk_level, policy, status, created_at, updated_at)
                                 VALUES (:sid, :rid, :oid, 0, 'notify_external_webhook', 'EXTERNAL_WRITE', 'ASK', 'FAILED', 1, 1)"""),
                         {"sid": sid_ext, "rid": r_ext["id"], "oid": self.alice["owner_id"]})
            conn.execute(text("""INSERT INTO provider_intents(id, run_id, step_id, owner_id, provider_idempotency_key, destination, payload_json, status, created_at, updated_at)
                                 VALUES (:id, :rid, :sid, :oid, 'wh-fail-ret', 'ops', '{}'::jsonb, 'FAILED', 1, 1)"""),
                         {"id": str(uuid.uuid4()), "rid": r_ext["id"], "sid": sid_ext, "oid": self.alice["owner_id"]})
        with self.assertRaises(AgentStoreError) as ctx_ext:
            self.store.retry_run_tx(self.alice["owner_id"], r_ext["id"])
        self.assertEqual(ctx_ext.exception.status_code, 409)

        # [19] reclaim_expired_leases finalizes expired CANCELLATION_REQUESTED run to CANCELLED.
        r_cx, _ = self.store.create_run(owner_id=self.alice["owner_id"], prompt="Add task CxLease")
        self.store.claim_run_lease(self.alice["owner_id"], r_cx["id"], "w-cx", lease_seconds=5)
        self.store.cancel_run_tx(self.alice["owner_id"], r_cx["id"])
        self.assertEqual(self.store.get_run_bundle(self.alice["owner_id"], r_cx["id"])["run"]["status"], "CANCELLATION_REQUESTED")
        with self.store.engine.begin() as conn:
            conn.execute(text("UPDATE agent_runs SET lease_expires_at = 1 WHERE id = :rid"), {"rid": r_cx["id"]})
        self.store.reclaim_expired_leases(now=int(time.time()))
        self.assertEqual(self.store.get_run_bundle(self.alice["owner_id"], r_cx["id"])["run"]["status"], "CANCELLED")

        # [1] Attempt-scoped budget keys allow fresh reservation + release on retry after planning error.
        r_plan, _ = self.store.create_run(owner_id=self.alice["owner_id"], prompt="Add task RetryPlan", router_mode="claude", budget_cap_usd=0.10)
        res1 = self.store.reserve_budget(self.alice["owner_id"], r_plan["id"], "claude-haiku-4-5", Decimal("0.01"), idempotency_key=f"plan-reserve:{r_plan['id']}:1-1")
        self.store.release_budget(self.alice["owner_id"], r_plan["id"], "claude-haiku-4-5", res1, idempotency_key=f"plan-release:{r_plan['id']}:1-1")
        res2 = self.store.reserve_budget(self.alice["owner_id"], r_plan["id"], "claude-haiku-4-5", Decimal("0.02"), idempotency_key=f"plan-reserve:{r_plan['id']}:2-2")
        self.assertEqual(res2, 20000)
        self.store.settle_budget(self.alice["owner_id"], r_plan["id"], "claude-haiku-4-5", res2, Decimal("0.005"), 50, 10, idempotency_key=f"plan-settle:{r_plan['id']}:2-2")
        self.assertAlmostEqual(self.store.get_run_bundle(self.alice["owner_id"], r_plan["id"])["run"]["settled_usd"], 0.005, places=6)
