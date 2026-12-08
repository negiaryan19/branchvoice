"""Read Git state without changing refs, the index, or the working tree."""
import hashlib
import json
import os
import stat
import subprocess
from pathlib import Path


class Problem(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


GIT_ENV = {
    "PATH": os.environ.get("PATH", os.defpath), "LC_ALL": "C",
    "GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0",
    "GIT_NO_LAZY_FETCH": "1", "GIT_ALLOW_PROTOCOL": "",
    "HOME": str(Path.home()),
    **{k: os.environ[k] for k in ("XDG_CONFIG_HOME", "GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM") if k in os.environ},
}


class Repository:
    def __init__(self, path):
        candidate = Path(path).expanduser()
        if not path.strip() or not candidate.is_absolute() or not candidate.is_dir():
            raise Problem("Enter an absolute path to an existing local Git working tree.")
        self.root = candidate.resolve()
        self.options = ["-c", "core.fsmonitor=false", "-c", "core.hooksPath=" + os.devnull,
                        "-c", "core.untrackedCache=false", "-c", "color.ui=false"]
        if self.git("rev-parse", "--is-inside-work-tree", optional=True).strip() != b"true":
            raise Problem("This folder is not inside a Git working tree.")
        self.root = Path(os.fsdecode(self.git("rev-parse", "--show-toplevel").rstrip(b"\n"))).resolve()
        # Repository-defined clean/process filters can otherwise execute programs on inspection.
        keys = self.git("config", "--name-only", "--get-regexp", r"^filter\..*\.(clean|process|required)$",
                        optional=True).decode().splitlines()
        for key in keys:
            self.options.extend(["-c", key + ("=false" if key.endswith(".required") else "=")])

    def git(self, *args, optional=False):
        try:
            p = subprocess.run(["git", *self.options, "-C", str(self.root), *args],
                               env=GIT_ENV, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise Problem(f"Git could not complete the inspection: {exc}") from exc
        if p.returncode and not optional:
            raise Problem(p.stderr.decode(errors="replace").strip() or "Git could not inspect this revision.")
        return p.stdout if not p.returncode else b""

    def revision(self, ref):
        if not ref or ref.startswith("-") or any(ord(c) < 32 for c in ref):
            return None
        value = self.git("rev-parse", "--verify", "--end-of-options", ref + "^{commit}", optional=True)
        return value.decode().strip() or None

    def identity(self):
        commit = self.revision("HEAD")
        if not commit:
            raise Problem("This repository needs a first commit before it can be compared.")
        branch = self.git("symbolic-ref", "--short", "-q", "HEAD", optional=True).decode().strip()
        dirty = bool(self.git("status", "--porcelain=v1", "-z", "--untracked-files=normal",
                              "--ignore-submodules=dirty"))
        return {"repo": str(self.root), "branch": branch or "(detached HEAD)", "commit": commit, "dirty": dirty}

    def inspect(self, base, working):
        state = self.identity()
        if not base:
            remote = self.git("symbolic-ref", "--short", "-q", "refs/remotes/origin/HEAD",
                              optional=True).decode().strip()
            base = next((ref for ref in [remote, "main", "master", "HEAD"] if self.revision(ref)), "HEAD")
        base_id = self.revision(base)
        if not base_id:
            raise Problem("The comparison base must name a commit available in this local repository.")
        anchor = self.git("merge-base", base_id, state["commit"], optional=True).decode().strip()
        if not anchor:
            raise Problem("This base and HEAD have no common ancestor in the local history.")
        revisions = [anchor] if working else [anchor, state["commit"]]
        options = ["--no-ext-diff", "--no-textconv", "--no-renames", "--ignore-submodules=dirty"]
        names = self.git("diff", *options, "--name-status", "-z", *revisions, "--").split(b"\0")
        files = {}
        for code, name in zip(names[0:-1:2], names[1:-1:2]):
            path = name.decode(errors="replace")
            files[path] = {"path": path, "status": code.decode(), "added": None, "removed": None}
        for item in self.git("diff", *options, "--numstat", "-z", *revisions, "--").split(b"\0"):
            if item:
                a, d, raw = item.split(b"\t", 2)
                path = raw.decode(errors="replace")
                if path in files and a.isdigit() and d.isdigit():
                    files[path].update(added=int(a), removed=int(d))
        if working:
            for raw in self.git("ls-files", "--others", "--exclude-standard", "-z").split(b"\0"):
                if raw:
                    name = raw.decode(errors="replace")
                    files[name] = {"path": name, "status": "?", "added": None, "removed": None}
        subjects = self.git("log", "--no-show-signature", "--no-merges", "--max-count=3",
                            "--format=%s", f"{anchor}..{state['commit']}", "--").decode(errors="replace").splitlines()
        return {**state, "subjects": subjects, "name": self.root.name, "base": base, "base_commit": base_id,
                "merge_base": anchor, "include_working": working, "files": sorted(files.values(), key=lambda f: f["path"])}

    def snapshot(self, destination=None):
        """Fingerprint actual inputs and optionally copy the same bytes to an isolated run tree."""
        paths = self.git("ls-files", "-z", "--cached", "--others", "--exclude-standard").split(b"\0")
        manifest = hashlib.sha256()
        for raw in sorted(set(paths) - {b""}):
            rel = Path(os.fsdecode(raw))
            if rel.is_absolute() or ".." in rel.parts or ".git" in rel.parts:
                raise Problem("Invalid repository entry.")
            src = self.root / rel
            # Git can still list tracked children of a directory replaced by a symlink.
            if src.parent.resolve() != src.parent:
                continue
            try:
                mode = src.lstat().st_mode
            except (FileNotFoundError, NotADirectoryError):
                continue
            dst = destination / rel if destination else None
            if dst:
                if dst.parent.resolve() != dst.parent:
                    raise Problem("A path changed during the snapshot. Review the repository again.", 409)
                dst.parent.mkdir(parents=True, exist_ok=True)
            if stat.S_ISLNK(mode):
                target = os.readlink(src)
                content_id = hashlib.sha256(os.fsencode(target)).hexdigest()
                kind = "link"
                if dst:
                    dst.symlink_to(target)
            elif stat.S_ISREG(mode):
                digest = hashlib.sha256()
                fd = os.open(src, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
                with os.fdopen(fd, "rb") as reader:
                    if not stat.S_ISREG(os.fstat(reader.fileno()).st_mode):
                        raise Problem("The working tree changed during inspection. Try again.", 409)
                    if dst:
                        with dst.open("xb") as writer:
                            while block := reader.read(1024 * 1024):
                                writer.write(block)
                                digest.update(block)
                        dst.chmod(0o755 if mode & 0o111 else 0o644)
                    else:
                        digest = hashlib.file_digest(reader, "sha256")
                content_id = digest.hexdigest()
                kind = "exec" if mode & 0o111 else "file"
            else:
                raise Problem("Checks support regular files and symlinks. Use a diff-only draft for nested repositories, submodules, or special files.")
            manifest.update(json.dumps([os.fsdecode(raw), kind, content_id], ensure_ascii=True).encode() + b"\n")
        if destination:
            for directory, _, _ in os.walk(destination, followlinks=False):
                Path(directory).chmod(0o755)
        return manifest.hexdigest()
