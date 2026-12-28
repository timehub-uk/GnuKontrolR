"""
Per-user private activity log.

Every authenticated API request is appended to the requesting user's log.
Users can only read their own log. Admins can read any user's log.
Entries are stored in the database (RequestLog model) and include:
  - UUID event ID
  - timestamp
  - method + path
  - HTTP status
  - duration (ms)
  - IP address (hashed for privacy)
"""

import asyncio
import json
import logging
import os
from datetime import datetime, timezone
from typing import AsyncGenerator

from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse
from sqlalchemy import delete, func, insert, select

from app.auth import get_current_user, get_current_user_from_cookie, require_admin
from app.cache import get_redis
from app.database import AsyncSessionLocal, get_db
from app.models.request_log import RequestLog
from app.models.user import User

log = logging.getLogger("webpanel")

router = APIRouter(prefix="/api/log", tags=["activity-log"])

LOG_RETENTION = 1000  # keep last N entries per user
_FLUSH_SECONDS = 2  # how long an entry may wait before it is stored
_PRUNE_SECONDS = 600
_MAX_PENDING = 10_000  # drop new entries beyond this when the database is stuck
_EVENTS_CHANNEL = "panel:activity"

_pending: list[dict] = []


def record_request(
    user_id: int,
    event_id: str,
    method: str,
    path: str,
    status: int,
    duration_ms: float,
    ip_hash: str,
) -> None:
    """Queue one entry. ``activity_writer`` stores the queue in batches."""
    if len(_pending) < _MAX_PENDING:
        _pending.append(
            {
                "user_id": user_id,
                "event_id": event_id,
                "method": method,
                "path": path,
                "status": status,
                "duration_ms": round(duration_ms, 1),
                "ip_hash": ip_hash,
                "created_at": datetime.now(timezone.utc),
            }
        )


async def flush_activity() -> None:
    """Store all queued entries in one transaction and send them to live listeners."""
    if not _pending:
        return
    batch = _pending[:]
    del _pending[: len(batch)]
    async with AsyncSessionLocal() as db:
        await db.execute(insert(RequestLog), batch)
        await db.commit()
    await _publish(batch)


async def _prune() -> None:
    """Keep only the most recent LOG_RETENTION entries per user."""
    async with AsyncSessionLocal() as db:
        busy = (
            (
                await db.execute(
                    select(RequestLog.user_id)
                    .group_by(RequestLog.user_id)
                    .having(func.count(RequestLog.id) > LOG_RETENTION)
                )
            )
            .scalars()
            .all()
        )
        for user_id in busy:
            oldest_kept = (
                select(RequestLog.id)
                .where(RequestLog.user_id == user_id)
                .order_by(RequestLog.id.desc())
                .offset(LOG_RETENTION - 1)
                .limit(1)
                .scalar_subquery()
            )
            await db.execute(
                delete(RequestLog).where(
                    RequestLog.user_id == user_id,
                    RequestLog.id < oldest_kept,
                )
            )
            await db.commit()


async def activity_writer() -> None:
    """Background loop, one per worker: store queued entries, prune old ones."""
    since_prune = 0.0
    try:
        while True:
            await asyncio.sleep(_FLUSH_SECONDS)
            since_prune += _FLUSH_SECONDS
            try:
                await flush_activity()
                if since_prune >= _PRUNE_SECONDS:
                    since_prune = 0.0
                    await _prune()
            except Exception:
                log.exception("Could not store the activity log")
    finally:
        await flush_activity()


