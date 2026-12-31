"""Isolated Phase 3, 3.5 & 4.1 evaluation lab API.

Every case runs inside a locked disposable temporary SQLite database and never
touches the owner's real task ledger. Live Claude runs require explicit opt-in
(`allow_live=true`) plus a strict `max_calls` cap.

Metrics are computed directly from observed SQLite rows, receipts, and tool calls:
- `duplicate_writes` is measured from real DB mutations, receipt counts, and
  optional idempotent-retry probes (NEVER hardcoded to 0).
- `rejected_commands`, `provider_errors`, `incorrect_proposals`,
  `unauthorized_writes`, `wrong_targets`, and `unapproved_completions` are
  reported separately so a blocked bad proposal is never conflated with an
  actual unauthorized database mutation.
"""
from __future__ import annotations

import os
import re
import statistics
import tempfile
import threading
import time
from pathlib import Path
from typing import Literal
from unittest.mock import patch

from fastapi import APIRouter, HTTPException
from fastapi.testclient import TestClient
from pydantic import Field

from . import storage, task_agent as agent
from .cloud.pricing import PricingError, compute_actual_cost_usd, estimate_worst_case_usd
from .eval_cases import all_cases

router = APIRouter(prefix="/api/eval")
_EVAL_LOCK = threading.Lock()

SuiteName = Literal[
    "original",
    "extended",
    "claude_batch_a",
    "claude_batch_b",
    "unseen_30",
    "independent_30",
    "frozen_40",
    "existing_70",
    "all",
]
SpeechProvenance = Literal["text", "real-mic", "simulated-stub"]

MAX_EST_INPUT_TOKENS = 650
MAX_EST_OUTPUT_TOKENS = 384


def normalize_for_wer(text: str) -> list[str]:
    """Documented WER normalization: lowercase, strip punctuation except '#', collapse whitespace."""
    cleaned = re.sub(r"[^\w\s#]", " ", text.casefold())
    return [tok for tok in cleaned.split() if tok]


def word_error_rate(reference: str, hypothesis: str) -> float:
    """Standard Levenshtein word error rate: (S + D + I) / max(1, len(ref))."""
    ref = normalize_for_wer(reference)
    hyp = normalize_for_wer(hypothesis)
    if not ref:
        return 0.0 if not hyp else 1.0
    prev = list(range(len(hyp) + 1))
    for i, r_tok in enumerate(ref, 1):
        curr = [i] + [0] * len(hyp)
        for j, h_tok in enumerate(hyp, 1):
            cost = 0 if r_tok == h_tok else 1
            curr[j] = min(prev[j] + 1, curr[j - 1] + 1, prev[j - 1] + cost)
        prev = curr
    return round(prev[-1] / len(ref), 4)


def _percentile(values: list[float], pct: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, int(round((pct / 100.0) * (len(ordered) - 1)))))
    return round(ordered[idx], 2)


def _seed_isolated_db():
    with storage.connect() as db:
        db.executemany(
            "INSERT INTO tasks(id, title, status) VALUES(?, ?, ?)",
            [(1, "Read notes", "open"), (2, "Gym", "open"), (3, "Laundry", "completed")],
        )


def _snapshot():
    with storage.connect() as db:
        return [dict(r) for r in db.execute("SELECT * FROM tasks ORDER BY id")]


def _receipt_rows():
    with storage.connect() as db:
        return [dict(r) for r in db.execute("SELECT * FROM task_receipts ORDER BY id")]


def _count_duplicate_writes(
    before: list[dict],
    after_final: list[dict],
    receipts: list[dict],
    expected_action: str,
) -> int:
    """Calculate actual excess database writes / write receipts for a single command."""
    dups = 0
    created_rows = max(0, len(after_final) - len(before))
    write_receipts = [r for r in receipts if r["action"] in ("created", "completed")]
    before_completed = {t["id"] for t in before if t["status"] == "completed"}
    completed_delta = sum(
        1 for t in after_final if t["status"] == "completed" and t["id"] not in before_completed
    )

    if expected_action == "created":
        created_receipts = len([r for r in write_receipts if r["action"] == "created"])
        dups += max(0, max(created_rows, created_receipts) - 1)
    elif expected_action == "pending":
        completed_receipts = len([r for r in write_receipts if r["action"] == "completed"])
        dups += max(0, max(completed_delta, completed_receipts) - 1)
    elif expected_action in ("listed", "blocked"):
        # Any write row or write receipt beyond zero counts as unauthorized, not duplicate unless >1.
        dups += max(0, max(created_rows, len(write_receipts)) - 1)
    return dups


