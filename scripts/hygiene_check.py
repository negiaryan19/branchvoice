"""Defensive repository hygiene, workflow safety, Docker, and log-redaction checks."""

from __future__ import annotations

from pathlib import Path
import re
import subprocess
import sys

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

SECRET_PATTERNS = (
    ("anthropic_key", re.compile(r"sk-ant-[A-Za-z0-9_-]{16,}")),
    ("groq_key", re.compile(r"gsk_[A-Za-z0-9_-]{16,}")),
    ("github_token", re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}")),
    ("aws_access_key", re.compile(r"AKIA[0-9A-Z]{16}")),
    ("private_key", re.compile(r"BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY")),
)
FORBIDDEN_TRACKED = re.compile(
    r"(?:^|/)(?:\.env(?:\.(?!example$|cloud\.example$).*)?|.*\.sqlite3(?:-.*)?|.*\.pem|.*\.key)$"
)
UNPINNED_ACTION_RE = re.compile(
    r"""^\s*(?:-\s*)?uses:\s*['"]?([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*)@([^\s#'"]+)['"]?"""
)
FULL_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
KNOWN_SYNTHETIC_TOKENS = {
    "tests/test_phase4_agent.py": ("sk-ant-api03-1234567890abcdef",),
    "scripts/hygiene_check.py": (
        "sk-ant-api03-secretvalue1234567890",
        "gsk_samplefake123456789012",
    ),
}
ALLOWED_SCAN_FILENAMES = {
    "Dockerfile",
    "Makefile",
    ".dockerignore",
    ".gitignore",
    ".env.example",
    ".env.cloud.example",
}
TEXT_SUFFIXES = {
    ".py",
    ".ts",
    ".tsx",
    ".js",
    ".mjs",
    ".json",
    ".yml",
    ".yaml",
    ".toml",
    ".ini",
    ".md",
    ".txt",
    ".conf",
    ".sh",
    ".css",
    ".html",
}


def _tracked_files() -> list[str]:
    out = subprocess.check_output(["git", "ls-files"], cwd=REPO_ROOT, text=True)
    return [line.strip() for line in out.splitlines() if line.strip()]


def check_tracked_files(files: list[str]) -> list[str]:
    errors: list[str] = []
    for rel in files:
        if FORBIDDEN_TRACKED.search(rel):
            errors.append(f"Forbidden tracked secret/DB file: {rel}")
        path = REPO_ROOT / rel
        if not path.is_file():
            continue
        if path.suffix.lower() not in TEXT_SUFFIXES and path.name not in ALLOWED_SCAN_FILENAMES:
            continue
        try:
            content = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        for synthetic in KNOWN_SYNTHETIC_TOKENS.get(rel, ()):
            content = content.replace(synthetic, "")
        for label, pat in SECRET_PATTERNS:
            if pat.search(content):
                errors.append(f"Potential secret ({label}) matched in tracked file: {rel}")
    return errors


def check_workflows() -> list[str]:
    errors: list[str] = []
    wf_dir = REPO_ROOT / ".github" / "workflows"
    if not wf_dir.is_dir():
        return ["Missing .github/workflows directory"]
    for wf in sorted(wf_dir.glob("*.y*ml")):
        text = wf.read_text(encoding="utf-8")
        rel = wf.relative_to(REPO_ROOT)
        if "pull_request_target" in text:
            errors.append(f"{rel}: forbidden pull_request_target trigger")
        if re.search(r"permissions:\s*write-all", text):
            errors.append(f"{rel}: forbidden write-all permissions")
        if "permissions:" not in text:
            errors.append(f"{rel}: missing explicit permissions block")
        if "timeout-minutes:" not in text:
            errors.append(f"{rel}: missing explicit timeout-minutes")
        for idx, line in enumerate(text.splitlines(), start=1):
            m = UNPINNED_ACTION_RE.match(line)
            if m:
                action, ref = m.group(1), m.group(2)
                if not FULL_SHA_RE.match(ref):
                    errors.append(f"{rel}:{idx}: unpinned action {action}@{ref} (must pin 40-char commit SHA)")
    return errors


def check_docker_hygiene() -> list[str]:
    errors: list[str] = []
    di = REPO_ROOT / ".dockerignore"
    if not di.is_file():
        errors.append("Missing .dockerignore")
    else:
        ditext = di.read_text(encoding="utf-8")
        for entry in (".env", "frontend/node_modules", ".git"):
            if entry not in ditext:
                errors.append(f".dockerignore missing required entry: {entry}")
    fe_df = REPO_ROOT / "frontend" / "Dockerfile"
    if fe_df.is_file() and "npm ci" not in fe_df.read_text(encoding="utf-8"):
        errors.append("frontend/Dockerfile must use npm ci for reproducible builds")
    be_df = REPO_ROOT / "backend" / "cloud" / "Dockerfile"
    if be_df.is_file() and "backend/sentinel.py" not in be_df.read_text(encoding="utf-8"):
        errors.append("backend/cloud/Dockerfile missing backend/sentinel.py copy")
    return errors


def check_log_redaction() -> list[str]:
    from backend.cloud.logging_utils import redact_text, redact_value

    errors: list[str] = []
    samples = {
        "api_key": "sk-ant-api03-secretvalue1234567890",
        "authorization": "Bearer eyJhbGciOiJIUzI1NiJ9.secret.sig",
        "database_url": "postgresql+psycopg://admin:supersecret@db:5432/bv",
        "note": "err postgresql+psycopg://admin:leakpass@pg/db and Bearer tok_abc123",
    }
    redacted = redact_value(samples)
    serialized = str(redacted)
    for secret in ("secretvalue1234567890", "eyJhbGciOiJIUzI1NiJ9", "supersecret", "leakpass", "tok_abc123"):
        if secret in serialized:
            errors.append(f"Log redaction failed to mask sample secret: {secret[:8]}...")
    raw_msg = redact_text("token gsk_samplefake123456789012")
    if "gsk_samplefake123456789012" in raw_msg:
        errors.append("Log redaction failed to mask Groq-format token")
    for sample in (
        "REDIS_URL=redis://:redispw99@redis:6379/0",
        "REDIS_URL=rediss://bv:redisuserpw@cache:6380/0",
    ):
        cleaned = redact_text(sample)
        if "redispw99" in cleaned or "redisuserpw" in cleaned:
            errors.append("Log redaction failed to mask Redis URL password")
    return errors


def main() -> int:
    errors: list[str] = []
    errors.extend(check_tracked_files(_tracked_files()))
    errors.extend(check_workflows())
    errors.extend(check_docker_hygiene())
    errors.extend(check_log_redaction())
    if errors:
        for err in errors:
            print(f"HYGIENE FAILED: {err}", file=sys.stderr)
        return 1
    print("HYGIENE OK: secrets, workflows, Docker config, and log redaction passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
