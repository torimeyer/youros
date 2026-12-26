"""Live update connections for agents, locks, and permission requests.

Part of ``routers.agents``, which includes this router. Import that module, not
this one, so every route is registered in the right order.
"""
from __future__ import annotations

from pathlib import Path
from typing import Optional
import asyncio
import os
import services.locks_events as _locks_events_mod

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from services.cli_paths import resolve_cli_binary
from services.event_bus import AGENT_DELTA, AGENT_SWEEP, bus as _event_bus
from services.ostk import ostk

from routers import agents as core
from routers.agents_locks import _normalize_grants

router = APIRouter()


_WS_ACTIVE_STATUSES = frozenset({"running", "spawned", "starting", "stalled"})


def _compute_running_snapshot() -> dict:
    """Return running_count and agents list filtered to user-spawned active rows.

    Ghost agents (stale heartbeat) are excluded so that running_count matches
    what the Active Sessions list shows. Without this, the sidebar badge could
    read '1' while the Active Sessions panel showed 'No agents running' —
    the badge counted status=running agents but the list hid those whose
    last_heartbeat_at was >120s old (mirroring computeAgentGhostState in
    app/src/lib/agentUtils.ts).
    """
    from services.agent_filters import is_user_spawned_agent, is_ws_ghost
    deleted_names = core._load_deleted_agents()
    running = []
    for _name, _meta in core.agent_metadata.items():
        if _name in deleted_names:
            continue
        row = {"name": _name, **_meta}
        if is_user_spawned_agent(row) and _meta.get("status") in _WS_ACTIVE_STATUSES:
            if is_ws_ghost(_meta):
                continue
            running.append({
                "name": _name,
                "status": _meta.get("status", "running"),
                "task_id": _meta.get("task_id"),
                "needle_id": _meta.get("needle_id"),
                "label": _meta.get("label"),
                "build_state": _meta.get("build_state"),
            })
    return {"running_count": len(running), "agents": running}


@router.websocket("/ws/grants/state")
async def grants_state_ws(websocket: WebSocket):
    """Push grants state to clients in real time.

    On connect: sends one snapshot frame with all pending grants.
    Then subscribes to _grants_bus and forwards each event as a frame.
    """
    await websocket.accept()
    try:
        raw_grants = await ostk.list_grants("pending")
        normalized = _normalize_grants(raw_grants)
        await websocket.send_json({"type": "snapshot", "grants": normalized})
        async with core._grants_bus.subscribe() as q:
            while True:
                try:
                    event = await asyncio.wait_for(q.get(), timeout=15.0)
                    await websocket.send_json({"type": event.type, **event.payload})
                except asyncio.TimeoutError:
                    await websocket.send_json({"type": "ping"})
    except WebSocketDisconnect:
        pass
    except Exception:
        pass


@router.websocket("/ws/locks/state")
async def locks_state_ws(websocket: WebSocket):
    """Push coordination lock state to clients in real time.

    On connect: sends one snapshot frame with all active locks.
    Then subscribes to the locks event bus and forwards each frame.
    """
    await websocket.accept()
    try:
        locks = await ostk.list_locks()
        await websocket.send_json({"type": "snapshot", "locks": locks})
        async with _locks_events_mod.bus.subscribe() as q:
            while True:
                try:
                    event = await asyncio.wait_for(q.get(), timeout=15.0)
                    await websocket.send_json({"type": "snapshot", "locks": event})
                except asyncio.TimeoutError:
                    await websocket.send_json({"type": "ping"})
    except WebSocketDisconnect:
        pass
    except Exception:
        pass


async def _ws_keepalive(websocket: WebSocket) -> None:
    while True:
        await asyncio.sleep(15)
        try:
            await websocket.send_json({"type": "ping"})
        except Exception:
            break