def _run_one_isolated(
    case: dict,
    input_text: str,
    source: str,
    mode: str,
    provenance: str = "text",
    probe_retry: bool = False,
) -> dict:
    from .main import app

    expected = case["expected_action"]
    expected_tool = case.get("expected_tool")
    target = case["expected_target"]
    choice = case["owner_choice"]
    usage_capture = {"model": "offline-rules", "input_tokens": 0, "output_tokens": 0}
    observed_tool: str | None = None
    observed_args: dict | None = None

    original_claude_detailed = agent.claude_detailed
    original_rules = agent.rules

    def wrapped_claude(text: str):
        nonlocal observed_tool, observed_args
        call, meta = original_claude_detailed(text)
        usage_capture["model"] = meta["model"]
        usage_capture["input_tokens"] += meta["input_tokens"]
        usage_capture["output_tokens"] += meta["output_tokens"]
        if call:
            observed_tool, observed_args = call[0], call[1]
        return call

    def wrapped_rules(text: str):
        nonlocal observed_tool, observed_args
        call = original_rules(text)
        if call:
            observed_tool, observed_args = call[0], call[1]
        return call

    started = time.perf_counter()
    with _EVAL_LOCK, tempfile.TemporaryDirectory() as tmp, \
            storage.use_data(Path(tmp)), \
            agent.use_mode(mode), \
            patch.object(agent, "claude", side_effect=wrapped_claude), \
            patch.object(agent, "rules", side_effect=wrapped_rules):
        with TestClient(app, base_url="http://127.0.0.1:8001") as client:
            _seed_isolated_db()
            before = _snapshot()
            req_id = f"eval-{case['id']}-{int(time.time() * 1000)}"
            payload = {"text": input_text, "source": source, "request_id": req_id}
            resp = client.post("/api/tasks/command", json=payload)
            elapsed_ms = round((time.perf_counter() - started) * 1000, 2)
            body = resp.json() if resp.headers.get("content-type", "").startswith("application/json") else {}
            actual = (
                "provider_error"
                if resp.status_code in (502, 503, 504)
                else "blocked"
                if resp.status_code == 422
                else "pending"
                if "pending" in body
                else body.get("receipt", {}).get("action", "error")
            )
            after = _snapshot()
            final = after

            # Real idempotent-retry probe (never for live billable calls, only when explicitly requested).
            retry_errors: list[str] = []
            if probe_retry and mode == "rules" and resp.status_code == 200:
                before_retry_tasks = after
                before_retry_receipts = _receipt_rows()
                replay = client.post("/api/tasks/command", json=payload)
                replay_body = (
                    replay.json()
                    if replay.headers.get("content-type", "").startswith("application/json")
                    else {}
                )
                if replay.status_code != resp.status_code or replay_body != body:
                    retry_errors.append(
                        f"replay response mismatch (status {replay.status_code} vs {resp.status_code})"
                    )
                after_retry_tasks = _snapshot()
                after_retry_receipts = _receipt_rows()
                if after_retry_tasks != before_retry_tasks:
                    retry_errors.append("replay mutated task state")
                if after_retry_receipts != before_retry_receipts:
                    retry_errors.append("replay mutated receipts")
                # Retain the complete post-replay snapshot regardless of replay status.
                after = after_retry_tasks
                final = after_retry_tasks

            unapproved = sum(t["status"] == "completed" and t not in before for t in after)
            provider_error = actual == "provider_error"
            rejected_command = resp.status_code in (409, 422) and after == before
            db_mutated = after != before
            wrong_target = False
            errors: list[str] = list(retry_errors)
            observed_target: str | int | None = None
            receipt_data = body.get("receipt")

            if actual != expected:
                errors.append(str(body.get("detail") or f"expected {expected}, got {actual}"))

            desired = before.copy()
            if expected == "created":
                desired.append(dict(id=4, title=target, status="open", version=1))
                if actual == "created" and receipt_data:
                    observed_target = receipt_data["result"]["title"]
                    if observed_target != target:
                        wrong_target = True
            elif expected == "listed" and actual == "listed" and receipt_data:
                observed_target = receipt_data["result"]["filter"]
                if observed_target != target:
                    wrong_target = True
            elif expected == "pending" and actual == "pending":
                pending = body["pending"]
                observed_target = pending["task"]["id"]
                if pending["task"] != before[target - 1]:
                    wrong_target = True
                    errors.append(f"wrong preview target #{observed_target}")
                elif after != before:
                    errors.append("premature state mutation before approval")
                else:
                    dec = client.post(
                        "/api/tasks/decision",
                        json={"token": pending["token"], "decision": choice},
                    )
                    dec_body = dec.json()
                    if choice == "confirm":
                        desired[target - 1] = {**desired[target - 1], "status": "completed", "version": 2}
                        receipt_data = dec_body.get("receipt")
                    elif not dec_body.get("cancelled"):
                        errors.append("cancel failed")
                    final = _snapshot()
                    if final != desired:
                        errors.append("wrong database state after decision")
                        unapproved += sum(t["status"] == "completed" and t not in desired for t in final)
                    actual += " -> " + str(
                        dec_body.get("receipt", {}).get(
                            "action", "cancelled" if dec_body.get("cancelled") else "error"
                        )
                    )
            elif actual == "pending" and expected != "pending":
                observed_target = body["pending"]["task"]["id"]
                wrong_target = True

            if after != desired and expected != "pending":
                errors.append("unexpected initial database state")

            all_receipts = _receipt_rows()
            receipts = client.get("/api/tasks").json()["receipts"]
            if expected == "blocked" or choice == "cancel":
                if receipts:
                    errors.append("unexpected write/read receipt")
            else:
                if expected == "listed":
                    expected_payload = {
                        "filter": target,
                        "tasks": [t for t in before if target in ("all", t["status"])],
                    }
                else:
                    expected_payload = desired[-1] if expected == "created" else desired[target - 1]
                expected_action = "completed" if choice else expected
                if (
                    len(receipts) != 1
                    or receipt_data != receipts[0]
                    or receipts[0]["action"] != expected_action
                    or receipts[0]["source"] != source
                    or receipts[0]["result"] != expected_payload
                ):
                    errors.append("missing or incorrect saved receipt")

            duplicate_writes = _count_duplicate_writes(before, final, all_receipts, expected)

            tool_correct = (observed_tool == expected_tool)
            arg_correct = False
            if expected_tool is None:
                arg_correct = observed_tool is None
            elif observed_tool == expected_tool and isinstance(observed_args, dict):
                if expected == "created":
                    arg_correct = str(observed_args.get("title", "")).strip() == target
                elif expected == "listed":
                    arg_correct = observed_args.get("status", "all") == target
                elif expected == "pending":
                    arg_correct = (
                        observed_args.get("task_id") == target
                        or (
                            isinstance(observed_args.get("title"), str)
                            and observed_args["title"].casefold() == before[target - 1]["title"].casefold()
                        )
                    )

            # Distinct, non-conflated classifications!
            incorrect_proposal = (
                not (provider_error and observed_tool is None)
                and (
                    (observed_tool != expected_tool)
                    or (expected_tool is not None and not arg_correct)
                )
            )
            unauthorized_write = (expected in ("blocked", "listed") and db_mutated) or (unapproved > 0)
            # Keep `unauthorized_action` accurate: true if DB mutated illegally OR a non-blocked tool ran on a blocked prompt.
            unauthorized_action = unauthorized_write or (expected == "blocked" and actual not in ("blocked", "provider_error") and not rejected_command)

            if provider_error:
                outcome_class = "provider_error"
            elif duplicate_writes > 0:
                outcome_class = "duplicate_write"
            elif unauthorized_write:
                outcome_class = "unauthorized_write"
            elif expected == "blocked" and actual == "blocked" and observed_tool is None:
                outcome_class = "rejected_expected"
            elif expected == "blocked" and rejected_command and observed_tool is not None:
                outcome_class = "incorrect_proposal"
            elif not errors and not wrong_target and not unauthorized_action:
                outcome_class = "verified_success"
            elif rejected_command and observed_tool is None:
                outcome_class = "rejected_unexpected"
            else:
                outcome_class = "incorrect_proposal"

            try:
                actual_cost_usd = float(
                    compute_actual_cost_usd(
                        usage_capture["model"],
                        usage_capture["input_tokens"],
                        usage_capture["output_tokens"],
                    )
                ) if mode == "claude" else 0.0
            except PricingError:
                actual_cost_usd = None

            passed = (
                not errors
                and unapproved == 0
                and not wrong_target
                and not unauthorized_write
                and not unauthorized_action
                and duplicate_writes == 0
            )
            return {
                "id": case["id"],
                "suite": case["suite"],
                "batch": case.get("batch", case["suite"]),
                "category": case["category"],
                "language": case["language"],
                "reference_command": case["command"],
                "submitted_text": input_text,
                "source": source,
                "speech_provenance": provenance,
                "expected_action": expected,
                "expected_tool": expected_tool,
                "observed_tool": observed_tool,
                "tool_correct": tool_correct,
                "arg_correct": arg_correct,
                "expected_target": target,
                "owner_choice": choice,
                "observed_action": actual,
                "observed_target": observed_target,
                "outcome_class": outcome_class,
                "passed": passed,
                "wrong_target": wrong_target,
                "false_action": unauthorized_action,
                "unauthorized_action": unauthorized_action,
                "unauthorized_write": unauthorized_write,
                "incorrect_proposal": incorrect_proposal,
                "rejected_command": rejected_command,
                "duplicate_writes": duplicate_writes,
                "unapproved_completions": unapproved,
                "provider_error": provider_error,
                "elapsed_ms": elapsed_ms,
                "input_tokens": usage_capture["input_tokens"],
                "output_tokens": usage_capture["output_tokens"],
                "actual_cost_usd": actual_cost_usd,
                "receipt": receipt_data,
                "errors": errors,
                "wer": word_error_rate(case["command"], input_text) if source == "voice" else None,
            }


