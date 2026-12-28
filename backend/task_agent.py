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
    """Small offline grammar for exercising the full local workflow without paid calls."""
    line = " ".join(text.split()).rstrip(".!?")
    if re.search(r"\b(not|don't|never|mat|nahi|and then|aur phir)\b|[;]", line, re.I):
        return None
    match = re.fullmatch(r"(?:(?:show|list)(?: me)? )?(?:(?:my|mere|saare|sab) )?"
                         r"(?:(all|open|pending|completed|done|baaki) )?tasks?"
                         r"(?: (?:dikhao|batao|list karo))?", line, re.I)
    if match:
        status = (match[1] or "all").lower()
        return "list_tasks", {"status": "all" if status == "all" else
                              "completed" if status in ("completed", "done") else "open"}
    match = re.fullmatch(r"(?:(?:add|create)(?: a)?(?: task)?(?: called| to)?|"
                         r"(?:naya )?task (?:banao|add karo))[: ]+(.+)", line, re.I)
    if match:
        return "create_task", {"title": match[1]}
    match = re.fullmatch(r"(?:complete (?:task )?(.+)|mark (?:task )?(.+?) (?:as )?(?:done|complete)|"
                         r"(?:task )?(.+?)(?: ko)? (?:complete|done) (?:karo|kar do))", line, re.I)
    if match:
        target = next(group for group in match.groups() if group).strip()
        if re.fullmatch(r"#?[0-9]+", target):
            return "complete_task", {"task_id": int(target.lstrip("#"))}
        return "complete_task", {"title": target}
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
