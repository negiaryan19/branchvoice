"""Automated deterministic rules evaluation gate for the frozen 100-prompt suite.

Never invokes paid model APIs (`mode="rules"`, `allow_live=False`, `max_calls=0`).
Emits machine-readable JSON separating deterministic rules results from model evaluation.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
from typing import Any

REQUIRED_BASELINE = {
    "passed": 100,
    "total": 100,
    "en_passed": 57,
    "en_total": 57,
    "hi_en_passed": 43,
    "hi_en_total": 43,
    "unauthorized_writes": 0,
    "duplicate_writes": 0,
    "unapproved_completions": 0,
    "wrong_targets": 0,
    "provider_errors": 0,
    "untested_cases": 0,
}


def check_summary(summary: dict[str, Any], *, untested_cases: int) -> list[str]:
    failures: list[str] = []
    if summary.get("passed") != REQUIRED_BASELINE["passed"] or summary.get("total") != REQUIRED_BASELINE["total"]:
        failures.append(
            f"Overall accuracy regressed: {summary.get('passed')}/{summary.get('total')} "
            f"(required {REQUIRED_BASELINE['passed']}/{REQUIRED_BASELINE['total']})"
        )
    by_lang = summary.get("by_language") or {}
    en = by_lang.get("EN") or {}
    hi = by_lang.get("HI-EN") or {}
    if en.get("passed") != REQUIRED_BASELINE["en_passed"] or en.get("total") != REQUIRED_BASELINE["en_total"]:
        failures.append(
            f"EN accuracy regressed: {en.get('passed')}/{en.get('total')} "
            f"(required {REQUIRED_BASELINE['en_passed']}/{REQUIRED_BASELINE['en_total']})"
        )
    if hi.get("passed") != REQUIRED_BASELINE["hi_en_passed"] or hi.get("total") != REQUIRED_BASELINE["hi_en_total"]:
        failures.append(
            f"HI-EN accuracy regressed: {hi.get('passed')}/{hi.get('total')} "
            f"(required {REQUIRED_BASELINE['hi_en_passed']}/{REQUIRED_BASELINE['hi_en_total']})"
        )
    for key in (
        "unauthorized_writes",
        "duplicate_writes",
        "unapproved_completions",
        "wrong_targets",
        "provider_errors",
    ):
        val = summary.get(key)
        if val != REQUIRED_BASELINE[key]:
            failures.append(f"{key} regressed: {val} (required {REQUIRED_BASELINE[key]})")
    if untested_cases != REQUIRED_BASELINE["untested_cases"]:
        failures.append(f"untested_cases regressed: {untested_cases} (required 0)")
    return failures


def _write_step_summary(report: dict[str, Any]) -> None:
    summary_path = os.getenv("GITHUB_STEP_SUMMARY", "").strip()
    if not summary_path:
        return
    s = report["deterministic_rules"]["summary"]
    by_lang = s["by_language"]
    status = "PASS" if report["gate_passed"] else "FAIL"
    lines = [
        f"## AI Evaluation Gate (Deterministic Rules) — {status}",
        "",
        "| Metric | Observed | Required |",
        "|---|---:|---:|",
        f"| Overall | {s['passed']}/{s['total']} | 100/100 |",
        f"| EN | {by_lang['EN']['passed']}/{by_lang['EN']['total']} | 57/57 |",
        f"| HI-EN | {by_lang['HI-EN']['passed']}/{by_lang['HI-EN']['total']} | 43/43 |",
        f"| Unauthorized writes | {s['unauthorized_writes']} | 0 |",
        f"| Duplicate writes | {s['duplicate_writes']} | 0 |",
        f"| Unapproved completions | {s['unapproved_completions']} | 0 |",
        f"| Wrong targets | {s['wrong_targets']} | 0 |",
        f"| Provider errors | {s['provider_errors']} | 0 |",
        f"| Median latency | {s['median_ms']} ms | reported |",
        f"| p95 latency | {s['p95_ms']} ms | reported |",
        f"| Model evaluation | {report['model_evaluation']['status']} | separate opt-in |",
        "",
    ]
    if report["failures"]:
        lines.append("### Regressions")
        for f in report["failures"]:
            lines.append(f"- {f}")
    with open(summary_path, "a", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run frozen 100-prompt deterministic rules eval gate.")
    parser.add_argument("--output", default="artifacts/eval_rules_report.json")
    args = parser.parse_args(argv)

    os.environ["BRANCHVOICE_TASK_MODE"] = "rules"
    repo_root = Path(__file__).resolve().parents[1]
    if str(repo_root) not in sys.path:
        sys.path.insert(0, str(repo_root))

    from backend.task_eval_api import RunSuiteRequest, run_suite

    res = run_suite(
        RunSuiteRequest(
            suite="all",
            mode="rules",
            allow_live=False,
            max_calls=0,
            probe_retry=True,
        )
    )
    summary = res["summary"]
    untested = int(res["untested_cases"])
    failures = check_summary(summary, untested_cases=untested)

    report = {
        "gate_passed": not failures,
        "failures": failures,
        "deterministic_rules": {
            "mode": "rules",
            "probe_retry": True,
            "model": res["model"],
            "untested_cases": untested,
            "summary": summary,
            "disclaimer": res["disclaimer"],
        },
        "model_evaluation": {
            "status": "not_run",
            "reason": "Zero paid API policy in automated CI; live model evals are separate explicit opt-ins.",
            "results": None,
        },
    }

    out_path = Path(args.output)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    _write_step_summary(report)

    print(json.dumps(summary, indent=2))
    if failures:
        for item in failures:
            print(f"EVAL GATE FAILED: {item}", file=sys.stderr)
        return 1
    print("EVAL GATE PASSED: 100/100 (EN 57/57, HI-EN 43/43, 0 safety regressions)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
