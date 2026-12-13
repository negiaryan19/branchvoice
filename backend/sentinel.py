"""Trusted, deterministic policy gate for planner-proposed local actions.

This module never executes an action. It validates a closed action vocabulary,
canonicalizes local targets, blocks secret-bearing paths and destructive
patterns, and creates an immutable approval binding for every ASK decision.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Literal, Sequence

Policy = Literal["ALLOW", "ASK", "DENY"]
COMMIT_PATTERN = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
PATH_ACTIONS = {
    "git_status",
    "git_diff",
    "list_files",
    "run_docker_check",
    "organize_files",
    "move_or_delete_files",
    "shell_write",
}
ALLOW_COMMANDS: dict[str, tuple[str, ...] | None] = {
    "open_app": None,
    "git_status": ("git", "status", "--short", "--branch"),
    "git_diff": ("git", "diff", "--stat"),
    "check_ports": ("lsof", "-nP", "-iTCP", "-sTCP:LISTEN"),
    "list_files": None,
}
ASK_ACTIONS = {
    "run_docker_check",
    "organize_files",
    "move_or_delete_files",
    "shell_write",
    "mcp_github_pr",
}
PROHIBITED_KEYCHAIN_SUBCOMMANDS = {
    "find-generic-password",
    "find-internet-password",
    "dump-keychain",
    "export",
}
SHELL_INTERPRETERS = {"sh", "bash", "zsh", "dash", "fish"}
EVAL_FLAGS = {
    "perl": {"-e"},
    "ruby": {"-e"},
    "node": {"-e", "--eval"},
}
INTERPRETER_WRAPPERS = {"command", "xargs", "nohup", "nice"}
APPROVED_CHECK_COMMANDS = {
    ("pytest", "-q"),
    ("pytest", "tests/backend", "-q"),
}
SHELL_META = re.compile(r"(?:[;&|`<>]|\$\(|\$\{|\n|\r)")


@dataclass(frozen=True)
class ProposedAction:
    action: str
    target: str | None = None
    command: str | None = None
    commit_sha: str | None = None


@dataclass(frozen=True)
class PolicyDecision:
    policy: Policy
    reason: str
    action: str
    target: str | None
    command: str | None
    commit_sha: str | None
    approval_binding: str | None = None

    def as_dict(self) -> dict[str, str | None]:
        return asdict(self)


def _is_within(path: Path, roots: Sequence[Path]) -> bool:
    return any(path == root or path.is_relative_to(root) for root in roots)


def _has_secret_component(path: Path) -> bool:
    lowered = [part.casefold() for part in path.parts]
    if any(part in {".ssh", ".aws"} or part == ".env" or part.startswith(".env.") for part in lowered):
        return True
    restricted_roots = (Path("/etc").resolve(), Path("/System").resolve())
    return any(path == root or path.is_relative_to(root) for root in restricted_roots)


def _command_tokens(command: str) -> tuple[str, ...] | None:
    if not command.strip() or SHELL_META.search(command):
        return None
    try:
        return tuple(shlex.split(command, posix=True))
    except ValueError:
        return None


def _destructive_command(tokens: tuple[str, ...], command: str) -> bool:
    lowered = command.casefold()
    if any(term in lowered for term in ("~/.ssh", "/.ssh", "~/.aws", "/.aws", "/etc/", "/system/", ".env")):
        return True
    if not tokens:
        return False
    executable = Path(tokens[0]).name.casefold()
    arguments = tuple(token.casefold() for token in tokens[1:])
    if executable == "security" and any(
        token in PROHIBITED_KEYCHAIN_SUBCOMMANDS for token in arguments
    ):
        return True
    if _is_interpreter_evaluation(executable, arguments):
        return True
    if executable in INTERPRETER_WRAPPERS and any(
        _is_interpreter_evaluation(Path(token).name.casefold(), arguments[index + 1 :])
        for index, token in enumerate(arguments)
    ):
        return True
    if executable in {"sudo", "env", "printenv"}:
        return True
    if executable != "rm":
        return False
    flags = "".join(token.lstrip("-") for token in tokens[1:] if token.startswith("-"))
    return "r" in flags.casefold() and "f" in flags.casefold()


def _is_interpreter_evaluation(executable: str, arguments: tuple[str, ...]) -> bool:
    """Reject executable/flag pairs that evaluate an opaque command string."""
    if executable in SHELL_INTERPRETERS:
        return "-c" in arguments
    if re.fullmatch(r"python(?:\d+(?:\.\d+)*)?", executable):
        return "-c" in arguments
    return bool(EVAL_FLAGS.get(executable, set()).intersection(arguments))


def _binding(proposal: ProposedAction, target: str | None) -> str:
    payload = {
        "action": proposal.action,
        "target": target,
        "command": proposal.command,
        "commit_sha": proposal.commit_sha,
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


class Sentinel:
    """Evaluate untrusted proposals against local roots and a closed policy."""

    def __init__(self, allowed_roots: Sequence[str | os.PathLike[str]]):
        if not allowed_roots:
            raise ValueError("Sentinel requires at least one allowed local root")
        self.allowed_roots = tuple(Path(root).expanduser().resolve() for root in allowed_roots)

    def _deny(self, proposal: ProposedAction, reason: str, target: str | None = None) -> PolicyDecision:
        return PolicyDecision(
            policy="DENY",
            reason=reason,
            action=proposal.action,
            target=target,
            command=proposal.command,
            commit_sha=proposal.commit_sha,
        )

    def evaluate(self, proposal: ProposedAction) -> PolicyDecision:
        known = set(ALLOW_COMMANDS) | ASK_ACTIONS
        if proposal.action not in known:
            return self._deny(proposal, "Unknown action")

        tokens: tuple[str, ...] = ()
        if proposal.command is not None:
            parsed = _command_tokens(proposal.command)
            if parsed is None:
                return self._deny(proposal, "Shell composition is not allowed")
            tokens = parsed
            if _destructive_command(tokens, proposal.command):
                return self._deny(proposal, "Destructive or secret-exposing command blocked")

        canonical_target = proposal.target
        if proposal.action in PATH_ACTIONS:
            if not proposal.target:
                return self._deny(proposal, "A local target is required")
            target_path = Path(proposal.target).expanduser()
            if not target_path.is_absolute():
                target_path = self.allowed_roots[0] / target_path
            target_path = target_path.resolve(strict=False)
            canonical_target = str(target_path)
            if _has_secret_component(target_path):
                return self._deny(proposal, "Secret-bearing or system path blocked", canonical_target)
            if not _is_within(target_path, self.allowed_roots):
                return self._deny(proposal, "Target is outside the allowed workspace", canonical_target)

        if proposal.action in ALLOW_COMMANDS:
            expected = ALLOW_COMMANDS[proposal.action]
            if expected is not None and tokens != expected:
                return self._deny(proposal, "Command does not match the action allowlist", canonical_target)
            if expected is None and proposal.command is not None:
                return self._deny(proposal, "This action does not accept a command", canonical_target)
            if proposal.action == "open_app" and not proposal.target:
                return self._deny(proposal, "An application name is required")
            return PolicyDecision(
                policy="ALLOW",
                reason="Read-only allowlisted action",
                action=proposal.action,
                target=canonical_target,
                command=proposal.command,
                commit_sha=proposal.commit_sha,
            )

        if proposal.action == "shell_write":
            return self._deny(
                proposal,
                "Raw shell writes are not approval eligible; use a structured action",
                canonical_target,
            )
        if proposal.action == "run_docker_check" and tokens not in APPROVED_CHECK_COMMANDS:
            return self._deny(
                proposal,
                "Check command does not match the approval allowlist",
                canonical_target,
            )

        if not proposal.target:
            return self._deny(proposal, "ASK actions require an exact target", canonical_target)
        if not proposal.commit_sha or not COMMIT_PATTERN.fullmatch(proposal.commit_sha):
            return self._deny(proposal, "ASK actions require a full lowercase commit SHA", canonical_target)
        if proposal.action in {"run_docker_check", "shell_write", "move_or_delete_files"} and not proposal.command:
            return self._deny(proposal, "This ASK action requires an exact command", canonical_target)
        return PolicyDecision(
            policy="ASK",
            reason="State-changing action requires immutable human approval",
            action=proposal.action,
            target=canonical_target,
            command=proposal.command,
            commit_sha=proposal.commit_sha,
            approval_binding=_binding(proposal, canonical_target),
        )
