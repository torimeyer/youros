"""Track C: Stop button and streaming reliability.

9.  A WebSocket disconnect (drawer closed, dropped connection) must not
    cancel a running turn. Only an explicit {"type": "cancel"} frame does.
10. A cancel only targets its own tab's turn.
11. Cancelling a warm Claude turn after its stdin write (including during
    drain) evicts the warm process so unread output can't leak.
12. Gemini resumes a stored CLI session only when every turn since that
    session came from Gemini, and always resends the system prompt.
"""
from __future__ import annotations

import asyncio
import json
from typing import Any, Optional
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import WebSocketDisconnect
from starlette.websockets import WebSocketState


class _AsyncFakeWS:
    def __init__(self) -> None:
        self.inbox: asyncio.Queue[Optional[dict[str, Any]]] = asyncio.Queue()
        self.sent: list[dict[str, Any]] = []
        self.client_state = WebSocketState.CONNECTED

    async def accept(self) -> None:
        pass

    async def receive_json(self) -> dict[str, Any]:
        item = await self.inbox.get()
        if item is None:
            self.client_state = WebSocketState.DISCONNECTED
            raise WebSocketDisconnect()
        return item

    async def send_json(self, data: dict[str, Any]) -> None:
        if self.client_state == WebSocketState.DISCONNECTED:
            raise RuntimeError("Cannot call send once a close message has been sent.")
        self.sent.append(data)

    async def close(self) -> None:
        pass


def _router_patches(chat_router, fake_call_model):
    return [
        patch.object(chat_router, "call_model", new=fake_call_model),
        patch("routers.chat._resolve_chat_backend", AsyncMock(return_value="anthropic_api")),
        patch("routers.chat._send_backend_active", AsyncMock()),
        patch("routers.chat._handle_memory_trigger", AsyncMock()),
        patch("routers.chat.build_baseline_context", AsyncMock(return_value="")),
        patch("routers.chat.build_memory_context", AsyncMock(return_value=[])),
        patch("routers.chat.context_provider.build", AsyncMock(return_value="")),
    ]


class TestDisconnectDoesNotCancel:
    @pytest.mark.asyncio
    async def test_ws_disconnect_lets_turn_finish(self):
        import routers.chat as chat_router

        started = asyncio.Event()
        release = asyncio.Event()
        finished = asyncio.Event()
        cancelled = asyncio.Event()

        async def fake_call_model(provider, messages, websocket, *a, **kw):
            started.set()
            try:
                await websocket.send_json({"type": "token", "data": "partial "})
                await release.wait()
                await websocket.send_json({"type": "token", "data": "rest"})
                await websocket.send_json({"type": "done"})
                finished.set()
                return "partial rest"
            except asyncio.CancelledError:
                cancelled.set()
                raise

        ws = _AsyncFakeWS()
        await ws.inbox.put({
            "model": "@claude",
            "tab_id": "tab-disc-1",
            "messages": [{"role": "user", "content": "long question"}],
        })
        patches = _router_patches(chat_router, fake_call_model)
        for p in patches:
            p.start()
        try:
            ws_task = asyncio.create_task(chat_router.chat_websocket(ws))
            await asyncio.wait_for(started.wait(), timeout=2.0)
            await ws.inbox.put(None)  # drawer closed: socket drops
            await asyncio.sleep(0.05)
            assert not cancelled.is_set(), "Disconnect must not cancel the running turn"
            release.set()
            await asyncio.wait_for(ws_task, timeout=2.0)
        finally:
            for p in patches:
                p.stop()
        assert finished.is_set(), "Turn must run to completion after a disconnect"
        assert not cancelled.is_set()


