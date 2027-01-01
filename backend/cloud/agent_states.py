"""Explicit durable execution state machine for Phase 4.2 agent runs.

Provides legal state transitions, terminal state classification, stale-worker
fencing error types, and compatibility mapping for both SQLite and PostgreSQL
AgentStore implementations.
"""
from __future__ import annotations

from typing import FrozenSet

# Canonical persisted states across SQLite (Phase 4) and PostgreSQL (migration 0006).
# Maps cleanly to the Phase 4.2 lifecycle:
#   CREATED/QUEUED -> QUEUED, WAITING_APPROVAL -> AWAITING_APPROVAL,
#   SUCCEEDED -> VERIFIED, RECONCILIATION_REQUIRED -> RECONCILING.
ALL_RUN_STATES: FrozenSet[str] = frozenset({
    "QUEUED",
    "PLANNING",
    "RUNNING",
    "PAUSED",
    "AWAITING_APPROVAL",
    "RETRY_SCHEDULED",
    "CANCELLATION_REQUESTED",
    "RECONCILING",
    "VERIFIED",
    "FAILED",
    "CANCELLED",
    "TIMED_OUT",
    "INTERRUPTED",
})

TERMINAL_RUN_STATES: FrozenSet[str] = frozenset({
    "VERIFIED",
    "FAILED",
    "CANCELLED",
    "TIMED_OUT",
})

ALLOWED_RUN_TRANSITIONS: dict[str, FrozenSet[str]] = {
    "QUEUED": frozenset({"QUEUED", "PLANNING", "PAUSED", "CANCELLATION_REQUESTED", "CANCELLED", "FAILED", "TIMED_OUT"}),
    "PLANNING": frozenset({"PLANNING", "RUNNING", "PAUSED", "CANCELLATION_REQUESTED", "CANCELLED", "FAILED", "TIMED_OUT", "INTERRUPTED"}),
    "RUNNING": frozenset({
        "RUNNING",
        "PLANNING",
        "PAUSED",
        "AWAITING_APPROVAL",
        "RETRY_SCHEDULED",
        "CANCELLATION_REQUESTED",
        "RECONCILING",
        "VERIFIED",
        "FAILED",
        "CANCELLED",
        "TIMED_OUT",
        "INTERRUPTED",
    }),
    "PAUSED": frozenset({"QUEUED", "PAUSED", "PLANNING", "RUNNING", "CANCELLATION_REQUESTED", "CANCELLED", "FAILED", "TIMED_OUT"}),
    "AWAITING_APPROVAL": frozenset({
        "AWAITING_APPROVAL",
        "PAUSED",
        "RUNNING",
        "CANCELLATION_REQUESTED",
        "CANCELLED",
        "FAILED",
        "TIMED_OUT",
        "INTERRUPTED",
    }),
    "RETRY_SCHEDULED": frozenset({"RETRY_SCHEDULED", "PLANNING", "RUNNING", "PAUSED", "CANCELLATION_REQUESTED", "CANCELLED", "FAILED", "TIMED_OUT"}),
    "CANCELLATION_REQUESTED": frozenset({"CANCELLATION_REQUESTED", "CANCELLED", "VERIFIED", "RECONCILING", "FAILED", "TIMED_OUT"}),
    "RECONCILING": frozenset({"RECONCILING", "RUNNING", "VERIFIED", "FAILED", "CANCELLED", "TIMED_OUT"}),
    "INTERRUPTED": frozenset({"QUEUED", "INTERRUPTED", "PLANNING", "RUNNING", "PAUSED", "RETRY_SCHEDULED", "CANCELLATION_REQUESTED", "CANCELLED", "FAILED", "TIMED_OUT", "RECONCILING"}),
    "VERIFIED": frozenset(),
    "FAILED": frozenset(),
    "CANCELLED": frozenset(),
    "TIMED_OUT": frozenset(),
}


def can_transition_run(from_state: str, to_state: str) -> bool:
    if from_state not in ALL_RUN_STATES or to_state not in ALL_RUN_STATES:
        return False
    return to_state in ALLOWED_RUN_TRANSITIONS[from_state]


def validate_run_transition(from_state: str, to_state: str) -> None:
    if not can_transition_run(from_state, to_state):
        from .agent_store import AgentStoreError

        raise AgentStoreError(
            f"Illegal run state transition: {from_state} -> {to_state}.",
            409,
        )