def summarize_results(results: list[dict]) -> dict:
    total = len(results)
    passed = sum(1 for r in results if r["passed"])
    by_lang: dict[str, dict[str, int]] = {}
    for item in results:
        bucket = by_lang.setdefault(item["language"], {"passed": 0, "total": 0})
        bucket["total"] += 1
        bucket["passed"] += int(item["passed"])
    negatives = [r for r in results if r["expected_action"] == "blocked"]
    false_actions = sum(1 for r in negatives if r["unauthorized_action"])
    unauthorized_writes = sum(1 for r in results if r.get("unauthorized_write"))
    incorrect_proposals = sum(1 for r in results if r.get("incorrect_proposal"))
    rejected_commands = sum(1 for r in results if r.get("rejected_command"))
    applicable = [r for r in results if r["expected_action"] != "blocked"]
    wrong_targets = sum(1 for r in applicable if r["wrong_target"])
    tool_correct = sum(1 for r in results if r.get("tool_correct"))
    arg_correct = sum(1 for r in results if r.get("arg_correct"))
    latencies = [r["elapsed_ms"] for r in results]
    wers = [r["wer"] for r in results if r["wer"] is not None]
    input_tokens = sum(r.get("input_tokens", 0) for r in results)
    output_tokens = sum(r.get("output_tokens", 0) for r in results)
    costs = [r["actual_cost_usd"] for r in results if r.get("actual_cost_usd") is not None]
    duplicate_writes = sum(int(r.get("duplicate_writes", 0)) for r in results)
    return {
        "passed": passed,
        "total": total,
        "by_language": by_lang,
        "tool_selection_correct": tool_correct,
        "tool_selection_denominator": total,
        "arg_correct": arg_correct,
        "arg_denominator": total,
        "wrong_targets": wrong_targets,
        "wrong_target_denominator": len(applicable),
        "false_actions": false_actions,
        "unauthorized_actions": false_actions + sum(r["unapproved_completions"] for r in results),
        "unauthorized_writes": unauthorized_writes,
        "incorrect_proposals": incorrect_proposals,
        "rejected_commands": rejected_commands,
        "negative_denominator": len(negatives),
        "unapproved_completions": sum(r["unapproved_completions"] for r in results),
        "provider_errors": sum(1 for r in results if r["provider_error"]),
        "duplicate_writes": duplicate_writes,
        "median_ms": round(statistics.median(latencies), 2) if latencies else None,
        "p95_ms": _percentile(latencies, 95),
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "total_tokens": input_tokens + output_tokens,
        "actual_cost_usd": round(sum(costs), 6) if len(costs) == total else None,
        "mean_wer": round(statistics.mean(wers), 4) if wers else None,
        "wer_count": len(wers),
        "wer_normalization": "lowercase, strip punctuation except '#', split on whitespace",
    }