class TestCancelScopedToTab:
    @pytest.mark.asyncio
    async def test_cancel_for_other_tab_does_not_stop_turn(self):
        import routers.chat as chat_router

        started = asyncio.Event()
        release = asyncio.Event()
        cancelled = asyncio.Event()

        async def fake_call_model(provider, messages, websocket, *a, **kw):
            started.set()
            try:
                await release.wait()
                await websocket.send_json({"type": "done"})
                return "ok"
            except asyncio.CancelledError:
                cancelled.set()
                raise

        ws = _AsyncFakeWS()
        await ws.inbox.put({
            "model": "@claude",
            "tab_id": "tab-A",
            "messages": [{"role": "user", "content": "q"}],
        })
        patches = _router_patches(chat_router, fake_call_model)
        for p in patches:
            p.start()
        try:
            ws_task = asyncio.create_task(chat_router.chat_websocket(ws))
            await asyncio.wait_for(started.wait(), timeout=2.0)
            await ws.inbox.put({"type": "cancel", "tab_id": "tab-B"})
            await asyncio.sleep(0.05)
            assert not cancelled.is_set()
            release.set()
            await asyncio.sleep(0.05)
            await ws.inbox.put(None)
            await asyncio.wait_for(ws_task, timeout=2.0)
        finally:
            for p in patches:
                p.stop()
        assert not cancelled.is_set()
        # tab-B's queued cancel is acked with tab-B tagged frames only.
        b_frames = [m for m in ws.sent if m.get("cancelled") or m.get("type") == "cancelled"]
        assert b_frames and all(m.get("tab_id") == "tab-B" for m in b_frames), ws.sent


class _BlockingDrainStdin:
    def __init__(self) -> None:
        self.written: list[bytes] = []
        self.drain_started = asyncio.Event()

    def write(self, data: bytes) -> None:
        self.written.append(data)

    async def drain(self) -> None:
        self.drain_started.set()
        await asyncio.sleep(30)


class _DrainProc:
    def __init__(self) -> None:
        self._rc: Optional[int] = None
        self.stdin = _BlockingDrainStdin()
        self.killed = False

        class _Out:
            async def readline(self_inner) -> bytes:
                await asyncio.sleep(30)
                return b""

        class _Err:
            async def read(self_inner) -> bytes:
                return b""

        self.stdout = _Out()
        self.stderr = _Err()

    @property
    def returncode(self) -> Optional[int]:
        return self._rc

    def kill(self) -> None:
        self.killed = True
        self._rc = -9

    async def wait(self) -> int:
        return self._rc or 0


class TestClaudeCancelDuringDrainEvicts:
    @pytest.fixture(autouse=True)
    def _reset(self):
        import services.claude_code_provider as ccp

        ccp._warm_procs.clear()
        ccp._warm_proc_locks.clear()
        ccp._warm_proc_fingerprints.clear()
        yield
        ccp._warm_procs.clear()
        ccp._warm_proc_locks.clear()
        ccp._warm_proc_fingerprints.clear()

    @pytest.mark.asyncio
    async def test_cancel_during_drain_evicts_warm_proc(self):
        import services.claude_code_provider as ccp

        proc = _DrainProc()

        class _WS:
            async def send_json(self, data):
                pass

        patches = [
            patch("services.claude_code_provider._find_claude_binary", return_value="/usr/bin/claude"),
            patch("services.claude_code_provider.is_claude_code_available", new=AsyncMock(return_value=True)),
            patch("routers.agents.register_chat_session", new=AsyncMock()),
            patch("routers.agents.complete_chat_session", new=AsyncMock()),
            patch("services.chat_providers._get_boot_context", return_value=""),
            patch("services.claude_code_provider.asyncio.create_subprocess_exec", new=AsyncMock(return_value=proc)),
        ]
        for p in patches:
            p.start()
        try:
            task = asyncio.create_task(
                ccp.stream_chat([{"role": "user", "content": "big message"}], _WS(), tab_id="tab-drain")
            )
            await asyncio.wait_for(proc.stdin.drain_started.wait(), timeout=2.0)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        finally:
            for p in patches:
                p.stop()
        assert proc.stdin.written, "stdin write must have happened before the cancel"
        assert proc.killed, "Warm process must be killed when cancel lands during drain"
        assert "tab-drain" not in ccp._warm_procs


# ---------------------------------------------------------------------------
# 12. Gemini resume rules
# ---------------------------------------------------------------------------


class _GFakeProc:
    def __init__(self, sid: str, text: str) -> None:
        lines = [
            json.dumps({"type": "init", "session_id": sid, "model": "flash"}) + "\n",
            json.dumps({"type": "message", "role": "assistant", "content": text, "delta": True}) + "\n",
            json.dumps({"type": "result", "status": "success", "stats": {"input_tokens": 1, "output_tokens": 1}}) + "\n",
        ]
        self._lines = [ln.encode() for ln in lines]

        class _Out:
            async def readline(s) -> bytes:
                return self._lines.pop(0) if self._lines else b""

        class _Err:
            async def read(s) -> bytes:
                return b""

        self.stdout = _Out()
        self.stderr = _Err()

    @property
    def returncode(self) -> int:
        return 0

    async def wait(self) -> int:
        return 0

    def kill(self) -> None:
        pass


