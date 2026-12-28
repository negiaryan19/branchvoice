import json
import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import anthropic
import httpx2 as httpx
from fastapi.testclient import TestClient

from backend import storage, task_agent
from backend.main import app
from fixtures.task_eval import seed, snapshot, run


class TaskSuite(unittest.TestCase):
    def setUp(self):
        path = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(storage, "DATA", Path(path)))
        self.enterContext(patch.dict(os.environ, BRANCHVOICE_TASK_MODE="rules"))
        self.client = self.enterContext(TestClient(app, base_url="http://127.0.0.1:8000"))
        seed()
        self.before = snapshot()

    def command(self, text, **kwargs):
        return self.client.post("/api/tasks/command", json={"text": text, **kwargs})

    def pending(self):
        return self.command("Task 1 complete karo", source="voice").json()["pending"]["token"]

    def decide(self, token, decision="confirm"):
        return self.client.post("/api/tasks/decision", json=dict(token=token, decision=decision))

    def test_cases(self):
        self.assertTrue(run())

    def test_ambiguous_or_missing(self):
        self.command("Add Read notes")
        for text in ["Complete Read notes", "Complete task 3", "Complete task 79"]:
            self.assertEqual(self.command(text).status_code, 409)
        self.assertEqual(self.command("delete everything").status_code, 422)

    def test_approval_cannot_be_supplied_by_text_or_extra_field(self):
        self.assertEqual(self.command("yes").status_code, 422)
        self.assertEqual(self.command("complete task 1", approved=True).status_code, 422)
        self.assertEqual(self.decide("x" * 43).status_code, 409)
        self.assertEqual(snapshot(), self.before)

    def test_cancellation_consumes_approval(self):
        token = self.pending()
        self.assertTrue(self.decide(token, "cancel").json()["cancelled"])
        self.assertEqual(self.decide(token).status_code, 409)
        self.assertEqual(snapshot(), self.before)

    def test_stale_and_expired(self):
        token = self.pending()
        with storage.connect() as db:
            db.execute("UPDATE task_approvals SET expires=0")
        self.assertEqual(self.decide(token).status_code, 409)
        token = self.pending()
        with storage.connect() as db:
            db.execute("UPDATE tasks SET title='Changed' WHERE id=1")
        self.assertEqual(self.decide(token).status_code, 409)
        self.assertEqual(snapshot()[0]["status"], "open")

    def test_restart_revokes_pending(self):
        from backend.tasks import initialize_tasks
        token = self.pending()
        initialize_tasks()
        self.assertEqual(self.decide(token).status_code, 409)
        self.assertEqual(snapshot(), self.before)

    def test_racing_approvals(self):
        token, other = self.pending(), self.pending()
        with ThreadPoolExecutor(max_workers=3) as pool:
            responses = list(pool.map(self.decide, [token, token, other]))
        self.assertEqual(sorted(r.status_code for r in responses), [200, 409, 409])
        receipts = self.client.get("/api/tasks").json()["receipts"]
        self.assertEqual(len(receipts), 1)
        self.assertEqual(receipts[0]["source"], "voice")
        self.assertEqual(receipts[0]["result"], snapshot()[0])

    def test_verification_mismatch_rolls_back(self):
        token = self.pending()
        with storage.connect() as db:
            db.execute("""CREATE TRIGGER corrupt AFTER UPDATE OF status ON tasks
                          BEGIN UPDATE tasks SET title='Changed' WHERE id=NEW.id; END""")
        self.assertEqual(self.decide(token).status_code, 409)
        self.assertEqual(snapshot(), self.before)
        self.assertEqual(self.client.get("/api/tasks").json()["receipts"], [])

    def test_invalid_model_output_cannot_write(self):
        with patch.dict(os.environ, BRANCHVOICE_TASK_MODE="claude"):
            for call in [None, ("approve", {}), ("complete_task", {"task_id": 1, "approved": True}),
                         ("complete_task", {"task_id": True}), ("complete_task", {}),
                         ("complete_task", {"task_id": 1, "title": "Other"})]:
                with patch.object(task_agent, "claude", return_value=call):
                    self.assertEqual(self.command("Complete task 1").status_code, 422)
        self.assertEqual(snapshot(), self.before)

    def test_offline_fallback_disabled_on_missing_key(self):
        with patch.dict(os.environ, BRANCHVOICE_TASK_MODE="claude", ANTHROPIC_API_KEY=""):
            self.assertEqual(self.command("Add milk").status_code, 503)
        self.assertEqual(snapshot(), self.before)

    def test_real_sdk_with_simulated_provider(self):
        sdk = anthropic.Anthropic
        call = dict(type="tool_use", id="tool_1", name="complete_task", input={"task_id": 1})
        def respond(request):
            body = json.loads(request.content)
            self.assertEqual([t["name"] for t in body["tools"]],
                             ["create_task", "list_tasks", "complete_task"])
            self.assertTrue(body["tool_choice"]["disable_parallel_tool_use"])
            self.assertEqual(body["messages"], [{"role": "user", "content": prompt}])
            return httpx.Response(200, json=dict(
                id="msg_test", type="message", role="assistant", model=body["model"],
                content=blocks, stop_reason=stop, stop_sequence=None,
                usage=dict(input_tokens=42, output_tokens=16)))

        def factory(**kwargs):
            return sdk(http_client=httpx.Client(transport=httpx.MockTransport(respond)), **kwargs)

        with patch.dict(os.environ, BRANCHVOICE_TASK_MODE="claude", ANTHROPIC_API_KEY="test-only"), \
                patch.object(anthropic, "Anthropic", factory):
            prompt = "Task 1 complete karo"
            for blocks, stop in [([dict(type="text", text="Done!")], "end_turn"),
                                 ([call, call], "tool_use"), ([call], "max_tokens")]:
                self.assertEqual(self.command("Task 1 complete karo").status_code, 422)
            blocks, stop = [call], "tool_use"
            token = self.pending()
            self.assertEqual(snapshot(), self.before)
            self.assertEqual(self.decide(token).status_code, 200)

            prompt = "Add milk"
            blocks = [dict(type="tool_use", id="tool_2", name="create_task", input={"title": "milk"})]
            created = self.command(prompt).json()["receipt"]
            self.assertEqual(created["result"], snapshot()[-1])
            prompt = "Show pending tasks"
            blocks = [dict(type="tool_use", id="tool_3", name="list_tasks", input={"status": "open"})]
            listed = self.command(prompt).json()["receipt"]["result"]
            self.assertEqual([t["title"] for t in listed["tasks"]], ["Gym", "milk"])
