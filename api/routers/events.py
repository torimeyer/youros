"""SSE endpoint: GET /api/events — streams all events from event_bus.bus.

Clients connect and receive a stream of Server-Sent Events. Each event frame
is a JSON object: {"type": "agent.spawned", "payload": {...}}.

This endpoint MUST be non-blocking (→2042 freeze-class rule): the handler
yields to the event loop between every item, never holds a lock across an
await, and uses asyncio.Queue for fan-out exactly as the other bus consumers.
"""
from __future__ import annotations

import asyncio
import json
from typing import Any, AsyncIterator

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse

from services.event_bus import bus
from services.remote_access import REMOTE_REQUEST_CTX, remote_access_service

router = APIRouter()

_KEEPALIVE_INTERVAL = 15.0  # seconds between SSE keepalive comments

# Strict allowlist of safe read-only status events visible to remote "view" devices.
_VIEW_ALLOWED_EVENT_TYPES = frozenset(
    {
        "agent.spawned",
        "agent.completed",
        "agent.delta",
        "agent.sweep",
        "agent.status",
        "task.created",
        "task.updated",
        "task.closed",
        "needle_closed",
        "dashboard.snapshot",
    }
)

# Payload keys stripped recursively for remote "view" devices to avoid leaking
# internal terminal output, command strings, or approval/auth secrets.
_VIEW_SENSITIVE_KEYS = frozenset(
    {
        "secret",
        "secrets",
        "approval_secret",
        "token",
        "session_token",
        "csrf_token",
        "api_key",
        "password",
        "authorization",
        "env",
        "environment",
        "terminal_output",
        "raw_output",
        "stdout",
        "stderr",
        "pty",
        "pty_output",
        "command",
        "raw_command",
    }
)


def _sanitize_view_payload(value: Any) -> Any:
    """Recursively remove sensitive keys from an event payload for view-only clients."""
    if isinstance(value, dict):
        return {
            k: _sanitize_view_payload(v)
            for k, v in value.items()
            if str(k).lower() not in _VIEW_SENSITIVE_KEYS
        }
    if isinstance(value, list):
        return [_sanitize_view_payload(item) for item in value]
    return value


def _filter_event_for_context(
    event_type: str, payload: Any, *, is_remote: bool, permission: str | None
) -> tuple[bool, Any]:
    """Return ``(allowed, sanitized_payload)`` for the active remote context."""
    if is_remote and permission == "view":
        if event_type not in _VIEW_ALLOWED_EVENT_TYPES:
            return False, None
        return True, _sanitize_view_payload(payload)
    return True, payload


async def _event_stream(
    request: Request,
    *,
    remote_ctx: dict[str, Any] | None = None,
) -> AsyncIterator[str]:
    ctx = remote_ctx if remote_ctx is not None else REMOTE_REQUEST_CTX.get()
    is_remote = bool(ctx.get("is_remote")) if isinstance(ctx, dict) else False
    device_id = str(ctx.get("device_id") or "") if isinstance(ctx, dict) else ""
    permission = str(ctx.get("permission") or "") if isinstance(ctx, dict) else ""

    cancel_event: asyncio.Event | None = None
    if is_remote and device_id:
        cancel_event = asyncio.Event()
        remote_access_service.register_remote_sse(device_id, cancel_event)

    try:
        async with bus.subscribe() as q:
            while True:
                if cancel_event is not None and cancel_event.is_set():
                    break
                if await request.is_disconnected():
                    break
                if cancel_event is not None:
                    get_task = asyncio.create_task(q.get())
                    cancel_task = asyncio.create_task(cancel_event.wait())
                    try:
                        done, pending = await asyncio.wait(
                            {get_task, cancel_task},
                            timeout=_KEEPALIVE_INTERVAL,
                            return_when=asyncio.FIRST_COMPLETED,
                        )
                    finally:
                        for task in (get_task, cancel_task):
                            if not task.done():
                                task.cancel()
                        await asyncio.gather(
                            get_task, cancel_task, return_exceptions=True
                        )
                    if cancel_event.is_set() or cancel_task in done:
                        break
                    if not done:
                        yield ": keepalive\n\n"
                        continue
                    event = get_task.result()
                else:
                    try:
                        event = await asyncio.wait_for(
                            q.get(), timeout=_KEEPALIVE_INTERVAL
                        )
                    except asyncio.TimeoutError:
                        yield ": keepalive\n\n"
                        continue

                allowed, out_payload = _filter_event_for_context(
                    event.type,
                    event.payload,
                    is_remote=is_remote,
                    permission=permission or None,
                )
                if not allowed:
                    continue
                data = json.dumps({"type": event.type, "payload": out_payload})
                yield f"data: {data}\n\n"
    finally:
        if cancel_event is not None and device_id:
            remote_access_service.unregister_remote_sse(device_id, cancel_event)


@router.get("/api/events")
async def stream_events(request: Request) -> StreamingResponse:
    """Server-Sent Events stream. Emits events from the consolidated bus."""
    ctx_snapshot = dict(REMOTE_REQUEST_CTX.get())
    return StreamingResponse(
        _event_stream(request, remote_ctx=ctx_snapshot),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )
