"""Dependency-free security tests for the trusted local Sentinel gate."""
import tempfile
import unittest
from pathlib import Path

from backend.sentinel import ProposedAction, Sentinel

SHA = "a" * 40


class SentinelTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name).resolve()
        self.sentinel = Sentinel([self.root])

    def tearDown(self):
        self.temp.cleanup()

    def test_read_only_git_status_is_allowed_only_for_exact_argv(self):
        allowed = self.sentinel.evaluate(ProposedAction(
            "git_status", str(self.root), "git status --short --branch"
        ))
        self.assertEqual(allowed.policy, "ALLOW")
        for command in (
            "git status --short --branch; cat .env",
            "git status --short --branch > status.txt",
        ):
            with self.subTest(command=command):
                injected = self.sentinel.evaluate(ProposedAction(
                    "git_status", str(self.root), command
                ))
                self.assertEqual(injected.policy, "DENY")

    def test_state_change_is_ask_and_bound_to_command_target_and_sha(self):
        proposal = ProposedAction("run_docker_check", ".", "pytest -q", SHA)
        first = self.sentinel.evaluate(proposal)
        repeat = self.sentinel.evaluate(proposal)
        changed = self.sentinel.evaluate(ProposedAction(
            "run_docker_check", ".", "pytest tests/backend -q", SHA
        ))
        self.assertEqual(first.policy, "ASK")
        self.assertEqual(first.approval_binding, repeat.approval_binding)
        self.assertNotEqual(first.approval_binding, changed.approval_binding)
        self.assertEqual(first.target, str(self.root))

    def test_ask_requires_full_lowercase_commit_sha(self):
        decision = self.sentinel.evaluate(ProposedAction(
            "mcp_github_pr", str(self.root), commit_sha="ABC123"
        ))
        self.assertEqual(decision.policy, "DENY")

    def test_recursive_forced_delete_and_keychain_access_are_denied(self):
        for command in ("rm -rf build", "rm -fR build", "security dump-keychain", "printenv"):
            with self.subTest(command=command):
                decision = self.sentinel.evaluate(ProposedAction(
                    "shell_write", str(self.root), command, SHA
                ))
                self.assertEqual(decision.policy, "DENY")

    def test_secret_paths_and_env_files_are_denied(self):
        for target in ("~/.ssh", "~/.aws", "/etc", "/System", self.root / ".env.local"):
            with self.subTest(target=str(target)):
                decision = self.sentinel.evaluate(ProposedAction("list_files", str(target)))
                self.assertEqual(decision.policy, "DENY")

    def test_symlink_escape_and_outside_workspace_are_denied(self):
        link = self.root / "escape"
        link.symlink_to("/etc")
        self.assertEqual(
            self.sentinel.evaluate(ProposedAction("list_files", str(link))).policy,
            "DENY",
        )
        self.assertEqual(
            self.sentinel.evaluate(ProposedAction("git_diff", "/tmp", "git diff --stat")).policy,
            "DENY",
        )

    def test_ask_requires_an_exact_target(self):
        decision = self.sentinel.evaluate(ProposedAction(
            "mcp_github_pr", commit_sha=SHA
        ))
        self.assertEqual(decision.policy, "DENY")

    def test_unknown_action_is_denied(self):
        self.assertEqual(
            self.sentinel.evaluate(ProposedAction("do_anything", str(self.root))).policy,
            "DENY",
        )


if __name__ == "__main__":
    unittest.main()
