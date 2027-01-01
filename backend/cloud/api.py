"""Cloud REST and SSE API for durable job submission and commit-pinned approvals."""
import importlib
import json
import logging
import os
import tempfile
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from anyio import to_thread
import httpx
from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from .celery_app import broker_url
from .db import (
    ApprovalError,
    create_job,
    decide_approval,
    engine,
    events_after,
    exists,
    get_execution_receipt,
    get_job_approval,
)
from .migrations_meta import is_expected_migration
from .voice import build_voice_intent

logger = logging.getLogger(__name__)
Nonempty = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=512)]
MAX_AUDIO_BYTES = 12 * 1024 * 1024
GROQ_TRANSCRIPTIONS_URL = "https://api.groq.com/openai/v1/audio/transcriptions"
AUDIO_EXTENSIONS = {
    "audio/flac": "flac",
    "audio/m4a": "m4a",
    "audio/mp4": "mp4",
    "audio/mpeg": "mp3",
    "audio/ogg": "ogg",
    "audio/wav": "wav",
    "audio/webm": "webm",
    "audio/x-m4a": "m4a",
    "audio/x-wav": "wav",
}


class RepoContext(BaseModel):
    repo: Nonempty
    branch: Nonempty
    commit_sha: str = Field(pattern=r"^([0-9a-f]{40}|[0-9a-f]{64})$")


class JobRequest(BaseModel):
    input_text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=16000)]
    input_mode: Literal["text"] = "text"
    repo_context: RepoContext


class ApprovalDecisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    decision: Literal["APPROVED", "REJECTED"]


class ApprovalSnapshotResponse(BaseModel):
    approval_id: UUID
    job_id: UUID
    step_id: int
    job_status: str
    step_status: str
    repo: str
    branch: str
    commit_sha: str
    command: str
    decision: Literal["PENDING", "APPROVED", "REJECTED"]
    decided_at: datetime | None
    created_at: datetime
    events_url: str


VoiceAction = Literal[
    "unknown",
    "run_docker_check",
    "git_status",
    "git_diff",
    "check_ports",
    "list_files",
    "open_app",
    "organize_files",
    "mcp_github_pr",
]


class ExecutionReceiptResponse(BaseModel):
    receipt_id: UUID
    job_id: UUID
    approval_id: UUID
    step_id: int
    repo: str
    branch: str
    commit_sha: str
    command: str
    status: Literal["PENDING", "RUNNING", "COMPLETED", "FAILED", "STALE"]
    runner: str | None
    local_run_id: str | None
    exit_code: int | None
    stdout: str
    stderr: str
    detail: str
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


class VoiceTranscriptionResponse(BaseModel):
    raw_text: str
    clean_text: str
    action: VoiceAction
    target: str | None
    command: str | None
    params: dict[str, str]


@asynccontextmanager
async def lifespan(app):
    async with Redis.from_url(broker_url, socket_connect_timeout=2, socket_timeout=5) as redis:
        app.state.redis = redis
        yield


app = FastAPI(title="BranchVoice Cloud", lifespan=lifespan)


@app.get("/api/v1/health")
def health():
    return {"status": "ok"}


def check_schema():
    with engine.connect() as conn:
        ok, _current = is_expected_migration(conn)
        return ok


@app.get("/api/v1/ready")
async def ready():
    try:
        if await to_thread.run_sync(check_schema) and await app.state.redis.ping():
            return {"status": "ready"}
    except (SQLAlchemyError, RedisError):
        pass
    raise HTTPException(503, "Database migration or broker unavailable")


async def read_audio(request: Request) -> bytes:
    declared_size = request.headers.get("content-length")
    if declared_size:
        try:
            if int(declared_size) > MAX_AUDIO_BYTES:
                raise HTTPException(413, "Recording is too large")
        except ValueError as exc:
            raise HTTPException(400, "Invalid Content-Length header") from exc

    chunks: list[bytes] = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > MAX_AUDIO_BYTES:
            raise HTTPException(413, "Recording is too large")
        chunks.append(chunk)
    if not size:
        raise HTTPException(422, "Recording is empty")
    return b"".join(chunks)


class LocalWhisperUnavailable(Exception):
    pass


def transcribe_with_mlx(audio: bytes, extension: str) -> str:
    """Run optional mlx-whisper only when the API is hosted directly on Apple Silicon."""
    try:
        mlx_whisper = importlib.import_module("mlx_whisper")
    except ImportError as exc:
        raise LocalWhisperUnavailable from exc

    filename = ""
    try:
        with tempfile.NamedTemporaryFile(suffix=f".{extension}", delete=False) as recording:
            recording.write(audio)
            filename = recording.name
        result = mlx_whisper.transcribe(
            filename,
            path_or_hf_repo=os.environ.get(
                "MLX_WHISPER_MODEL",
                "mlx-community/whisper-large-v3-turbo",
            ),
        )
    except (OSError, RuntimeError, ValueError) as exc:
        raise HTTPException(502, "Local transcription failed") from exc
    finally:
        if filename:
            try:
                os.unlink(filename)
            except FileNotFoundError:
                pass

    text_value = result.get("text", "").strip() if isinstance(result, dict) else ""
    if not text_value:
        raise HTTPException(422, "No speech was detected")
    return text_value


