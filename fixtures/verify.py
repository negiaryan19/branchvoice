"""Exercise the actual HTTP API against a disposable demo and SQLite database."""
import json
import os
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, Request, build_opener

ROOT = Path(__file__).resolve().parents[1]


class Workflow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.data = Path(tmp.name)
        env = {**os.environ, "BRANCHVOICE_DATA": str(cls.data)}
        cls.repo = subprocess.check_output([sys.executable, "-m", "fixtures.create_demo"], env=env, cwd=ROOT, text=True).strip()
        cls.args = {"path": cls.repo, "base": "main", "include_working": True}
        # Pass the already bound listener to uvicorn to avoid a port-selection race.
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "backend.main:app", "--fd", str(sock.fileno()),
                                 "--log-level", "warning"], cwd=ROOT, env=env, pass_fds=(sock.fileno(),))
        sock.close()
        cls.addClassCleanup(lambda: (proc.terminate(), proc.wait(timeout=10)))
        cls.url = f"http://127.0.0.1:{port}/api/"
        cls.client = build_opener(ProxyHandler({}))
        for _ in range(100):
            try:
                cls.call("info")
                break
            except URLError:
                time.sleep(.05)
        else:
            raise RuntimeError("Local backend failed to start")
        cls.template = cls.call("repository", cls.args)["demo_argv"]

    @classmethod
    def call(cls, path, body=None):
        req = Request(cls.url + path, data=None if body is None else json.dumps(body).encode(),
                      headers={"Content-Type": "application/json"})
        with cls.client.open(req, timeout=120) as response:
            return json.load(response)

    def prepare(self, scenario):
        self.call("settings", {"path": self.repo, "executable": self.template[0], "args": [*self.template[1:-1], scenario]})
        return self.call("checks/preview", {"path": self.repo})

    def run_scenario(self, scenario):
        plan = self.prepare(scenario)
        result = self.call(f"checks/{plan['id']}/approve", {})
        draft = self.call("drafts", {**self.args, "run_id": result["id"]})
        self.assertEqual(draft["run_id"], result["id"])
        self.assertEqual(self.call("checks/" + result["id"])["stderr"], result["stderr"])
        self.assertTrue(result["dirty"])
        with sqlite3.connect(self.data / "branchvoice.sqlite3") as db:
            row = db.execute("SELECT repo, branch, commit_id, argv, started_at, finished_at, exit_code, stdout, stderr FROM runs WHERE id=?",
                             (result["id"],)).fetchone()
        self.assertEqual(row[:3], (self.repo, result["branch"], result["commit_id"]))
        self.assertEqual(json.loads(row[3]), plan["argv"])
        self.assertTrue(row[4] and row[5])
        self.assertEqual(row[6:], (result["exit_code"], result["stdout"].encode(), result["stderr"].encode()))
        for i, stream in enumerate(("stdout", "stderr"), start=7):
            with self.client.open(self.url + f"checks/{result['id']}/logs/{stream}") as response:
                self.assertEqual(response.read(), row[i])
        return result, draft["markdown"]

    def test_success(self):
        run, markdown = self.run_scenario("pass")
        self.assertEqual(run["exit_code"], 0)
        self.assertIn("Command succeeded", markdown)
        self.assertIn("Ran 2 tests", markdown)

    def test_failure(self):
        run, markdown = self.run_scenario("fail")
        self.assertEqual(run["exit_code"], 1)
        self.assertIn("Command failed", markdown)
        self.assertIn("FAILED (failures=1)", markdown)
        self.assertIn("AssertionError", run["stderr"])

    def test_skipped(self):
        run, markdown = self.run_scenario("skip")
        self.assertEqual(run["exit_code"], 0)
        self.assertIn("OK (skipped=1)", markdown)
        self.assertNotIn("2 passed", markdown)

    def test_diff_only(self):
        before = subprocess.check_output(["git", "-C", self.repo, "status", "--porcelain=v1"])
        state = self.call("repository", self.args)
        self.assertEqual(state["base"], "main")
        self.assertEqual({f["path"] for f in state["files"]}, {"README.md", "forecast.json", "notes.md"})
        draft = self.call("drafts", self.args)
        self.assertIsNone(draft["run_id"])
        self.assertIn("Check not run", draft["markdown"])
        committed = self.call("repository", {**self.args, "include_working": False})
        self.assertEqual([f["path"] for f in committed["files"]], ["forecast.json"])
        after = subprocess.check_output(["git", "-C", self.repo, "status", "--porcelain=v1"])
        self.assertEqual(before, after)

    def test_clean_revision_and_unchanged_index(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "clean")
            subprocess.run(["git", "clone", "--quiet", "--local", self.repo, path], check=True)
            index = Path(path) / ".git/index"
            before = (index.read_bytes(), index.stat().st_mtime_ns)
            state = self.call("repository", {"path": path, "base": "HEAD"})
            self.assertFalse(state["dirty"])
            self.assertEqual(state["files"], [])
            result = self.call("drafts", {"path": path, "base": "HEAD"})
            self.assertIn("Check not run", result["markdown"])
            self.assertEqual((index.read_bytes(), index.stat().st_mtime_ns), before)

    def test_explicit_cancel_runs_nothing(self):
        plan = self.prepare("pass")
        self.call(f"checks/{plan['id']}/cancel", {})
        with self.assertRaises(HTTPError) as caught:
            self.call(f"checks/{plan['id']}/approve", {})
        self.assertEqual(caught.exception.code, 409)
        self.assertIsNone(self.call("checks/" + plan["id"])["started_at"])

    def test_approval_and_evidence_bind_to_exact_dirty_contents(self):
        run, _ = self.run_scenario("pass")
        pending = self.prepare("pass")
        note = Path(self.repo) / "notes.md"
        original = note.read_bytes()
        self.addCleanup(note.write_bytes, original)
        note.write_bytes(original + b"change on the same dirty commit\n")
        for route, body in [
            ("drafts", {**self.args, "run_id": run["id"]}),
            (f"checks/{pending['id']}/approve", {}),
            (f"checks/{run['id']}/approve", {}),
            ("drafts", {**self.args, "include_working": False, "run_id": run["id"]}),
        ]:
            with self.assertRaises(HTTPError) as caught:
                self.call(route, body)
            self.assertEqual(caught.exception.code, 409)

    def test_approval_invalidated_if_command_changes(self):
        plan = self.prepare("pass")
        self.prepare("fail")
        with self.assertRaises(HTTPError) as caught:
            self.call(f"checks/{plan['id']}/approve", {})
        self.assertEqual(caught.exception.code, 409)


if __name__ == "__main__":
    unittest.main(verbosity=2)
