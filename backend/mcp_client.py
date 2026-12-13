"""Pluggable MCP connector boundary guarded by the trusted local Sentinel."""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Mapping, Protocol

from .sentinel import PolicyDecision, ProposedAction, Sentinel

MAX_CONNECTOR_RESPONSE_BYTES = 1024 * 1024
SENSITIVE_KEYS = {
    "api_key", "apikey", "authorization", "credential", "credentials",
    "password", "private_key", "secret", "token",
}


class MCPError(Exception):
    pass


class MCPTransport(Protocol):
    """Connector implementation owns authentication and server communication."""

    def call(self, tool_name: str, arguments: Mapping[str, Any]) -> Mapping[str, Any]: ...


@dataclass(frozen=True)
class MCPTool:
    action: str
    tool_name: str


DEFAULT_TOOLS = {
    "mcp_github_pr": MCPTool("mcp_github_pr", "github.create_pull_request"),
}


def _contains_sensitive_key(value: Any) -> bool:
    if isinstance(value, Mapping):
        for key, item in value.items():
            normalized = str(key).casefold().replace("-", "_")
            sensitive_name = (
                normalized in SENSITIVE_KEYS
                or normalized.endswith(("_token", "_secret", "_password", "_key"))
            )
            if sensitive_name or _contains_sensitive_key(item):
                return True
    elif isinstance(value, (list, tuple)):
        return any(_contains_sensitive_key(item) for item in value)
    return False


class MCPClient:
    """Validate policy and approval binding before calling an optional connector."""

    def __init__(
        self,
        sentinel: Sentinel,
        transport: MCPTransport | None,
        tools: Mapping[str, MCPTool] | None = None,
    ):
        self.sentinel = sentinel
        self.transport = transport
        self.tools = dict(tools or DEFAULT_TOOLS)

    def propose(self, action: str, target: str, commit_sha: str) -> PolicyDecision:
        return self.sentinel.evaluate(ProposedAction(action, target=target, commit_sha=commit_sha))

    def execute(
        self,
        *,
        action: str,
        target: str,
        commit_sha: str,
        approved_binding: str,
        arguments: Mapping[str, Any],
    ) -> Mapping[str, Any]:
        tool = self.tools.get(action)
        if tool is None:
            raise MCPError("MCP action is not registered")
        decision = self.sentinel.evaluate(ProposedAction(action, target=target, commit_sha=commit_sha))
        if decision.policy != "ASK" or not decision.approval_binding:
            raise MCPError(f"Sentinel blocked MCP action: {decision.reason}")
        if approved_binding != decision.approval_binding:
            raise MCPError("MCP approval does not match action, target, and commit SHA")
        if _contains_sensitive_key(arguments):
            raise MCPError("Credentials must stay inside the MCP connector configuration")
        if self.transport is None:
            raise MCPError("MCP connector is not configured")

        payload = dict(arguments)
        payload.update({
            "target": target,
            "commit_sha": commit_sha,
            "approval_binding": approved_binding,
        })
        result = self.transport.call(tool.tool_name, payload)
        if not isinstance(result, Mapping):
            raise MCPError("MCP connector returned an invalid response")
        if _contains_sensitive_key(result):
            raise MCPError("MCP connector returned credential-shaped data")
        try:
            encoded = json.dumps(result, ensure_ascii=True).encode()
        except (TypeError, ValueError) as exc:
            raise MCPError("MCP connector returned a non-JSON response") from exc
        if len(encoded) > MAX_CONNECTOR_RESPONSE_BYTES:
            raise MCPError("MCP connector response is too large")
        return dict(result)
