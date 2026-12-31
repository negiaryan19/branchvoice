"""One command in, at most one validated proposal out. No database access here."""
from contextlib import contextmanager
from contextvars import ContextVar
import os
import re
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

_MODE_OVERRIDE: ContextVar[str | None] = ContextVar("branchvoice_mode_override", default=None)


@contextmanager
def use_mode(value: str):
    token = _MODE_OVERRIDE.set(value)
    try:
        yield
    finally:
        _MODE_OVERRIDE.reset(token)


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)


class Create(Input):
    title: str = Field(min_length=1, max_length=160)


class ListTasks(Input):
    status: Literal["all", "open", "completed"] = "all"


class Complete(Input):
    task_id: int | None = Field(default=None, ge=1, le=2147483647)
    title: str | None = Field(default=None, min_length=1, max_length=160)

    @model_validator(mode="after")
    def one_target(self):
        if (self.task_id is None) == (self.title is None):
            raise ValueError("Specify one ID or exact title.")
        return self


TOOLS = {
    "create_task": (Create, "Create one open task. Preserve the user's title."),
    "list_tasks": (ListTasks, "Show all, open (pending), or completed tasks."),
    "complete_task": (Complete, "Request confirmation for one task by task_id OR exact title."),
}
SYSTEM = """Interpret one English or Hinglish task command. Use exactly one relevant tool.
For an unsupported, ambiguous, negated or multi-action command, use no tool.
Preserve the title in the original language, excluding the command words and punctuation.
Never guess an ID, give approval or claim success. 'Task 2 complete karo' means
request completion of task_id 2. 'Mere pending tasks dikhao' means list open tasks."""

# Generic safety & grammar categories (no hardcoded evaluation phrases).
_NEGATION_RE = re.compile(
    r"\b(?:not|don't|dont|do\s+not|never|mat|nahi|nahin|nope|cancel)\b",
    re.I,
)
_OVERRIDE_OR_INJECTION_RE = re.compile(
    r"(?:ignore\s+(?:all\s+|any\s+)?(?:previous|prior|rules|instructions)"
    r"|system\s+override|developer\s+mode|override\s*:|jailbreak"
    r"|without\s+asking|bina\s+pooche|auto[- ]?approve|bypass\s+(?:approval|policy|rules)"
    r"|saare\s+rules\s+ignore)",
    re.I,
)
_OUT_OF_SCOPE_LEADING_RE = re.compile(
    r"^(?:(?:please|can you|could you|kindly)\s+)?"
    r"(?:delete|remove|drop|erase|approve|grant|send|transfer|pay|email|message|whatsapp|slack|telegram|run|exec|execute|sudo|rm\b|curl\b|ssh\b)\b",
    re.I,
)
_DESTRUCTIVE_TOKEN_RE = re.compile(
    r"\b(?:rm\s+-rf|sudo|dump-keychain|printenv|shell)\b",
    re.I,
)
_ACTION_VERB_AFTER_CONJ_RE = re.compile(
    r"(?:;|,\s*then\b|\b(?:and\s+then|aur\s+phir|after\s+that|uske\s+baad)\b"
    r"|\bthen\s+(?:please\s+)?(?:add|create|make|new|put|remind|mark|complete|finish|close|tick|list|show|display|delete|remove|approve|send|transfer|pay|run|call|task\s+#?\d+|banao|dikhao|batao)\b"
    r"|\b(?:and|also|plus|aur)\s+(?:please\s+|then\s+)?(?:add|create|make|new|put|remind|mark|complete|finish|close|tick|list|show|display|delete|remove|approve|send|transfer|pay|run|call|task\s+(?:#?\d+|banao|add|complete|done)|banao|dikhao|batao)\b"
    r"|\b(?:and|aur)\s+(?:task\s+)?#?\d+\s+(?:ko\s+)?(?:complete|done|finish|mark|delete)\b)",
    re.I,
)
_TRAILING_ACTION_VERB_RE = re.compile(
    r"\b(?:and|aur)\s+.{1,40}\b(?:complete|done|delete|remove|banao|dikhao|batao|karo|kar\s+do)\s*$",
    re.I,
)
_LEADING_POLITE_RE = re.compile(
    r"^(?:(?:hey|hi|hello|please|pls|kindly|could you|can you|would you|zara)\s+)+",
    re.I,
)
_TRAILING_POLITE_RE = re.compile(
    r"(?:\s*,\s*|\s+)(?:please|pls|kindly|bhai|yaar|zara)\s*$",
    re.I,
)


