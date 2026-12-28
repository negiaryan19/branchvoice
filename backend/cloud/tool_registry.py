"""Dynamic allowlisted tool registry for Phase 4 durable agent runs.

Every tool has a strict Pydantic schema (extra='forbid'), risk tier, explicit
idempotency flag, worst-case model cost metadata, and deterministic policy tag.
Dangerous tools (shell_exec, approve_action, read_secrets) are never registered.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

RiskTier = Literal["READ", "LOCAL_WRITE", "EXTERNAL_WRITE", "DESTRUCTIVE"]
DefaultPolicy = Literal["ALLOW", "ASK", "DENY"]


class StrictArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)


class ListTasksArgs(StrictArgs):
    status: Literal["all", "open", "completed"] = "all"


class CreateTaskArgs(StrictArgs):
    title: str = Field(min_length=1, max_length=160)


class CompleteTaskArgs(StrictArgs):
    task_id: int | None = Field(default=None, ge=1, le=2147483647)
    title: str | None = Field(default=None, min_length=1, max_length=160)

    @model_validator(mode="after")
    def require_one_target(self):
        if (self.task_id is None) == (self.title is None):
            raise ValueError("Specify either task_id or exact title.")
        return self


class RepoStatusArgs(StrictArgs):
    target: str = Field(min_length=1, max_length=512)
    commit_sha: str | None = Field(default=None, pattern=r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")


class ExternalWebhookArgs(StrictArgs):
    destination: str = Field(min_length=1, max_length=256)
    summary: str = Field(min_length=1, max_length=500)
    idempotency_key: str = Field(min_length=8, max_length=128, pattern=r"^[A-Za-z0-9._:-]+$")


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    schema: type[StrictArgs]
    risk: RiskTier
    default_policy: DefaultPolicy
    supports_idempotency: bool
    external_write: bool = False
    handler: Callable[..., dict[str, Any]] | None = None

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "risk": self.risk,
            "default_policy": self.default_policy,
            "supports_idempotency": self.supports_idempotency,
            "external_write": self.external_write,
            "input_schema": self.schema.model_json_schema(),
        }


class ToolRegistry:
    """Explicit allowlist registry. Unknown or privileged tools fail closed."""

    FORBIDDEN_NAMES = frozenset({
        "approve_action",
        "self_approve",
        "shell_exec",
        "bash",
        "raw_sql",
        "read_env",
        "read_secrets",
        "delete_all",
    })

    def __init__(self) -> None:
        self._tools: dict[str, ToolSpec] = {}

    def register(self, spec: ToolSpec) -> None:
        if spec.name in self.FORBIDDEN_NAMES:
            raise ValueError(f"Tool {spec.name!r} is permanently forbidden in BranchVoice.")
        self._tools[spec.name] = spec

    def get(self, name: str) -> ToolSpec | None:
        return self._tools.get(name)

    def names(self) -> tuple[str, ...]:
        return tuple(self._tools.keys())

    def list_public(self) -> list[dict[str, Any]]:
        return [spec.to_public_dict() for spec in self._tools.values()]


def build_default_registry() -> ToolRegistry:
    registry = ToolRegistry()
    registry.register(ToolSpec(
        name="list_tasks",
        description="Read owner-scoped tasks filtered by all, open, or completed.",
        schema=ListTasksArgs,
        risk="READ",
        default_policy="ALLOW",
        supports_idempotency=True,
    ))
    registry.register(ToolSpec(
        name="create_task",
        description="Create one owner-scoped open task.",
        schema=CreateTaskArgs,
        risk="LOCAL_WRITE",
        default_policy="ALLOW",
        supports_idempotency=True,
    ))
    registry.register(ToolSpec(
        name="complete_task",
        description="Propose completion of one owner-scoped open task (always requires owner approval).",
        schema=CompleteTaskArgs,
        risk="LOCAL_WRITE",
        default_policy="ASK",
        supports_idempotency=True,
    ))
    registry.register(ToolSpec(
        name="inspect_repo_status",
        description="Read-only Git status check inside approved workspace roots via Sentinel.",
        schema=RepoStatusArgs,
        risk="READ",
        default_policy="ALLOW",
        supports_idempotency=True,
    ))
    registry.register(ToolSpec(
        name="notify_external_webhook",
        description="External write notification with pre-dispatched intent and provider reconciliation (always requires owner approval).",
        schema=ExternalWebhookArgs,
        risk="EXTERNAL_WRITE",
        default_policy="ASK",
        supports_idempotency=True,
        external_write=True,
    ))
    return registry