@router.websocket("/ws/agents/state")
async def agents_state_ws(websocket: WebSocket):
    """Push running-agent count to clients in real time.

    On connect: sends one snapshot frame.
    On every mutation (register, complete, cancel, stale-sweep): sends a delta
    frame with the recomputed running_count and agents list.
    Sends a keepalive ping every 15 seconds so proxies do not idle-drop the
    socket.
    """
    await websocket.accept()
    keepalive: asyncio.Task | None = None
    try:
        await websocket.send_json({"type": "snapshot", **_compute_running_snapshot()})
        keepalive = asyncio.create_task(_ws_keepalive(websocket))
        # →2946: subscribes to the consolidated bus; only the agent domain
        # events surface here so the frame shape is unchanged for clients.
        async with _event_bus.subscribe() as q:
            while True:
                try:
                    event = await asyncio.wait_for(q.get(), timeout=1.0)
                except asyncio.TimeoutError:
                    continue
                if event.type not in (AGENT_DELTA, AGENT_SWEEP):
                    continue
                frame: dict = {
                    "type": event.type.split(".", 1)[1],
                    **_compute_running_snapshot(),
                }
                if event.type == AGENT_DELTA:
                    frame["changed"] = event.payload
                await websocket.send_json(frame)
    except WebSocketDisconnect:
        pass
    except Exception:
        pass
    finally:
        if keepalive:
            keepalive.cancel()


@router.websocket("/ws/agents/{name}/stream")
async def agent_attach_stream(websocket: WebSocket, name: str):
    """Stream a running agent's live output via ``ostk attach``.

    This endpoint spawns ``ostk attach <name>`` as a subprocess and
    forwards every line of stdout to the WebSocket client as a JSON
    message with ``{"type": "output", "data": "<line>"}``. When the
    subprocess exits (agent completes or is killed) the endpoint sends
    ``{"type": "done", "return_code": N}`` and closes the socket.

    If the client disconnects first, the subprocess is killed so we
    do not leak orphan processes.
    """

    await websocket.accept()

    # Reject path traversal in the agent name.
    if "/" in name or ".." in name:
        await websocket.send_json({"type": "error", "data": "Invalid agent name"})
        await websocket.close()
        return

    # Locate the ostk binary. Prefer the PATH lookup so tests can
    # substitute a mock, fall back to the MYOS_OSTK_BIN env override,
    # then the canonical per-user install path under ~/.local/bin.
    # Never hardcode a literal username. The binary has to exist or
    # the subprocess spawn below will fail fast with a clear error.
    ostk_bin = (
        resolve_cli_binary("ostk", env_override="MYOS_OSTK_BIN")
        or os.environ.get("MYOS_OSTK_BIN")
        or str(Path.home() / ".local" / "bin" / "ostk")
    )

    proc: Optional[asyncio.subprocess.Process] = None
    try:
        proc = await asyncio.create_subprocess_exec(
            ostk_bin, "attach", name,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )

        async def _stream_output():
            """Forward subprocess stdout to the WebSocket client."""
            assert proc is not None and proc.stdout is not None
            try:
                async for raw_line in proc.stdout:
                    line = raw_line.decode(errors="replace").rstrip("\n\r")
                    await websocket.send_json({"type": "output", "data": line})
                # Subprocess ended. Wait for the exit code.
                return_code = await proc.wait()
                await websocket.send_json({
                    "type": "done",
                    "return_code": return_code,
                })
            except WebSocketDisconnect:
                pass
            except Exception:
                core.logger.exception("agent stream _stream_output failed for %s", name)

        async def _read_client():
            """Keep reading from the client so we detect disconnects."""
            try:
                while True:
                    await websocket.receive_text()
            except WebSocketDisconnect:
                pass
            except Exception:
                core.logger.exception("agent stream _read_client failed for %s", name)

        output_task = asyncio.create_task(_stream_output())
        client_read_task = asyncio.create_task(_read_client())
        try:
            _done, _pending = await asyncio.wait(
                [output_task, client_read_task],
                return_when=asyncio.FIRST_COMPLETED,
            )
            for task in _pending:
                task.cancel()
            # Await cancelled tasks so they process CancelledError and are not
            # destroyed while pending ("Task was destroyed but it is pending!").
            if _pending:
                await asyncio.gather(*_pending, return_exceptions=True)
        except Exception:
            core.logger.exception("agent stream task wait failed for %s", name)
            output_task.cancel()
            client_read_task.cancel()
            await asyncio.gather(output_task, client_read_task, return_exceptions=True)
    finally:
        # Always kill the subprocess to avoid orphans.
        if proc is not None and proc.returncode is None:
            try:
                proc.kill()
                await proc.wait()
            except (ProcessLookupError, OSError):
                pass