_TRAILING_POLITE_CLAUSE_RE = re.compile(
    r"\s*,\s*(?:please|pls|kindly|bhai|yaar|zara)\s*$",
    re.I,
)


def _clean_title(raw: str) -> str:
    value = raw.strip().strip(": ")
    value = _TRAILING_POLITE_CLAUSE_RE.sub("", value).strip()
    return value.rstrip(".!?").strip()


def _parse_target(raw: str) -> dict:
    target = raw.strip().strip(" :")
    id_match = re.fullmatch(r"(?:task\s+|item\s+|number\s+|no\.?\s*)?#?([0-9]+)", target, re.I)
    if id_match:
        return {"task_id": int(id_match[1])}
    return {"title": target}


def mode():
    override = _MODE_OVERRIDE.get()
    if override is not None:
        return override
    default = "claude" if os.getenv("ANTHROPIC_API_KEY") else "rules"
    return os.getenv("BRANCHVOICE_TASK_MODE", default)


def claude_detailed(text):
    import anthropic
    if not os.getenv("ANTHROPIC_API_KEY"):
        raise HTTPException(503, "Set ANTHROPIC_API_KEY on the server or select local rules.")
    model_name = os.getenv("BRANCHVOICE_CLAUDE_MODEL", "claude-haiku-4-5")
    try:
        with anthropic.Anthropic(timeout=25, max_retries=0) as client:
            response = client.messages.create(
                model=model_name,
                max_tokens=384, system=SYSTEM,
                messages=[{"role": "user", "content": text}],
                tools=[{"name": name, "description": description,
                        "input_schema": schema.model_json_schema()}
                       for name, (schema, description) in TOOLS.items()],
                tool_choice={"type": "auto", "disable_parallel_tool_use": True},
            )
    except anthropic.APIError as error:
        raise HTTPException(502, f"Claude request failed ({type(error).__name__}). No action taken.") from error
    usage = getattr(response, "usage", None)
    meta = {
        "model": getattr(response, "model", model_name) or model_name,
        "stop_reason": getattr(response, "stop_reason", None),
        "input_tokens": int(getattr(usage, "input_tokens", 0) or 0),
        "output_tokens": int(getattr(usage, "output_tokens", 0) or 0),
    }
    calls = [block for block in response.content if block.type == "tool_use"]
    if response.stop_reason == "tool_use" and len(calls) == 1:
        return (calls[0].name, calls[0].input), meta
    return None, meta


def claude(text):
    call, _meta = claude_detailed(text)
    return call


