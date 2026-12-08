import re
import shlex
import json
from .checks import log_text, matches, record
from .repository import Problem


LABELS = {"A": "Added", "D": "Deleted", "M": "Modified", "?": "Untracked", "T": "Type changed",
          "U": "Unmerged"}


def code(value):
    value = str(value).replace("\n", r"\n").replace("\r", r"\r")
    delimiter = "`" * (1 + max((len(x) for x in re.findall(r"`+", value)), default=0))
    return f"{delimiter} {value} {delimiter}" if "`" in value else f"{delimiter}{value}{delimiter}"


def summaries(row):
    # Quote only a terminal runner summary. Never derive a passing-test count from exit code.
    found = []
    for stream in (row["stdout"], row["stderr"]):
        lines = [line.strip().strip("=").strip() for line in log_text(stream).splitlines() if line.strip()]
        if not lines:
            continue
        if re.fullmatch(r"(?:OK|FAILED)(?: \([a-zA-Z_ =0-9,]+\))?", lines[-1]):
            ran = next((x for x in reversed(lines[:-1]) if re.fullmatch(r"Ran \d+ tests? in [\d.]+s", x)), None)
            if ran:
                found.append(ran + " · " + lines[-1])
        elif re.fullmatch(r"\d+ (?:passed|failed|skipped|errors?|xfailed|xpassed|deselected|warnings?)(?:, \d+ (?:passed|failed|skipped|errors?|xfailed|xpassed|deselected|warnings?))* in [\d.]+s(?: \([^)]*\))?", lines[-1]):
            found.append(lines[-1])
    return found


def draft(repo, state, run_id):
    files = state["files"]
    scope = "Committed changes only"
    if state["include_working"]:
        scope = "Includes uncommitted working-tree changes" if state["dirty"] else "Working tree is clean"
    parts = ["## Summary", "", f"- Compare {code(state['branch'])} at {code(state['commit'][:12])} against "
             f"{code(state['base'])} (merge base {code(state['merge_base'][:12])}).",
             f"- {scope}. {len(files)} changed file{'s' if len(files) != 1 else ''}."]
    for subject in state["subjects"]:
        parts.append(f"- Commit subject: {code(subject)}.")
    if files:
        adds = sum(f["added"] or 0 for f in files)
        dels = sum(f["removed"] or 0 for f in files)
        parts.append(f"- Tracked text diff: +{adds} / −{dels} lines.")
    parts.extend(["", "## Changed Files", ""])
    for f in files:
        parts.append(f"- {code(f['path'])} — {LABELS.get(f['status'], f['status'])}")
    if not files:
        parts.append("No changed files in this comparison.")
    parts.extend(["", "## Checks", ""])
    if not run_id:
        parts.append("Check not run")
    else:
        row = record(run_id)
        if not row["started_at"] or row["status"] not in {"completed", "timed_out", "error", "runner_error"}:
            raise Problem("This run has no completed evidence.", 409)
        if not matches(repo, state, row):
            raise Problem("This run belongs to a different branch, revision or working tree. Use a matching run or draft from diff.", 409)
        cmd = shlex.join(json.loads(row["argv"]))
        if row["status"] == "completed":
            outcome = "Command succeeded" if row["exit_code"] == 0 else "Command failed"
            parts.append(f"- {outcome} (exit {row['exit_code']}): {code(cmd)}.")
            for line in summaries(row):
                parts.append(f"- Runner reported {code(line)}.")
        else:
            parts.append(f"- {code(cmd)}: {row['status'].replace('_', ' ')}. {row['detail']}")
        tree = "dirty working tree" if row["dirty"] else "clean working tree"
        parts.append(f"- Run {code(run_id)} · {code(row['commit_id'][:12])} · {tree}.")
    return {"markdown": "\n".join(parts) + "\n", "run_id": run_id}
