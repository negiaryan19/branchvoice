"""Deterministic cleanup and allowlisted intent extraction for voice input."""
from __future__ import annotations

import json
import os
import re
import unicodedata
from functools import lru_cache
from pathlib import Path
from typing import Any

DEFAULT_ALIASES_PATH = Path(__file__).resolve().parents[2] / "config" / "aliases.json"
VOICE_ACTIONS = {
    "unknown",
    "run_docker_check",
    "git_status",
    "git_diff",
    "check_ports",
    "list_files",
    "open_app",
    "organize_files",
    "mcp_github_pr",
}


def _phrase_pattern(phrase: str) -> re.Pattern[str]:
    words = [re.escape(word) for word in phrase.split()]
    return re.compile(r"(?<!\w)" + r"\s+".join(words) + r"(?!\w)", re.IGNORECASE)


@lru_cache(maxsize=8)
def load_aliases(path_value: str | None = None) -> dict[str, Any]:
    """Load a small local dictionary. An env override can point to a private file."""
    configured = path_value or os.environ.get("BRANCHVOICE_ALIASES_FILE", "")
    path = Path(configured).expanduser() if configured else DEFAULT_ALIASES_PATH
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise RuntimeError(f"Voice aliases could not be loaded from {path}") from exc
    if not isinstance(value, dict) or value.get("version") != 1:
        raise RuntimeError("Voice aliases must use schema version 1")
    for key in ("fillers", "aliases", "targets"):
        if not isinstance(value.get(key), list if key == "fillers" else dict):
            raise RuntimeError(f"Voice aliases field {key!r} has an invalid type")
    return value


def clean_transcript(raw_text: str, dictionary: dict[str, Any] | None = None) -> str:
    """Remove configured filler tokens and normalize known technical phrases."""
    dictionary = dictionary or load_aliases()
    value = unicodedata.normalize("NFKC", raw_text).strip()
    for filler in sorted(dictionary["fillers"], key=len, reverse=True):
        value = _phrase_pattern(str(filler)).sub(" ", value)
    for spoken, canonical in sorted(dictionary["aliases"].items(), key=lambda item: len(item[0]), reverse=True):
        value = _phrase_pattern(str(spoken)).sub(lambda _: str(canonical), value)
    value = re.sub(r"[,;:]\s*([.!?])", r"\1", value)
    value = re.sub(r"\s+([,.;:!?])", r"\1", value)
    value = re.sub(r"([,.;:!?])(?:\s*\1)+", r"\1", value)
    return re.sub(r"\s+", " ", value).strip(" ,")


def _contains(text: str, *phrases: str) -> bool:
    return any(_phrase_pattern(phrase).search(text) for phrase in phrases)


def _resolve_target(text: str, dictionary: dict[str, Any]) -> str | None:
    for spoken, target in sorted(dictionary["targets"].items(), key=lambda item: len(item[0]), reverse=True):
        if _phrase_pattern(str(spoken)).search(text):
            return str(target)
    return None


def structure_intent(clean_text: str, dictionary: dict[str, Any] | None = None) -> dict[str, Any]:
    """Map speech to a small action vocabulary without generating shell input."""
    dictionary = dictionary or load_aliases()
    lowered = clean_text.casefold()
    target = _resolve_target(clean_text, dictionary)
    action = "unknown"
    command: str | None = None
    params: dict[str, Any] = {"source": "voice"}

    wants_run = _contains(lowered, "run", "chalao", "chala do", "execute", "check karo")
    if _contains(lowered, "pull request", "pr") and _contains(lowered, "create", "banao", "bana do", "draft"):
        action = "mcp_github_pr"
    elif _contains(lowered, "pytest", "backend test", "backend tests", "test suite") and wants_run:
        action = "run_docker_check"
        if _contains(lowered, "backend"):
            command = "pytest tests/backend -q"
            params["scope"] = "backend"
        else:
            command = "pytest -q"
            params["scope"] = "repository"
    elif _contains(lowered, "git status", "repo status", "repository status"):
        action = "git_status"
        command = "git status --short --branch"
    elif _contains(lowered, "git diff", "diff dekho", "changes dikhao"):
        action = "git_diff"
        command = "git diff --stat"
    elif _contains(lowered, "check ports", "port check", "listening ports"):
        action = "check_ports"
        command = "lsof -nP -iTCP -sTCP:LISTEN"
    elif _contains(lowered, "list files", "files dikhao", "folder dikhao"):
        action = "list_files"
    elif _contains(lowered, "open app", "app kholo"):
        action = "open_app"
    elif _contains(lowered, "organize files", "move files", "delete files", "files hatao"):
        action = "organize_files"

    if action not in VOICE_ACTIONS:  # defensive guard for future edits
        action, command = "unknown", None
    return {"action": action, "target": target, "command": command, "params": params}


def build_voice_intent(raw_text: str) -> dict[str, Any]:
    dictionary = load_aliases()
    clean_text = clean_transcript(raw_text, dictionary)
    return {"raw_text": raw_text.strip(), "clean_text": clean_text, **structure_intent(clean_text, dictionary)}
