"""Cloud REST and SSE API for durable job submission and commit-pinned approvals."""
import json
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from anyio import to_thread
from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from .celery_app import broker_url
from .db import ApprovalError, create_job, decide_approval, engine, events_after, exists, get_job_approval

logger = logging.getLogger(__name__)
Nonempty = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=512)]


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
        return conn.scalar(text("SELECT version_num FROM alembic_version")) == "0003"


@app.get("/api/v1/ready")
async def ready():
    try:
        if await to_thread.run_sync(check_schema) and await app.state.redis.ping():
            return {"status": "ready"}
    except (SQLAlchemyError, RedisError):
        pass
    raise HTTPException(503, "Database migration or broker unavailable")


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


@app.get("/api/v1/jobs/{job_id}/events")
async def events(job_id: UUID, last_event_id: Annotated[int, Header(ge=0, le=2**63-1)] = 0):
    if not await to_thread.run_sync(exists, job_id):
        raise HTTPException(404, "Unknown job")
    return StreamingResponse(
        stream_events(app.state.redis, job_id, last_event_id),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