class _GWS:
    def __init__(self) -> None:
        self.messages: list[dict] = []

    async def send_json(self, data: dict) -> None:
        self.messages.append(data)


@pytest.fixture
def _gemini_env():
    import services.gemini_cli_provider as gcp

    gcp._gemini_tab_sessions.clear()
    argv: list[list[str]] = []
    procs: list[_GFakeProc] = []

    async def fake_exec(*args, **kwargs):
        argv.append(list(args))
        return procs.pop(0)

    with (
        patch("services.gemini_cli_provider._find_gemini_binary", return_value="/usr/local/bin/gemini"),
        patch("asyncio.create_subprocess_exec", side_effect=fake_exec),
    ):
        yield gcp, argv, procs
    gcp._gemini_tab_sessions.clear()


def _prompt(argv: list[str]) -> str:
    return argv[argv.index("-p") + 1]


@pytest.mark.asyncio
async def test_gemini_does_not_resume_after_a_claude_turn(_gemini_env):
    gcp, argv, procs = _gemini_env
    procs.extend([_GFakeProc("sid-1", "Gemini one"), _GFakeProc("sid-2", "Gemini two")])
    tab = "tab-mixed"

    await gcp.stream_chat([{"role": "user", "content": "Q1"}], _GWS(), tab_id=tab)
    assert gcp.get_gemini_session_id(tab) == "sid-1"

    # A Claude turn happened in between (transformed to user-role context).
    msgs = [
        {"role": "user", "content": "Q1"},
        {"role": "assistant", "content": "Gemini one"},
        {"role": "user", "content": "Q2 for claude"},
        {"role": "user", "content": "[Claude]: CLAUDE_ONLY_ANSWER"},
        {"role": "user", "content": "Q3"},
    ]
    await gcp.stream_chat(msgs, _GWS(), tab_id=tab)
    second = argv[1]
    assert "--resume" not in second
    assert "CLAUDE_ONLY_ANSWER" in _prompt(second)


@pytest.mark.asyncio
async def test_gemini_does_not_resume_when_assistant_turn_came_from_elsewhere(_gemini_env):
    gcp, argv, procs = _gemini_env
    procs.extend([_GFakeProc("sid-1", "Gemini one"), _GFakeProc("sid-2", "Gemini two")])
    tab = "tab-mixed-2"
    await gcp.stream_chat([{"role": "user", "content": "Q1"}], _GWS(), tab_id=tab)
    msgs = [
        {"role": "user", "content": "Q1"},
        {"role": "assistant", "content": "Gemini one"},
        {"role": "user", "content": "Q2"},
        {"role": "assistant", "content": "OTHER_ASSISTANT"},
        {"role": "user", "content": "Q3"},
    ]
    await gcp.stream_chat(msgs, _GWS(), tab_id=tab)
    assert "--resume" not in argv[1]
    assert "OTHER_ASSISTANT" in _prompt(argv[1])


@pytest.mark.asyncio
async def test_gemini_resume_resends_system_prompt(_gemini_env):
    gcp, argv, procs = _gemini_env
    procs.extend([_GFakeProc("sid-1", "Gemini one"), _GFakeProc("sid-1", "Gemini two")])
    tab = "tab-sys"
    await gcp.stream_chat([{"role": "user", "content": "Q1"}], _GWS(), tab_id=tab, system_prompt="STANDING_RULES")
    await gcp.stream_chat(
        [
            {"role": "user", "content": "Q1"},
            {"role": "assistant", "content": "Gemini one"},
            {"role": "user", "content": "Q2_ONLY"},
        ],
        _GWS(),
        tab_id=tab,
        system_prompt="STANDING_RULES",
    )
    second = argv[1]
    assert "--resume" in second
    p = _prompt(second)
    assert "STANDING_RULES" in p
    assert "Q2_ONLY" in p
    assert "Q1" not in p