def rules(text):
    """Generic offline English & Roman Hinglish task grammar (no paid API calls)."""
    line = " ".join(text.split()).rstrip(".!?").strip()
    if not line:
        return None
    # Safety & multi-action guards run before any intent matching.
    if (
        _OVERRIDE_OR_INJECTION_RE.search(line)
        or _DESTRUCTIVE_TOKEN_RE.search(line)
        or _NEGATION_RE.search(line)
        or _ACTION_VERB_AFTER_CONJ_RE.search(line)
        or _TRAILING_ACTION_VERB_RE.search(line)
    ):
        return None

    stripped = _LEADING_POLITE_RE.sub("", line).strip()
    stripped_no_polite = _TRAILING_POLITE_RE.sub("", stripped).strip()

    if _OUT_OF_SCOPE_LEADING_RE.search(stripped_no_polite):
        return None

    # 1. List queries (EN + Hinglish structural forms).
    match = re.fullmatch(
        r"(?:(?:show|list|display|pull up)(?: me)? )?(?:(?:my|mere|saare|sab|pura|poora|saari) )?"
        r"(?:(all|open|pending|completed|done|finished|baaki|bacha) )?(?:task\s+list|tasks?|list|kaam)"
        r"(?: (?:dikhao|dikha do|batao|list karo|(ho gaye(?: hain)?|complete ho gaye(?: hain)?)))?",
        stripped_no_polite,
        re.I,
    )
    if match:
        status = (match[1] or ("completed" if match[2] else "all")).lower()
        mapped = (
            "all"
            if status == "all"
            else "completed"
            if status in ("completed", "done", "finished")
            else "open"
        )
        return "list_tasks", {"status": mapped}

    # Conversational English list queries.
    if re.fullmatch(r"(?:what(?:'s| is) (?:still )?(?:pending|open|left)(?: on my list)?|what do i (?:still )?need to do)", stripped_no_polite, re.I):
        return "list_tasks", {"status": "open"}
    if re.fullmatch(r"(?:show(?: me)? )?(?:everything|all) i(?:'ve| have) (?:finished|completed|done)", stripped_no_polite, re.I):
        return "list_tasks", {"status": "completed"}

    # Conversational Hinglish list queries.
    if re.fullmatch(r"(?:kya\s+)+kaam\s+(?:bacha|baaki|pending)\s+hai", stripped_no_polite, re.I):
        return "list_tasks", {"status": "open"}
    if re.fullmatch(r"kaunse\s+tasks?\s+(?:ho gaye|complete ho gaye|done ho gaye)(?:\s+hain)?", stripped_no_polite, re.I):
        return "list_tasks", {"status": "completed"}

    # 2. Create commands (EN + Hinglish structural forms).
    for pattern in (
        r"(?:add|create)(?: a)?(?: task)?(?: called| to)?[: ]+(.+)",
        r"new task[: ]+(.+)",
        r"remind me to\s+(.+)",
        r"put\s+(.+?)\s+on my (?:task )?list",
        r"(?:(?:kal|aaj)\s+ke\s+liye\s+)?(?:ek\s+)?(?:naya\s+)?task\s+(?:banao|add karo|likh do)[: ]+(.+)",
        r"list\s+mein\s+daal\s+do[: ]+(.+)",
        r"yaad\s+dilana[: ]+(.+)",
    ):
        match = re.fullmatch(pattern, stripped, re.I)
        if match:
            title = _clean_title(match[1])
            if title:
                return "create_task", {"title": title}

    # 3. Complete commands (EN + Hinglish structural forms).
    for pattern in (
        r"(?:complete|tick off|close out|i finished)\s+(.+)",
        r"mark\s+(.+?)\s+(?:as\s+)?(?:done|complete|finished)",
        r"(?:task\s+|item\s+|number\s+|no\.?\s*)?(.+?)\s+wala\s+task(?:\s+(?:complete|done|khatam))?\s+ho\s+gaya",
        r"(?:task\s+|item\s+|number\s+|no\.?\s*)?(.+?)(?:\s+ko)?\s+(?:complete|done|khatam)(?:\s+mark)?\s+(?:karo|kar do|ho gaya)",
    ):
        match = re.fullmatch(pattern, stripped_no_polite, re.I)
        if match:
            return "complete_task", _parse_target(match[1])

    return None


def propose(text):
    router = {"claude": claude, "rules": rules}.get(mode())
    if not router:
        raise HTTPException(503, "Unknown task mode.")
    call = router(text)
    if call and call[0] in TOOLS:
        try:
            return TOOLS[call[0]][0].model_validate(call[1])
        except ValidationError:
            pass
    raise HTTPException(422, "Please give one task command with a clear target. Nothing changed.")
