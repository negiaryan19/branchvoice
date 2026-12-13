"""Tests for fixed local tools and dry-run file organization."""
import tempfile
from dataclasses import replace
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from backend.local_tools import (
    LocalToolError,
    apply_organization_plan,
    check_ports,
    open_app,
    plan_organize_files,
    preview_sandbox_check,
    run_sandbox_check,
)


class LocalToolTests(unittest.TestCase):
    @patch("backend.local_tools.shutil.which", return_value="/usr/bin/open")
    @patch("backend.local_tools.subprocess.run")
    def test_open_app_uses_fixed_argv_and_sanitized_environment(self, run, _which):
        run.return_value = MagicMock(returncode=0, stdout="", stderr="")
        open_app("Visual Studio Code")
        args, kwargs = run.call_args
        self.assertEqual(args[0], ["/usr/bin/open", "-a", "Visual Studio Code"])
        self.assertNotIn("HOME", kwargs["env"])
        self.assertNotIn("GROQ_API_KEY", kwargs["env"])
        self.assertFalse(kwargs["check"])

    @patch("backend.local_tools.shutil.which", return_value="/usr/sbin/lsof")
    @patch("backend.local_tools.subprocess.run")
    def test_check_ports_has_no_user_controlled_arguments(self, run, _which):
        run.return_value = MagicMock(returncode=0, stdout="node 123 TCP *:5174", stderr="")
        result = check_ports()
        self.assertEqual(run.call_args.args[0], ["/usr/sbin/lsof", "-nP", "-iTCP", "-sTCP:LISTEN"])
        self.assertIn("5174", result["output"])

    def test_organization_requires_preview_and_exact_approval(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "notes.txt"
            source.write_text("hello")
            (root / "docs").mkdir()
            plan = plan_organize_files(str(root), [{
                "kind": "move", "source": "notes.txt", "destination": "docs/notes.txt"
            }])
            self.assertTrue(source.exists(), "dry-run must not mutate files")
            with self.assertRaises(LocalToolError):
                apply_organization_plan(plan, "0" * 64)
            result = apply_organization_plan(plan, plan.plan_id)
            self.assertEqual(result["status"], "applied")
            self.assertFalse(source.exists())
            self.assertEqual((root / "docs/notes.txt").read_text(), "hello")

    def test_stale_source_invalidates_plan(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "notes.txt"
            source.write_text("before")
            plan = plan_organize_files(str(root), [{"kind": "trash", "source": "notes.txt"}])
            source.write_text("after")
            with self.assertRaisesRegex(LocalToolError, "changed"):
                apply_organization_plan(plan, plan.plan_id)

    def test_modified_plan_cannot_reuse_approved_plan_id(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "notes.txt").write_text("hello")
            (root / "docs").mkdir()
            plan = plan_organize_files(str(root), [{
                "kind": "move", "source": "notes.txt", "destination": "docs/notes.txt"
            }])
            changed_operation = replace(plan.operations[0], destination=str(root / "other.txt"))
            forged = replace(plan, operations=(changed_operation,))
            with self.assertRaisesRegex(LocalToolError, "does not match"):
                apply_organization_plan(forged, plan.plan_id)
            self.assertTrue((root / "notes.txt").exists())

    @patch("backend.local_tools.os.link")
    def test_failed_link_does_not_delete_destination_owned_by_another_process(self, link):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "notes.txt"
            source.write_text("source")
            (root / "docs").mkdir()
            destination = root / "docs/notes.txt"
            plan = plan_organize_files(str(root), [{
                "kind": "move", "source": "notes.txt", "destination": "docs/notes.txt"
            }])
            def race(*_args, **_kwargs):
                destination.write_text("other")
                raise FileExistsError
            link.side_effect = race
            with self.assertRaises(LocalToolError):
                apply_organization_plan(plan, plan.plan_id)
            self.assertEqual(destination.read_text(), "other")
            self.assertTrue(source.exists())

    def test_organization_rejects_symbolic_link_sources(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "actual.txt").write_text("secret")
            (root / "link.txt").symlink_to("actual.txt")
            with self.assertRaisesRegex(LocalToolError, "symbolic links"):
                plan_organize_files(str(root), [{"kind": "trash", "source": "link.txt"}])

    @patch("backend.local_tools.checks.preview")
    @patch("backend.local_tools.Repository")
    def test_sandbox_preview_delegates_to_existing_runner(self, repository, preview):
        repository.return_value = object()
        preview.return_value = {"id": "a" * 32, "status": "awaiting_approval"}
        self.assertEqual(preview_sandbox_check("/repo")["status"], "awaiting_approval")
        preview.assert_called_once_with(repository.return_value)

    @patch("backend.local_tools.checks.approve")
    def test_sandbox_run_rejects_invalid_ids_and_delegates_valid_ids(self, approve):
        with self.assertRaises(LocalToolError):
            run_sandbox_check("not-an-id")
        approve.return_value = {"status": "completed"}
        self.assertEqual(run_sandbox_check("a" * 32)["status"], "completed")
        approve.assert_called_once_with("a" * 32)


if __name__ == "__main__":
    unittest.main()
