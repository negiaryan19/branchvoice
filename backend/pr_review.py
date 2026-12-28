"""Local, read-only patch preview. Only paths returned by the chosen comparison are accepted."""
import subprocess
import threading

from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict, Field

from .repository import GIT_ENV, Problem, Repository

router = APIRouter()
LIMIT = 120_000


class Selection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    path: str = Field(min_length=1, max_length=8192)
    base: str = Field(min_length=1, max_length=512)
    include_working: bool
    commit: str = Field(min_length=1, max_length=64)
    merge_base: str = Field(min_length=1, max_length=64)
    file: str = Field(min_length=1, max_length=8192)


@router.post("/api/pr/patch")
def patch(body: Selection):
    repo = Repository(body.path)
    state = repo.inspect(body.base, body.include_working)
    if (state["commit"], state["merge_base"]) != (body.commit, body.merge_base):
        raise Problem("The comparison changed. Refresh the repository.", 409)
    entry = next((f for f in state["files"] if f["path"] == body.file), None)
    if not entry or "\x00" in body.file or "\ufffd" in body.file:
        raise Problem("File unavailable in this comparison. Refresh the repository.", 409)
    if entry["status"] == "?":
        return {"patch": "", "note": "Untracked file. Its contents stay hidden until you stage it in Git."}
    if entry["added"] is None:
        return {"patch": "", "note": "Binary file. No text preview available."}
    revisions = [state["merge_base"]]
    if not body.include_working:
        revisions.append(state["commit"])
    cmd = ["git", *repo.options, "-C", str(repo.root), "--literal-pathspecs", "diff",
           "--no-color", "--no-ext-diff", "--no-textconv", "--no-renames",
           "--ignore-submodules=dirty", "--unified=3", *revisions, "--", body.file]
    # Stop reading very large patches without allocating the entire output.
    try:
        with subprocess.Popen(cmd, env=GIT_ENV, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL) as proc:
            timer = threading.Timer(15, proc.kill)
            timer.start()
            try:
                assert proc.stdout is not None
                data = proc.stdout.read(LIMIT + 1)
                if len(data) > LIMIT:
                    proc.kill()
                if proc.wait() and len(data) <= LIMIT:
                    raise Problem("Git could not preview this file. Try refreshing.", 409)
            finally:
                timer.cancel()
    except OSError as exc:
        raise Problem("Unable to start Git for this preview.") from exc
    clipped = len(data) > LIMIT
    content = data[:LIMIT].decode("utf-8", errors="replace")
    return {
        "patch": content,
        "note": (
            "Preview limited to 120 KB."
            if clipped
            else ("" if content else "The changes have moved. Refresh the repository.")
        ),
    }