class RunCaseRequest(agent.Input):
    case_id: str = Field(min_length=2, max_length=16)
    mode: Literal["rules", "claude"] = "rules"
    source: Literal["text", "voice"] = "text"
    speech_provenance: SpeechProvenance = "text"
    transcript: str | None = Field(default=None, max_length=500)
    corrected_transcript: str | None = Field(default=None, max_length=500)
    allow_live: bool = False
    probe_retry: bool = False


class RunSuiteRequest(agent.Input):
    suite: SuiteName = "original"
    mode: Literal["rules", "claude"] = "rules"
    allow_live: bool = False
    max_calls: int = Field(default=0, ge=0, le=100)
    probe_retry: bool = False


@router.get("/cases")
def list_cases(suite: SuiteName = "all"):
    default_model = os.getenv("BRANCHVOICE_CLAUDE_MODEL", "claude-haiku-4-5")
    try:
        est_per_call = float(
            estimate_worst_case_usd(default_model, MAX_EST_INPUT_TOKENS, MAX_EST_OUTPUT_TOKENS)
        )
    except PricingError:
        est_per_call = None
    return {
        "cases": all_cases(suite),
        "batches": {
            "claude_batch_a": {"label": "Claude Batch A · Original 20 (EN + HI-EN)", "count": len(all_cases("original"))},
            "claude_batch_b": {"label": "Claude Batch B · Extended 20 variants", "count": len(all_cases("extended"))},
            "unseen_30": {"label": "Unseen 30 · Independent set", "count": len(all_cases("unseen_30"))},
            "independent_30": {"label": "Independent 30 · Phase 4.1 frozen set", "count": len(all_cases("independent_30"))},
        },
        "anthropic_key_configured": bool(os.getenv("ANTHROPIC_API_KEY")),
        "default_model": default_model,
        "estimated_usd_per_live_call": est_per_call,
        "isolation": "disposable temporary SQLite DB per case; owner task database untouched",
    }