@router.get("/me")
async def get_my_log(
    limit: int = 200,
    offset: int = 0,
    db=Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Return the calling user's own request log, newest first."""
    result = await db.execute(
        select(RequestLog)
        .where(RequestLog.user_id == user.id)
        .order_by(RequestLog.id.desc())
        .limit(max(1, min(limit, 500)))
        .offset(offset)
    )
    entries = result.scalars().all()
    return {
        "user_id": user.id,
        "entries": [_serialize(e) for e in entries],
        "total": len(entries),
    }


@router.get("/user/{user_id}")
async def get_user_log(
    user_id: int,
    limit: int = 200,
    offset: int = 0,
    db=Depends(get_db),
    _=Depends(require_admin),
):
    """Admin: read any user's log."""
    result = await db.execute(
        select(RequestLog)
        .where(RequestLog.user_id == user_id)
        .order_by(RequestLog.id.desc())
        .limit(max(1, min(limit, 500)))
        .offset(offset)
    )
    entries = result.scalars().all()
    return {
        "user_id": user_id,
        "entries": [_serialize(e) for e in entries],
        "total": len(entries),
    }


@router.delete("/me")
async def clear_my_log(db=Depends(get_db), user: User = Depends(get_current_user)):
    """User clears their own log."""
    await db.execute(delete(RequestLog).where(RequestLog.user_id == user.id))
    await db.commit()
    return {"ok": True}


def _serialize(entry: RequestLog) -> dict:
    return {
        "event_id": entry.event_id,
        "method": entry.method,
        "path": entry.path,
        "status": entry.status,
        "duration_ms": entry.duration_ms,
        "ip_hash": entry.ip_hash,
        "timestamp": entry.created_at.isoformat(),
    }


# ── Live feed ─────────────────────────────────────────────────────────────────
# Each connected SSE client has a queue in the worker that serves it. Events travel
# between workers through Redis, or stay in this worker when Redis is not available.
_SSE_CLIENTS: dict[int, list[asyncio.Queue]] = {}  # user_id → list of queues
_WORKER = os.urandom(8).hex()


def _deliver(user_id: int, event: dict) -> None:
    for q in _SSE_CLIENTS.get(user_id, []):
        try:
            q.put_nowait(event)
        except asyncio.QueueFull:
            pass


async def _publish(batch: list[dict]) -> None:
    events = []
    for entry in batch:
        event = {k: entry[k] for k in ("event_id", "method", "path", "status", "duration_ms")}
        event["timestamp"] = entry["created_at"].isoformat()
        events.append((entry["user_id"], event))
        _deliver(entry["user_id"], event)
    redis = await get_redis()
    if redis is not None:
        await redis.publish(_EVENTS_CHANNEL, json.dumps({"from": _WORKER, "events": events}))


async def activity_listener() -> None:
    """Background loop, one per worker: deliver events that other workers published."""
    while True:
        redis = await get_redis()
        if redis is not None:
            try:
                async with redis.pubsub() as pubsub:
                    await pubsub.subscribe(_EVENTS_CHANNEL)
                    while True:
                        # listen() would end with a timeout error whenever the feed is quiet
                        message = await pubsub.get_message(ignore_subscribe_messages=True, timeout=30)
                        if message is None:
                            continue
                        data = json.loads(message["data"])
                        if data["from"] != _WORKER:
                            for user_id, event in data["events"]:
                                _deliver(user_id, event)
            except Exception as exc:
                log.warning("Live activity feed lost Redis: %s", exc)
        await asyncio.sleep(15)


async def _sse_generator(user_id: int, queue: asyncio.Queue) -> AsyncGenerator[str, None]:
    """Yield SSE-formatted lines, keeping the connection alive with pings."""
    yield "retry: 3000\n\n"  # tell the browser to retry after 3 s on disconnect
    try:
        while True:
            try:
                event = await asyncio.wait_for(queue.get(), timeout=15)
                yield f"data: {json.dumps(event)}\n\n"
            except asyncio.TimeoutError:
                yield ": ping\n\n"  # keep-alive comment line
    except asyncio.CancelledError:
        pass
    finally:
        queues = _SSE_CLIENTS.get(user_id, [])
        if queue in queues:
            queues.remove(queue)
        if not queues:
            _SSE_CLIENTS.pop(user_id, None)


@router.get("/stream")
async def stream_activity(user: User = Depends(get_current_user_from_cookie)):
    """SSE endpoint — streams new activity log events to the browser in real time."""
    queue: asyncio.Queue = asyncio.Queue(maxsize=100)
    _SSE_CLIENTS.setdefault(user.id, []).append(queue)
    return StreamingResponse(
        _sse_generator(user.id, queue),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",  # disable nginx buffering
        },
    )
