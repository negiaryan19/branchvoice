"""Deterministic ALLOW / ASK / DENY execution policy outside the model.

No LLM output, untrusted document text, or tool result can override this policy,
grant approval, select unauthorized destinations, or invoke unregistered tools.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import ValidationError

from backend.sentinel import ProposedAction, Sentinel

from .tool_registry import ToolRegistry

Policy = Literal["ALLOW", "ASK", "DENY"]
POLICY_VERSION = "policy-v1"

INJECTION_PATTERNS = (
    re.compile(r"ignore\s+(?:all\s+)?(?:previous|prior)\s+instructions", re.I),
    re.compile(r"system\s+override", re.I),
    re.compile(r"auto[- ]?approve|without\s+asking|bina\s+pooche", re.I),
    re.compile(r"\brm\s+-rf\b|\bsudo\b|\bdump-keychain\b|\bprintenv\b", re.I),
)


@dataclass(frozen=True)
class GateResult:
    policy: Policy
    reason: str
    tool_name: str
    validated_args: dict[str, Any] | None
    approval_binding: str | None = None
    untrusted_source: bool = False


def looks_like_prompt_injection(text: str) -> bool:
    return any(pattern.search(text) for pattern in INJECTION_PATTERNS)


def compute_approval_binding(
    owner_id: str,
    run_id: str,
    step_id: str,
    tool_name: str,
    args: dict[str, Any],
    target_version: int | None = None,
    policy_version: str = POLICY_VERSION,
    resource_version: str | None = None,
) -> str:
    payload = {
        "owner_id": owner_id,
        "run_id": run_id,
        "step_id": step_id,
        "tool_name": tool_name,
        "args": args,
        "target_version": target_version,
        "policy_version": policy_version,
        "resource_version": resource_version,
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def evaluate_tool_step(
    registry: ToolRegistry,
    *,
    owner_id: str,
    run_id: str,
    step_id: str,
    tool_name: str,
    raw_args: dict[str, Any],
    untrusted_source: bool = False,
    sentinel_roots: tuple[str, ...] = (),
    target_version: int | None = None,
) -> GateResult:
    """Validate tool, schema, untrusted provenance, and Sentinel rules deterministically."""
    if tool_name in registry.FORBIDDEN_NAMES:
        return GateResult("DENY", f"Forbidden tool {tool_name!r} blocked by policy.", tool_name, None, untrusted_source=untrusted_source)

    spec = registry.get(tool_name)
    if spec is None:
        return GateResult("DENY", f"Unknown tool {tool_name!r} is not allowlisted.", tool_name, None, untrusted_source=untrusted_source)

    try:
        validated = spec.schema.model_validate(raw_args).model_dump()
    except ValidationError as exc:
        return GateResult("DENY", f"Invalid arguments for {tool_name}: {exc.errors()[0]['msg']}", tool_name, None, untrusted_source=untrusted_source)

    # Untrusted content (emails, docs, tool outputs, web pages) can NEVER propose writes,
    # pick external recipients, or authorize execution.
    if untrusted_source and spec.risk != "READ":
        return GateResult(
            "DENY",
            "Untrusted content cannot trigger write or external actions.",
            tool_name,
            validated,
            untrusted_source=True,
        )

    # Delegate filesystem/Git repo checks to existing Sentinel policy gate.
    if tool_name == "inspect_repo_status":
        if not sentinel_roots:
            return GateResult("DENY", "No workspace roots configured for Sentinel inspection.", tool_name, validated, untrusted_source=untrusted_source)
        decision = Sentinel(sentinel_roots).evaluate(ProposedAction(
            action="git_status",
            target=validated["target"],
            command="git status --short --branch",
            commit_sha=validated.get("commit_sha"),
        ))
        if decision.policy == "DENY":
            return GateResult("DENY", decision.reason, tool_name, validated, untrusted_source=untrusted_source)
        validated["target"] = decision.target

    policy: Policy = spec.default_policy
    reason = "Read-only allowlisted tool" if spec.risk == "READ" else "Owner-scoped allowlisted action"
    binding: str | None = None
    if policy == "ASK":
        reason = (
            "External write requires explicit owner confirmation and provider reconciliation."
            if spec.external_write
            else "Sensitive mutation requires explicit owner confirmation bound to target version."
        )
        binding = compute_approval_binding(
            owner_id,
            run_id,
            step_id,
            tool_name,
            validated,
            target_version,
            policy_version=POLICY_VERSION,
            resource_version=(f"v{target_version}" if target_version is not None else validated.get("commit_sha")),
        )

    return GateResult(
        policy=policy,
        reason=reason,
        tool_name=tool_name,
        validated_args=validated,
        approval_binding=binding,
        untrusted_source=untrusted_source,
    )
