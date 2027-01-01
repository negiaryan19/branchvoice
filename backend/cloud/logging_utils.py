"""Structured redacted JSON logging for local and cloud BranchVoice execution."""
from __future__ import annotations

import json
import logging
import re
import time
from typing import Any

SENSITIVE_KEYS = frozenset({
    "api_key",
    "anthropic_api_key",
    "groq_api_key",
    "authorization",
    "cookie",
    "set-cookie",
    "password",
    "secret",
    "token",
    "session_token",
    "approval_token",
    "access_token",
    "database_url",
    "redis_url",
})

_SECRET_PATTERNS = (
    re.compile(r"(sk-ant-[A-Za-z0-9_-]{8,})"),
    re.compile(r"(sk-[A-Za-z0-9_-]{16,})"),
    re.compile(r"(gsk_[A-Za-z0-9_-]{12,})"),
    re.compile(r"(gh[pousr]_[A-Za-z0-9]{16,})"),
    re.compile(r"(Bearer\s+)[A-Za-z0-9._~+/=-]+", re.IGNORECASE),
    re.compile(r"(postgresql(?:\+psycopg)?://[^:\s]+:)[^@\s]+(@)", re.IGNORECASE),
    re.compile(r"(rediss?://[^:\s/@]*:)[^@\s]+(@)", re.IGNORECASE),
)


def redact_text(value: str) -> str:
    result = value
    for pattern in _SECRET_PATTERNS:
        if pattern.groups == 2:
            result = pattern.sub(r"\1[REDACTED]\2", result)
        elif pattern.groups == 1 and pattern.pattern.startswith("(Bearer"):
            result = pattern.sub(r"\1[REDACTED]", result)
        else:
            result = pattern.sub("[REDACTED]", result)
    return result


def redact_value(value: Any, key: str = "") -> Any:
    if key.casefold() in SENSITIVE_KEYS:
        return "[REDACTED]"
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, dict):
        return {str(k): redact_value(v, str(k)) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact_value(item) for item in value]
    if isinstance(value, str):
        return redact_text(value)
    return redact_text(str(value))


def log_event(logger: logging.Logger, level: int, event: str, **fields: Any) -> None:
    payload = {
        "ts": round(time.time(), 3),
        "level": logging.getLevelName(level),
        "event": event,
        **redact_value(fields),
    }
    logger.log(level, json.dumps(payload, sort_keys=True, ensure_ascii=False))
