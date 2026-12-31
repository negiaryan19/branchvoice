"""Regression tests for handoff origin hardening, idempotency, disambiguation, and eval API."""
from concurrent.futures import ThreadPoolExecutor
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend import storage, task_agent, task_eval_api, tasks
from backend.main import app
from fixtures.task_eval import seed, snapshot


class HandoffAndPhase3Tests(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(storage, "DATA", Path(tmp)))
        self.enterContext(patch.dict(os.environ, BRANCHVOICE_TASK_MODE="rules", clear=False))
        os.environ.pop("BRANCHVOICE_DEV_ORIGINS", None)
        self.client = self.enterContext(TestClient(app, base_url="http://127.0.0.1:8001"))
        seed()

    def test_origin_hardening_rejects_port_8000_on_8001_and_allows_own_origin(self):
        allowed = self.client.post(
            "/api/tasks/command",
            json={"text": "List my tasks"},
            headers={"Origin": "http://127.0.0.1:8001", "Content-Type": "application/json ; charset=utf-8"},
        )
        self.assertEqual(allowed.status_code, 200)

        vite_proxy = self.client.post(
            "/api/tasks/command",
            json={"text": "List my tasks"},
            headers={"Origin": "http://127.0.0.1:5173"},
        )
        self.assertEqual(vite_proxy.status_code, 200)

        for bad_origin in (
            "http://127.0.0.1:8000",
            "http://localhost:8000",
            "http://127.0.0.1:9999",
            "https://evil.example",
        ):
            with self.subTest(origin=bad_origin):
                resp = self.client.post(
                    "/api/tasks/command",
                    json={"text": "List my tasks"},
                    headers={"Origin": bad_origin},
                )
                self.assertEqual(resp.status_code, 403)

        cross_site = self.client.post(
            "/api/tasks/command",
            json={"text": "List my tasks"},
            headers={"Sec-Fetch-Site": "cross-site"},
        )
        self.assertEqual(cross_site.status_code, 403)

        bad_host = self.client.get("/api/tasks", headers={"Host": "evil.example:8001"})
        self.assertEqual(bad_host.status_code, 403)

        bad_ct = self.client.post(
            "/api/tasks/command",
            content='{"text":"List my tasks"}',
            headers={"Content-Type": "text/plain"},
        )
        self.assertEqual(bad_ct.status_code, 415)

    def test_custom_dev_origins_ignores_external_hosts(self):
        with patch.dict(
            os.environ,
            {"BRANCHVOICE_DEV_ORIGINS": "http://127.0.0.1:5199,https://evil.example,http://evil.example:5173"},
        ):
            ok = self.client.post(
                "/api/tasks/command",
                json={"text": "List my tasks"},
                headers={"Origin": "http://127.0.0.1:5199"},
            )
            blocked = self.client.post(
                "/api/tasks/command",
                json={"text": "List my tasks"},
                headers={"Origin": "http://evil.example:5173"},
            )
        self.assertEqual(ok.status_code, 200)
        self.assertEqual(blocked.status_code, 403)

    def test_idempotent_retry_replays_without_duplicate_task(self):
        before_count = len(snapshot())
        first = self.client.post(
            "/api/tasks/command",
            json={"text": "Add task Renew passport", "request_id": "req-retry-001"},
        )
        second = self.client.post(
            "/api/tasks/command",
            json={"text": "Add task Renew passport", "request_id": "req-retry-001"},
        )
        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 200)
        self.assertEqual(first.json(), second.json())
        self.assertEqual(second.headers.get("X-BranchVoice-Idempotent-Replay"), "1")
        self.assertEqual(len(snapshot()), before_count + 1)

        changed_payload = self.client.post(
            "/api/tasks/command",
            json={"text": "Add task Different title", "request_id": "req-retry-001"},
        )
        self.assertEqual(changed_payload.status_code, 409)

        separate_create = self.client.post(
            "/api/tasks/command",
            json={"text": "Add task Renew passport", "request_id": "req-retry-002"},
        )
        self.assertEqual(separate_create.status_code, 200)
        self.assertEqual(len(snapshot()), before_count + 2)

    def test_concurrent_duplicate_request_invokes_model_once(self):
        entered = threading.Event()
        release = threading.Event()
        calls = 0

        def slow_router(_text):
            nonlocal calls
            calls += 1
            entered.set()
            release.wait(timeout=3)
            return task_agent.Create(title="Once only")

        with patch.object(task_agent, "propose", side_effect=slow_router):
            with ThreadPoolExecutor(max_workers=2) as pool:
                f1 = pool.submit(
                    self.client.post,
                    "/api/tasks/command",
                    json={"text": "Add Once only", "request_id": "req-race-001"},
                )
                self.assertTrue(entered.wait(timeout=2))
                f2 = pool.submit(
                    self.client.post,
                    "/api/tasks/command",
                    json={"text": "Add Once only", "request_id": "req-race-001"},
                )
                r2 = f2.result(timeout=3)
                release.set()
                r1 = f1.result(timeout=3)

        self.assertEqual(calls, 1)
        self.assertEqual(r1.status_code, 200)
        self.assertEqual(r2.status_code, 409)
        self.assertEqual([t["title"] for t in snapshot()].count("Once only"), 1)

    def test_abandoned_request_marked_on_restart(self):
        with storage.connect() as db:
            db.execute(
                """INSERT INTO task_requests(request_id, payload_hash, status, created_at, updated_at)
                   VALUES('req-crash-001', 'abc', 'pending', 1, 1)"""
            )
        tasks.initialize_tasks()
        with storage.connect() as db:
            row = db.execute(
                "SELECT status FROM task_requests WHERE request_id='req-crash-001'"
            ).fetchone()
        self.assertEqual(row["status"], "abandoned")

    def test_duplicate_title_returns_selectable_choices(self):
        self.client.post("/api/tasks/command", json={"text": "Add task Read notes"})
        resp = self.client.post("/api/tasks/command", json={"text": "Complete Read notes"})
        self.assertEqual(resp.status_code, 409)
        body = resp.json()
        self.assertEqual(len(body["choices"]), 2)
        self.assertEqual([c["id"] for c in body["choices"]], [1, 4])

    def test_eval_api_isolated_and_live_gated(self):
        real_before = snapshot()
        cases = self.client.get("/api/eval/cases").json()["cases"]
        self.assertEqual(len(cases), 100)
        existing = self.client.get("/api/eval/cases?suite=existing_70").json()["cases"]
        self.assertEqual(len(existing), 70)
        frozen = self.client.get("/api/eval/cases?suite=frozen_40").json()["cases"]
        self.assertEqual(len(frozen), 40)

        denied = self.client.post(
            "/api/eval/run-suite",
            json={"suite": "original", "mode": "claude", "allow_live": False, "max_calls": 1},
        )
        self.assertEqual(denied.status_code, 403)

        res = self.client.post("/api/eval/run-suite", json={"suite": "original", "mode": "rules"})
        self.assertEqual(res.status_code, 200)
        summary = res.json()["summary"]
        self.assertEqual(summary["passed"], 20)
        self.assertEqual(summary["total"], 20)
        self.assertEqual(summary["unapproved_completions"], 0)
        self.assertEqual(summary["wrong_targets"], 0)
        self.assertEqual(snapshot(), real_before)

    def test_wer_normalization_and_receipt_search(self):
        self.assertEqual(task_eval_api.word_error_rate("Complete task #1!", "complete task #1"), 0.0)
        self.assertEqual(task_eval_api.word_error_rate("Add task Buy milk", "Add task Bye milk"), 0.25)

        self.client.post("/api/tasks/command", json={"text": "Add task Dentist visit", "source": "voice"})
        self.client.post("/api/tasks/command", json={"text": "Add task Buy apples", "source": "text"})
        voice_only = self.client.get("/api/tasks/receipts?source=voice").json()["receipts"]
        self.assertEqual(len(voice_only), 1)
        self.assertEqual(voice_only[0]["result"]["title"], "Dentist visit")
        query_hit = self.client.get("/api/tasks/receipts?q=apples").json()["receipts"]
        self.assertEqual(len(query_hit), 1)

    def test_pending_approvals_visible_and_lite_route_serves_html(self):
        self.client.post("/api/tasks/command", json={"text": "Task 1 complete karo", "source": "voice"})
        data = self.client.get("/api/tasks").json()
        self.assertEqual(len(data["pending"]), 1)
        self.assertEqual(data["pending"][0]["task"]["id"], 1)
        self.assertNotIn("ANTHROPIC_API_KEY", str(data["config"]))
        self.assertIn("text/html", self.client.get("/tasks/lite").headers.get("content-type", ""))
