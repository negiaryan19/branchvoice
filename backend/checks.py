"""Preview, authorize once, run on a captured tree, and retain its evidence."""
import json
import os
import re
import shlex
import shutil
import subprocess
import threading
from types import SimpleNamespace
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .repository import Problem, Repository
from .storage import DATA, DEMO, connect, demo_command, saved_command


def now():
    return datetime.now(timezone.utc)


def docker_client():
    binary = shutil.which("docker")
    if binary:
        for path in (Path.home() / ".docker/run/docker.sock", Path("/var/run/docker.sock")):
            if path.is_socket():
                # Pin a local Unix socket even if the user's active Docker context is remote.
                return [binary, "--host", f"unix://{path}"]
    return None


def runner_for(repo, argv):
    if repo == DEMO and argv and argv[:-1] == demo_command()[:-1] and argv[-1] in ("pass", "fail", "skip"):
        return {"available": True, "kind": "fixture", "label": "Built-in demo runner", "image": None}
    docker = docker_client()
    image = os.environ.get("BRANCHVOICE_IMAGE", "python:3.12-slim")
    unavailable = {"available": False, "kind": "unavailable", "label": "Isolation unavailable", "image": None}
    if not docker:
        return {**unavailable, "reason": "A local Docker engine is required for repository checks. Diff-only drafting is available."}
    try:
        found = subprocess.run([*docker, "image", "inspect", "--format", "{{.Id}}", "--", image],
                               capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        found = None
    if not found or found.returncode or not re.fullmatch(r"sha256:[0-9a-f]{64}", found.stdout.strip()):
        return {**unavailable, "reason": f"Start the local Docker engine and install the runner image {image}. Diff-only drafting is available."}
    return {"available": True, "kind": "docker", "label": "Isolated local Docker", "image": found.stdout.strip()}


def record(run_id):
    with connect() as db:
        row = db.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
    if not row:
        raise Problem("Run not found.", 404)
    return dict(row)


def log_bytes(value):
    return value if isinstance(value, bytes) else value.encode()


def log_text(value):
    return log_bytes(value).decode("utf-8", errors="backslashreplace")


def present(row, logs=False):
    result = {k: row[k] for k in ("id", "repo", "branch", "commit_id", "cwd", "runner", "image",
                                  "created_at", "started_at", "finished_at", "status", "exit_code", "detail")}
    result["dirty"] = bool(row["dirty"])
    result["argv"] = json.loads(row["argv"])
    result["command"] = shlex.join(result["argv"])
    if logs:
        result.update(stdout=log_text(row["stdout"]), stderr=log_text(row["stderr"]))
    return result


def history(repo):
    with connect() as db:
        rows = db.execute("""SELECT id, branch, commit_id, dirty, status, exit_code, started_at
                             FROM runs WHERE repo=? AND started_at IS NOT NULL
                             ORDER BY started_at DESC LIMIT 20""", (str(repo),)).fetchall()
    return [dict(row) for row in rows]


def preview(repo):
    argv = saved_command(repo.root)
    if not argv:
        raise Problem("Save a check for this repository first.")
    runner = runner_for(repo.root, argv)
    if not runner["available"]:
        raise Problem(runner["reason"], 409)
    state = repo.identity()
    fingerprint = repo.snapshot()
    run_id = uuid.uuid4().hex
    cwd = str(DATA / "work" / run_id) if runner["kind"] == "fixture" else "/workspace"
    with connect() as db:
        db.execute("""INSERT INTO runs(id, repo, branch, commit_id, dirty, fingerprint, argv,
                      cwd, runner, image, created_at, status) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                   (run_id, str(repo.root), state["branch"], state["commit"], state["dirty"], fingerprint,
                    json.dumps(argv), cwd, runner["kind"], runner["image"], now().isoformat(), "awaiting_approval"))
    return present(record(run_id))


def docker_command(client, row, snapshot, argv):
    return [*client, "run", "--rm", "--pull=never", "--name", "branchvoice-" + row["id"],
            "--network=none", "--read-only", "--cap-drop=ALL", "--security-opt=no-new-privileges",
            "--memory=512m", "--pids-limit=128", "--cpus=1", "--user=65534:65534",
            "--tmpfs", "/tmp:rw,nosuid,nodev,size=96m", "-e", "HOME=/tmp", "-e", "PYTHONDONTWRITEBYTECODE=1",
            "--volume", f"{snapshot}:/workspace:ro", "--workdir", "/workspace",
            "--entrypoint", argv[0], row["image"], *argv[1:]]


def stream_process(cmd, cwd, env, on_output, timeout=90):
    """Capture both streams while forwarding bounded chunks to durable event storage."""
    process = subprocess.Popen(
        cmd, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    chunks = {"stdout": [], "stderr": []}
    callback_failed = threading.Event()

    def reader(name, pipe):
        try:
            while block := pipe.read(4096):
                chunks[name].append(block)
                try:
                    on_output(name, block)
                except Exception:  # execution may continue, but evidence cannot be certified
                    callback_failed.set()
        finally:
            pipe.close()

    threads = [
        threading.Thread(target=reader, args=("stdout", process.stdout), daemon=True),
        threading.Thread(target=reader, args=("stderr", process.stderr), daemon=True),
    ]
    for thread in threads:
        thread.start()
    try:
        return_code = process.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()
        for thread in threads:
            thread.join(timeout=2)
        raise subprocess.TimeoutExpired(
            cmd, timeout, output=b"".join(chunks["stdout"]), stderr=b"".join(chunks["stderr"])
        )
    for thread in threads:
        thread.join(timeout=2)
    if callback_failed.is_set():
        raise Problem("Live execution log could not be persisted.", 503)
    return SimpleNamespace(
        stdout=b"".join(chunks["stdout"]),
        stderr=b"".join(chunks["stderr"]),
        returncode=return_code,
    )


def approve(run_id, on_output=None):
    row = record(run_id)
    repo = Repository(row["repo"])
    argv = json.loads(row["argv"])
    with connect() as db:
        taken = db.execute("UPDATE runs SET status='preparing' WHERE id=? AND status='awaiting_approval'", (run_id,))
        if not taken.rowcount:
            raise Problem("This approval has already been used. Preview a new run.", 409)
    snapshot = DATA / "work" / run_id
    status, detail, stdout, stderr, exit_code = "error", "", b"", b"", None
    docker = None
    try:
        if now() - datetime.fromisoformat(row["created_at"]) > timedelta(minutes=10):
            raise Problem("This preview expired. Preview the check again.", 409)
        if saved_command(repo.root) != argv:
            raise Problem("The configured check changed. Review the new command.", 409)
        runner = runner_for(repo.root, argv)
        if runner["kind"] != row["runner"] or runner["image"] != row["image"]:
            raise Problem("The runner changed or is unavailable. Preview again or draft from diff.", 409)
        snapshot.mkdir(parents=True, mode=0o755)
        snapshot.chmod(0o755)
        fingerprint = repo.snapshot(snapshot)
        state = repo.identity()
        if (fingerprint, state["branch"], state["commit"], state["dirty"]) != (
            row["fingerprint"], row["branch"], row["commit_id"], bool(row["dirty"])
        ):
            raise Problem("The branch or working tree changed since preview. Review a fresh run.", 409)
        if runner["kind"] == "fixture":
            data_file = snapshot / "forecast.json"
            if data_file.is_symlink() or not data_file.is_file():
                raise Problem("The demo needs a regular forecast.json file.")
            cmd, cwd = argv, snapshot
            env = {"PATH": os.defpath, "LC_ALL": "C", "PYTHONIOENCODING": "utf-8"}
        else:
            docker = docker_client()
            if not docker:
                raise Problem("Isolation unavailable. Generate a diff-only draft instead.", 409)
            cmd, cwd, env = docker_command(docker, row, snapshot, argv), DATA, None
        with connect() as db:
            db.execute("UPDATE runs SET status='running', started_at=? WHERE id=?", (now().isoformat(), run_id))
        result = (
            stream_process(cmd, cwd, env, on_output)
            if on_output is not None
            else subprocess.run(cmd, cwd=cwd, env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=90)
        )
        stdout, stderr, exit_code = result.stdout, result.stderr, result.returncode
        if docker and exit_code in (125, 126, 127):
            status, detail = "runner_error", "Docker or the configured executable returned a runner error. Inspect stderr."
        else:
            status = "completed"
    except subprocess.TimeoutExpired as exc:
        stdout, stderr = exc.stdout or b"", exc.stderr or b""
        status, detail = "timed_out", "Stopped after the 90-second check limit."
    except Problem as exc:
        status, detail = "invalidated", str(exc)
        raise
    except OSError as exc:
        detail = str(exc)
    finally:
        if docker and status != "completed":
            try:
                subprocess.run([*docker, "rm", "-f", "branchvoice-" + run_id], capture_output=True, timeout=8)
            except (OSError, subprocess.TimeoutExpired):
                pass
        shutil.rmtree(snapshot, ignore_errors=True)
        with connect() as db:
            db.execute("""UPDATE runs SET status=?, finished_at=?, exit_code=?, stdout=?, stderr=?, detail=?
                          WHERE id=?""", (status, now().isoformat(), exit_code, stdout, stderr, detail, run_id))
    return present(record(run_id), logs=True)


def matches(repo, state, row):
    if row["repo"] != str(repo.root) or row["commit_id"] != state["commit"] or row["branch"] != state["branch"]:
        return False
    if not state["include_working"]:
        return not row["dirty"]
    return bool(row["dirty"]) == state["dirty"] and repo.snapshot() == row["fingerprint"]
