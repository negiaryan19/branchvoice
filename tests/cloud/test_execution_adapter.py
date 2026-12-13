"""Unit tests for the adapter from cloud receipts to the existing local runner."""
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch
from uuid import uuid4

from backend.cloud.execution import execute_claimed_receipt


class ExecutionAdapterTests(unittest.TestCase):
    def receipt(self):
        return {
            "job_id": uuid4(), "receipt_id": uuid4(), "repo": "/repo",
            "branch": "main", "commit_sha": "a" * 40,
            "command": "pytest tests/backend -q",
        }

    @patch("backend.cloud.execution.finish_execution")
    @patch("backend.cloud.execution.Repository")
    def test_head_mismatch_aborts_before_runner(self, repository, finish):
        repository.return_value.identity.return_value = {
            "commit": "b" * 40, "branch": "main", "dirty": False
        }
        finish.return_value = {"status": "STALE"}
        result = execute_claimed_receipt(self.receipt())
        self.assertEqual(result["status"], "STALE")
        self.assertEqual(finish.call_args.args[2], "STALE")

    @patch("backend.cloud.execution.finish_execution")
    @patch("backend.cloud.execution.Repository")
    def test_workspace_escape_fails_before_repository_inspection(self, repository, finish):
        finish.return_value = {"status": "FAILED"}
        execute_claimed_receipt(self.receipt(), (Path("/trusted").resolve(),))
        repository.assert_not_called()
        self.assertIn("outside", finish.call_args.kwargs["detail"])

    @patch("backend.cloud.execution.finish_execution")
    @patch("backend.cloud.execution.checks.approve")
    @patch("backend.cloud.execution.checks.preview")
    @patch("backend.cloud.execution.saved_command")
    @patch("backend.cloud.execution.initialize")
    @patch("backend.cloud.execution.Repository")
    def test_matching_receipt_reuses_existing_runner(
        self, repository, _initialize, saved, preview, approve, finish
    ):
        receipt = self.receipt()
        repo = MagicMock()
        repo.root = "/repo"
        repo.identity.return_value = {
            "commit": receipt["commit_sha"], "branch": "main", "dirty": False
        }
        repository.return_value = repo
        saved.return_value = ["pytest", "tests/backend", "-q"]
        preview.return_value = {
            "id": "d" * 32, "commit_id": receipt["commit_sha"],
            "argv": ["pytest", "tests/backend", "-q"],
        }
        approve.return_value = {
            "id": "d" * 32, "status": "completed", "runner": "docker",
            "exit_code": 0, "stdout": "ok", "stderr": "", "detail": "",
        }
        finish.return_value = {"status": "COMPLETED"}
        result = execute_claimed_receipt(receipt)
        self.assertEqual(result["status"], "COMPLETED")
        approve.assert_called_once()
        self.assertEqual(approve.call_args.args[0], "d" * 32)
        self.assertTrue(callable(approve.call_args.kwargs["on_output"]))
        self.assertEqual(finish.call_args.args[2], "COMPLETED")


if __name__ == "__main__":
    unittest.main()
