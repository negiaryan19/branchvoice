"""Unit tests for the trusted host worker loop."""
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from backend.cloud import native_worker


def test_workspace_roots_require_existing_absolute_directories(tmp_path):
    assert native_worker.workspace_roots(str(tmp_path)) == (tmp_path.resolve(),)
    with pytest.raises(ValueError):
        native_worker.workspace_roots("")
    with pytest.raises(ValueError):
        native_worker.workspace_roots("relative/path")
    with pytest.raises(ValueError):
        native_worker.workspace_roots(".")


def test_run_once_is_idle_without_a_receipt(monkeypatch, tmp_path):
    monkeypatch.setattr(native_worker, "claim_next_execution", lambda: None)
    assert native_worker.run_once((tmp_path,)) is None


def test_run_once_executes_claim_with_roots_and_notifies(monkeypatch, tmp_path):
    receipt = {"job_id": "job-1", "status": "RUNNING"}
    monkeypatch.setattr(native_worker, "claim_next_execution", lambda: receipt)
    execute = MagicMock(return_value={"status": "COMPLETED"})
    monkeypatch.setattr(native_worker, "execute_claimed_receipt", execute)
    notify = MagicMock()

    result = native_worker.run_once((tmp_path,), notify)

    assert result == {"status": "COMPLETED"}
    execute.assert_called_once_with(receipt, (tmp_path,))
    notify.publish.assert_called_once_with("job:job-1", "COMPLETED")