async def transcribe_with_groq(audio: bytes, extension: str, content_type: str, api_key: str) -> str:
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(45.0, connect=10.0)) as client:
            response = await client.post(
                GROQ_TRANSCRIPTIONS_URL,
                headers={"Authorization": f"Bearer {api_key}"},
                files={"file": (f"branchvoice.{extension}", audio, content_type)},
                data={
                    "model": "whisper-large-v3-turbo",
                    "response_format": "json",
                    "temperature": "0",
                    "language": "en",
                    "prompt": "Transcribe English and Roman-script Hinglish in Latin characters. BranchVoice, GitHub, pytest, Alembic, Postgres, Redis, Celery, FastAPI. Software development commands.",
                },
            )
    except httpx.TimeoutException as exc:
        raise HTTPException(504, "Transcription provider timed out") from exc
    except httpx.HTTPError as exc:
        raise HTTPException(502, "Transcription provider is unavailable") from exc

    if response.status_code == 401:
        raise HTTPException(502, "Transcription credentials were rejected")
    if response.status_code == 429:
        raise HTTPException(503, "Transcription rate limit reached; try again shortly")
    if not response.is_success:
        logger.warning("Groq transcription failed with status %s", response.status_code)
        raise HTTPException(502, "Transcription failed")
    try:
        text_value = response.json().get("text", "").strip()
    except (ValueError, AttributeError) as exc:
        raise HTTPException(502, "Transcription provider returned an invalid response") from exc
    if not text_value:
        raise HTTPException(422, "No speech was detected")
    return text_value


@app.post("/api/v1/voice/transcribe", response_model=VoiceTranscriptionResponse)
async def transcribe_voice(request: Request):
    content_type = request.headers.get("content-type", "").split(";", 1)[0].lower()
    extension = AUDIO_EXTENSIONS.get(content_type)
    if not extension:
        raise HTTPException(415, "Use a supported audio recording format")

    audio = await read_audio(request)
    mode = os.environ.get("VOICE_TRANSCRIBER", "auto").strip().lower()
    if mode not in {"auto", "groq", "mlx"}:
        raise HTTPException(503, "VOICE_TRANSCRIBER must be auto, groq, or mlx")

    raw_text: str | None = None
    groq_error: HTTPException | None = None
    api_key = os.environ.get("GROQ_API_KEY", "").strip()
    if mode in {"auto", "groq"} and api_key:
        try:
            raw_text = await transcribe_with_groq(audio, extension, content_type, api_key)
        except HTTPException as exc:
            if mode == "groq":
                raise
            groq_error = exc
    elif mode == "groq":
        raise HTTPException(503, "Groq transcription is not configured")

    if raw_text is None and mode in {"auto", "mlx"}:
        try:
            raw_text = await to_thread.run_sync(transcribe_with_mlx, audio, extension)
        except LocalWhisperUnavailable:
            if groq_error is not None:
                raise groq_error
            detail = "Local mlx-whisper is not installed" if mode == "mlx" else "Voice transcription is not configured"
            raise HTTPException(503, detail) from None

    if raw_text is None:
        if groq_error is not None:
            raise groq_error
        raise HTTPException(503, "Voice transcription is not configured")
    return build_voice_intent(raw_text)


@app.post("/api/v1/jobs", status_code=202)
def submit(request: JobRequest):
    job_id = create_job(request.input_text, request.repo_context.model_dump())
    return {"id": job_id, "status": "QUEUED", "events_url": f"/api/v1/jobs/{job_id}/events"}


@app.get("/api/v1/jobs/{job_id}/approval", response_model=ApprovalSnapshotResponse)
async def get_approval(job_id: UUID):
    try:
        return await to_thread.run_sync(get_job_approval, job_id)
    except ApprovalError as exc:
        raise HTTPException(exc.status_code, exc.detail) from exc


@app.post("/api/v1/jobs/{job_id}/approvals/{approval_id}", response_model=ApprovalSnapshotResponse)
async def post_approval_decision(job_id: UUID, approval_id: UUID, body: ApprovalDecisionRequest):
    try:
        snapshot, newly_decided = await to_thread.run_sync(decide_approval, job_id, approval_id, body.decision)
    except ApprovalError as exc:
        raise HTTPException(exc.status_code, exc.detail) from exc

    if newly_decided:
        # Publish wake-up strictly after PostgreSQL transaction commit.
        try:
            await app.state.redis.publish(f"job:{job_id}", snapshot["job_status"])
        except RedisError:
            logger.warning("Decision committed for %s; SSE clients will catch up from PostgreSQL", job_id)

    return snapshot


async def stream_events(redis, job_id: UUID, cursor: int) -> AsyncIterator[str]:
    # Redis transports wake-ups only. Even delayed, duplicated, or missed pings
    # resolve to the same ordered PostgreSQL query and client cursor.
    async with redis.pubsub() as subscription:
        await subscription.subscribe(f"job:{job_id}")
        while True:
            message = await subscription.get_message(timeout=5.0)
            if message and message["type"] == "subscribe":
                break
        while True:
            batch = await to_thread.run_sync(events_after, job_id, cursor)
            for row in batch:
                cursor = row["event_id"]
                data = json.dumps({"type": row["event_type"], "payload": row["payload_json"]})
                yield f"id: {cursor}\nevent: job\ndata: {data}\n\n"
            if len(batch) == 256:
                continue
            if not await subscription.get_message(ignore_subscribe_messages=True, timeout=2.0):
                yield ": keep-alive\n\n"


@app.get("/api/v1/jobs/{job_id}/receipt", response_model=ExecutionReceiptResponse)
async def get_receipt(job_id: UUID):
    try:
        return await to_thread.run_sync(get_execution_receipt, job_id)
    except ApprovalError as exc:
        raise HTTPException(exc.status_code, exc.detail) from exc


@app.get("/api/v1/jobs/{job_id}/events")
async def events(job_id: UUID, last_event_id: Annotated[int, Header(ge=0, le=2**63-1)] = 0):
    if not await to_thread.run_sync(exists, job_id):
        raise HTTPException(404, "Unknown job")
    return StreamingResponse(
        stream_events(app.state.redis, job_id, last_event_id),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
