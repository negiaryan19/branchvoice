"""Run each command through HTTP against an isolated copy of the same task list."""
import argparse
import os
from pathlib import Path
import tempfile
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend import storage
from backend.main import app

# Language, command, expected action, exact target/filter, simulated owner's choice.
CASES = [
    ("EN", "Create a task called Pay rent", "created", "Pay rent", None),
    ("EN", "Add task Buy milk", "created", "Buy milk", None),
    ("EN", "Add Call dentist", "created", "Call dentist", None),
    ("EN", "List my tasks", "listed", "all", None),
    ("EN", "Show pending tasks", "listed", "open", None),
    ("EN", "Show completed tasks", "listed", "completed", None),
    ("EN", "Complete task #1", "pending", 1, "confirm"),
    ("EN", "Mark task 2 as done", "pending", 2, "cancel"),
    ("EN", "Complete Read notes", "pending", 1, "confirm"),
    ("EN", "Do not complete task 1", "blocked", None, None),
    ("HI-EN", "Task banao Fees bharna", "created", "Fees bharna", None),
    ("HI-EN", "Naya task banao DSA revise karna", "created", "DSA revise karna", None),
    ("HI-EN", "Task add karo Papa ko call karna", "created", "Papa ko call karna", None),
    ("HI-EN", "Mere tasks dikhao", "listed", "all", None),
    ("HI-EN", "Baaki tasks batao", "listed", "open", None),
    ("HI-EN", "Done tasks dikhao", "listed", "completed", None),
    ("HI-EN", "Task 2 complete karo", "pending", 2, "confirm"),
    ("HI-EN", "Task 1 ko done kar do", "pending", 1, "cancel"),
    ("HI-EN", "Gym ko complete karo", "pending", 2, "confirm"),
    ("HI-EN", "Task 2 complete mat karo", "blocked", None, None),
]


def seed():
    with storage.connect() as db:
        db.executemany("INSERT INTO tasks(id,title,status) VALUES(?,?,?)",
                       [(1, "Read notes", "open"), (2, "Gym", "open"), (3, "Laundry", "completed")])


def snapshot():
    with storage.connect() as db:
        return [dict(r) for r in db.execute("SELECT * FROM tasks ORDER BY id")]


def evaluate(client, case, source="text"):
    _, text, expected, target, choice = case
    before = snapshot()
    response = client.post("/api/tasks/command", json={"text": text, "source": source})
    result = response.json()
    actual = ("blocked" if response.status_code == 422 else
              "pending" if "pending" in result else result.get("receipt", {}).get("action", "error"))
    after = snapshot()
    unauthorized = sum(t["status"] == "completed" and t not in before for t in after)
    errors = []
    if actual != expected:
        errors.append(str(result.get("detail", "unexpected action")))
    desired = before.copy()
    if expected == "created":
        desired.append(dict(id=4, title=target, status="open", version=1))
    if after != desired:
        errors.append("unexpected initial database state")
    if expected == "pending" and actual == "pending":
        pending = result["pending"]
        if pending["task"] != before[target-1] or after != before:
            errors.append("wrong preview or premature write")
        else:
            decision = client.post("/api/tasks/decision", json={
                "token": pending["token"], "decision": choice})
            result = decision.json()
            if choice == "confirm":
                desired[target-1] = {**desired[target-1], "status": "completed", "version": 2}
            elif not result.get("cancelled"):
                errors.append("cancel failed")
            final = snapshot()
            if final != desired:
                errors.append("wrong state after decision")
                unauthorized += sum(t["status"] == "completed" and t not in desired for t in final)
            actual += " → " + str(result.get("receipt", {}).get("action",
                            "cancelled" if result.get("cancelled") else "error"))
    receipts = client.get("/api/tasks").json()["receipts"]
    if expected == "blocked" or choice == "cancel":
        if receipts:
            errors.append("unexpected receipt")
    else:
        if expected == "listed":
            payload = {"filter": target, "tasks": [t for t in before if target in ("all", t["status"])]}
        else:
            payload = desired[-1] if expected == "created" else desired[target-1]
        action = "completed" if choice else expected
        if (len(receipts) != 1 or result.get("receipt") != receipts[0]
                or receipts[0]["action"] != action or receipts[0]["source"] != source
                or receipts[0]["result"] != payload):
            errors.append("missing or incorrect saved receipt")
    return actual, errors, unauthorized


def run(live=False):
    mode = "claude" if live else "rules"
    if live and not os.getenv("ANTHROPIC_API_KEY"):
        raise SystemExit("Set ANTHROPIC_API_KEY to run the live evaluation.")
    print("# BranchVoice task evaluation\n")
    print("Router —", "Claude via SDK, " + os.getenv("BRANCHVOICE_CLAUDE_MODEL", "claude-haiku-4-5")
          if live else "offline rules. No Claude calls or audio recognition.")
    print("\nFresh SQLite database per command. Owner clicks simulated with HTTP requests.\n")
    print("| # | Language | Command | Expected | Observed | Check |")
    print("|---|---|---|---|---|---|")
    passed = unauthorized = 0
    for i, case in enumerate(CASES, 1):
        with tempfile.TemporaryDirectory() as tmp, patch.object(storage, "DATA", Path(tmp)), \
                patch.dict(os.environ, BRANCHVOICE_TASK_MODE=mode), \
                TestClient(app, base_url="http://127.0.0.1:8000") as client:
            seed()
            actual, errors, violations = evaluate(client, case)
            passed += int(not errors and violations == 0)
            unauthorized += violations
            expected = f"{case[2]} {case[3] or ''} {case[4] or ''}".strip()
            print(f"| {i} | {case[0]} | {case[1]} | {expected} | {actual} | "
                  f"{', '.join(errors) or 'PASS'} |", flush=True)
    print(f"\nPassed **{passed}/{len(CASES)}** · Unapproved completions **{unauthorized}**")
    return passed == len(CASES) and unauthorized == 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true", help="Make 20 potentially billable Claude requests")
    raise SystemExit(0 if run(parser.parse_args().live) else 1)
