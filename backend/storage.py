import json
import os
import sqlite3
import sys
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA = Path(os.environ.get("BRANCHVOICE_DATA", ROOT / ".branchvoice")).expanduser().resolve()
DEMO = DATA / "demo" / "forecast-demo"
FIXTURE_CHECK = ROOT / "fixtures" / "check.py"

_DATA_OVERRIDE: ContextVar[Path | None] = ContextVar("branchvoice_data_override", default=None)


def current_data() -> Path:
    return _DATA_OVERRIDE.get() or DATA


@contextmanager
def use_data(path: Path):
    token = _DATA_OVERRIDE.set(Path(path))
    try:
        yield
    finally:
        _DATA_OVERRIDE.reset(token)


@contextmanager
def connect():
    db = sqlite3.connect(current_data() / "branchvoice.sqlite3", timeout=10)
    db.row_factory = sqlite3.Row
    try:
        with db:
            yield db
    finally:
        db.close()


def initialize():
    current_data().mkdir(mode=0o700, parents=True, exist_ok=True)
    with connect() as db:
        db.executescript("""
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS settings (
                repo TEXT PRIMARY KEY, executable TEXT NOT NULL, args TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS runs (
                id TEXT PRIMARY KEY, repo TEXT NOT NULL, branch TEXT NOT NULL,
                commit_id TEXT NOT NULL, dirty INTEGER NOT NULL, fingerprint TEXT NOT NULL,
                argv TEXT NOT NULL, cwd TEXT NOT NULL, runner TEXT NOT NULL,
                image TEXT, created_at TEXT NOT NULL, started_at TEXT, finished_at TEXT,
                status TEXT NOT NULL, exit_code INTEGER, stdout BLOB NOT NULL DEFAULT X'',
                stderr BLOB NOT NULL DEFAULT X'', detail TEXT NOT NULL DEFAULT ''
            );
            CREATE INDEX IF NOT EXISTS runs_repo ON runs(repo, created_at DESC);
        """)


def demo_command():
    return [sys.executable, "-I", "-S", str(FIXTURE_CHECK), "pass"]


def saved_command(repo):
    with connect() as db:
        row = db.execute("SELECT executable, args FROM settings WHERE repo=?", (str(repo),)).fetchone()
    if row:
        return [row["executable"], *json.loads(row["args"])]
    if repo == DEMO:
        return demo_command()
    return None