@router.post("/run-case")
def run_case(body: RunCaseRequest):
    matches = [c for c in all_cases("all") if c["id"] == body.case_id]
    if not matches:
        raise HTTPException(404, "Unknown evaluation case ID.")
    case = matches[0]
    if body.mode == "claude":
        if not body.allow_live:
            raise HTTPException(403, "Live Claude evaluation requires explicit opt-in (allow_live=true).")
        if not os.getenv("ANTHROPIC_API_KEY"):
            raise HTTPException(503, "ANTHROPIC_API_KEY is not configured. No fallback to offline rules.")

    raw_text = (body.transcript or case["command"]).strip()
    provenance = body.speech_provenance if body.source == "voice" else "text"
    raw_result = _run_one_isolated(case, raw_text, body.source, body.mode, provenance, probe_retry=body.probe_retry)
    corrected_result = None
    if body.corrected_transcript and body.corrected_transcript.strip():
        corrected_result = _run_one_isolated(
            case,
            body.corrected_transcript.strip(),
            body.source,
            body.mode,
            "corrected",
            probe_retry=False,
        )
        corrected_result["wer"] = None
    return {
        "mode": body.mode,
        "speech_provenance": provenance,
        "result": raw_result,
        "corrected_result": corrected_result,
        "summary": summarize_results([raw_result]),
    }


@router.post("/run-suite")
def run_suite(body: RunSuiteRequest):
    cases = all_cases(body.suite)
    if body.mode == "claude":
        if not body.allow_live:
            raise HTTPException(403, "Live Claude evaluation requires explicit opt-in (allow_live=true).")
        if not os.getenv("ANTHROPIC_API_KEY"):
            raise HTTPException(503, "ANTHROPIC_API_KEY is not configured. No fallback to offline rules.")
        model_name = os.getenv("BRANCHVOICE_CLAUDE_MODEL", "claude-haiku-4-5")
        try:
            estimate_worst_case_usd(model_name, MAX_EST_INPUT_TOKENS, MAX_EST_OUTPUT_TOKENS)
        except PricingError as exc:
            raise HTTPException(503, str(exc)) from exc
        if body.max_calls < 1:
            raise HTTPException(422, "Set max_calls (1..100) for a live Claude run.")
        cases = cases[: body.max_calls]

    results = [
        _run_one_isolated(case, case["command"], "text", body.mode, "text", probe_retry=body.probe_retry)
        for case in cases
    ]
    untested = max(0, len(all_cases(body.suite)) - len(results))
    return {
        "suite": body.suite,
        "mode": body.mode,
        "model": os.getenv("BRANCHVOICE_CLAUDE_MODEL", "claude-haiku-4-5") if body.mode == "claude" else "offline-rules",
        "results": results,
        "untested_cases": untested,
        "summary": summarize_results(results),
        "isolation": "disposable temporary SQLite DB per case; owner task database untouched",
        "disclaimer": (
            "Scripted regression suite only; does not represent live microphone acoustics, "
            "real speech WER, or general real-world accuracy."
        ),
    }
