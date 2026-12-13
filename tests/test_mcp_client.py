"""Security and contract tests for the optional MCP connector boundary."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock

from backend.mcp_client import MCPClient, MCPError
from backend.sentinel import Sentinel

SHA = "a" * 40


class MCPClientTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = str(Path(self.temp.name).resolve())
        self.transport = MagicMock()
        self.client = MCPClient(Sentinel([self.root]), self.transport)

    def tearDown(self):
        self.temp.cleanup()

    def approval(self):
        decision = self.client.propose("mcp_github_pr", self.root, SHA)
        self.assertEqual(decision.policy, "ASK")
        return decision.approval_binding

    def test_exact_binding_calls_only_registered_github_tool(self):
        binding = self.approval()
        self.transport.call.return_value = {"number": 42, "url": "https://github.test/pr/42"}
        result = self.client.execute(
            action="mcp_github_pr", target=self.root, commit_sha=SHA,
            approved_binding=binding, arguments={"title": "Fix race", "body": "Verified"},
        )
        self.assertEqual(result["number"], 42)
        tool, arguments = self.transport.call.call_args.args
        self.assertEqual(tool, "github.create_pull_request")
        self.assertEqual(arguments["commit_sha"], SHA)
        self.assertEqual(arguments["approval_binding"], binding)

    def test_changed_target_or_sha_invalidates_approval(self):
        binding = self.approval()
        with self.assertRaisesRegex(MCPError, "does not match"):
            self.client.execute(
                action="mcp_github_pr", target=self.root, commit_sha="b" * 40,
                approved_binding=binding, arguments={"title": "Changed"},
            )
        self.transport.call.assert_not_called()

    def test_credentials_are_never_forwarded_from_planner_arguments(self):
        binding = self.approval()
        with self.assertRaisesRegex(MCPError, "Credentials must stay"):
            self.client.execute(
                action="mcp_github_pr", target=self.root, commit_sha=SHA,
                approved_binding=binding,
                arguments={"title": "Fix", "metadata": {"access_token": "should-not-leave"}},
            )
        self.transport.call.assert_not_called()

    def test_unknown_or_unconfigured_connector_fails_closed(self):
        with self.assertRaisesRegex(MCPError, "not registered"):
            self.client.execute(
                action="mcp_unknown", target=self.root, commit_sha=SHA,
                approved_binding="x", arguments={},
            )
        client = MCPClient(Sentinel([self.root]), None)
        with self.assertRaisesRegex(MCPError, "not configured"):
            client.execute(
                action="mcp_github_pr", target=self.root, commit_sha=SHA,
                approved_binding=self.approval(), arguments={"title": "Fix"},
            )

    def test_credential_shaped_connector_response_is_rejected(self):
        binding = self.approval()
        self.transport.call.return_value = {"url": "https://github.test/pr/1", "refresh_token": "nope"}
        with self.assertRaisesRegex(MCPError, "credential-shaped"):
            self.client.execute(
                action="mcp_github_pr", target=self.root, commit_sha=SHA,
                approved_binding=binding, arguments={"title": "Fix"},
            )

    def test_oversized_or_non_json_connector_response_is_rejected(self):
        binding = self.approval()
        self.transport.call.return_value = {"body": "x" * (1024 * 1024 + 1)}
        with self.assertRaisesRegex(MCPError, "too large"):
            self.client.execute(
                action="mcp_github_pr", target=self.root, commit_sha=SHA,
                approved_binding=binding, arguments={"title": "Fix"},
            )
        self.transport.call.return_value = {"value": object()}
        with self.assertRaisesRegex(MCPError, "non-JSON"):
            self.client.execute(
                action="mcp_github_pr", target=self.root, commit_sha=SHA,
                approved_binding=binding, arguments={"title": "Fix"},
            )


if __name__ == "__main__":
    unittest.main()
