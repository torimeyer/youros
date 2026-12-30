"""Tests for size-based and count-based chat history trimming and WS notice."""
from __future__ import annotations

import asyncio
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


class TestTrimChatHistoryHelper:
    def test_within_limits_keeps_all_and_returns_empty_reason(self):
        from routers.chat import _trim_chat_history

        msgs = [
            {"role": "user", "content": f"message {i}"}
            for i in range(5)
        ]
        kept, omitted, reason = _trim_chat_history(msgs, max_messages=20, max_chars=60_000)
        assert kept == msgs
        assert omitted == 0
        assert reason == ""

    def test_empty_messages_returns_empty(self):
        from routers.chat import _trim_chat_history

        kept, omitted, reason = _trim_chat_history([])
        assert kept == []
        assert omitted == 0
        assert reason == ""

    def test_count_limit_keeps_last_20_in_chronological_order(self):
        from routers.chat import _trim_chat_history

        msgs = [
            {"role": "user" if i % 2 == 0 else "assistant", "content": f"turn {i}"}
            for i in range(25)
        ]
        kept, omitted, reason = _trim_chat_history(msgs, max_messages=20, max_chars=60_000)
        assert len(kept) == 20
        assert omitted == 5
        assert reason == "count"
        assert kept[0]["content"] == "turn 5"
        assert kept[-1]["content"] == "turn 24"
        assert [m["content"] for m in kept] == [f"turn {i}" for i in range(5, 25)]

    def test_size_limit_trims_huge_messages_while_keeping_latest(self):
        from routers.chat import _trim_chat_history

        msgs = [
            {"role": "user", "content": f"msg{i}:" + ("x" * 24_995)}
            for i in range(5)
        ]
        kept, omitted, reason = _trim_chat_history(msgs, max_messages=20, max_chars=60_000)
        assert len(kept) == 2
        assert omitted == 3
        assert reason == "size"
        assert kept[0]["content"].startswith("msg3:")
        assert kept[1]["content"].startswith("msg4:")

    def test_both_count_and_size_limits_returns_both_reason(self):
        from routers.chat import _trim_chat_history

        msgs = [
            {"role": "user", "content": f"m{i}:" + ("y" * 24_995)}
            for i in range(25)
        ]
        kept, omitted, reason = _trim_chat_history(msgs, max_messages=20, max_chars=60_000)
        assert len(kept) == 2
        assert omitted == 23
        assert reason == "both"
        assert kept[0]["content"].startswith("m23:")
        assert kept[1]["content"].startswith("m24:")

    def test_single_huge_current_message_is_never_dropped(self):
        from routers.chat import _trim_chat_history

        huge = [{"role": "user", "content": "a" * 120_000}]
        kept, omitted, reason = _trim_chat_history(huge, max_messages=20, max_chars=60_000)
        assert kept == huge
        assert omitted == 0
        assert reason == ""

    def test_huge_current_message_drops_older_turns_only(self):
        from routers.chat import _trim_chat_history

        msgs = [
            {"role": "user", "content": "short earlier question"},
            {"role": "assistant", "content": "short earlier reply"},
            {"role": "user", "content": "z" * 80_000},
        ]
        kept, omitted, reason = _trim_chat_history(msgs, max_messages=20, max_chars=60_000)
        assert len(kept) == 1
        assert kept[0] is msgs[-1]
        assert omitted == 2
        assert reason == "size"

    def test_list_of_blocks_content_measured_safely_without_counting_base64(self):
        from routers.chat import _trim_chat_history

        huge_base64 = "A" * 200_000
        msgs = [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "Look at this screenshot"},
                    {
                        "type": "image",
                        "source": {
                            "type": "base64",
                            "media_type": "image/png",
                            "data": huge_base64,
                        },
                    },
                    None,
                    42,
                    {"type": "unknown", "nested": {"x": 1}},
                ],
            },
            {"role": "assistant", "content": "I see the screenshot."},
            {"role": "user", "content": [{"type": "text", "text": "Thanks!"}]},
        ]
        kept, omitted, reason = _trim_chat_history(msgs, max_messages=20, max_chars=500)
        assert len(kept) == 3
        assert omitted == 0
        assert reason == ""

    def test_list_of_blocks_large_text_still_triggers_size_trim(self):
        from routers.chat import _trim_chat_history

        msgs = [
            {"role": "user", "content": [{"type": "text", "text": "p" * 400}]},
            {"role": "user", "content": [{"type": "text", "text": "q" * 400}]},
        ]
        kept, omitted, reason = _trim_chat_history(msgs, max_messages=20, max_chars=500)
        assert len(kept) == 1
        assert kept[0] is msgs[1]
        assert omitted == 1
        assert reason == "size"


class TestChatWebsocketHistoryTrimmedNotice:
    @pytest.mark.asyncio
    async def test_older_messages_become_a_short_recap_without_a_warning(self):
        import routers.chat as chat_router

        received_messages: list[dict] = []

        async def fake_call_model(provider, messages, websocket, *args, **kwargs):
            received_messages.extend(messages)
            await websocket.send_json({"type": "token", "data": "ok"})
            await websocket.send_json({"type": "done"})
            return "ok"

        ws = _AsyncFakeWS()
        large_history = [
            {"role": "user", "content": f"turn-{i}:" + ("x" * 25_000)}
            for i in range(5)
        ]
        await ws.inbox.put({
            "model": "@claude",
            "tab_id": "tab-trim-1",
            "messages": large_history,
        })
        await ws.inbox.put(None)

        patches = _router_patches(chat_router, fake_call_model)
        for p in patches:
            p.start()
        try:
            await asyncio.wait_for(chat_router.chat_websocket(ws), timeout=3.0)
        finally:
            for p in patches:
                p.stop()

        trim_frames = [m for m in ws.sent if m.get("type") == "history_trimmed"]
        assert trim_frames == []
        assert len(received_messages) == 3
        recap = received_messages[0]["content"]
        assert recap.startswith("[The first request in this chat]\nPerson: turn-0:")
        assert "[Earlier in this chat, shortened]" in recap
        assert all(f"Person: turn-{i}:" in recap for i in range(3))
        opening, rest = recap.split("[Earlier in this chat, shortened]")
        assert len(opening) < 4_200
        assert len(rest) < 1_000
        assert received_messages[-1]["content"].startswith("turn-4:")

    @pytest.mark.asyncio
    async def test_ws_emits_no_history_trimmed_frame_when_within_limits(self):
        import routers.chat as chat_router

        async def fake_call_model(provider, messages, websocket, *args, **kwargs):
            await websocket.send_json({"type": "token", "data": "ok"})
            await websocket.send_json({"type": "done"})
            return "ok"

        ws = _AsyncFakeWS()
        await ws.inbox.put({
            "model": "@claude",
            "tab_id": "tab-small-1",
            "messages": [
                {"role": "user", "content": "hi"},
                {"role": "assistant", "content": "hello"},
                {"role": "user", "content": "how are you?"},
            ],
        })
        await ws.inbox.put(None)

        patches = _router_patches(chat_router, fake_call_model)
        for p in patches:
            p.start()
        try:
            await asyncio.wait_for(chat_router.chat_websocket(ws), timeout=3.0)
        finally:
            for p in patches:
                p.stop()

        trim_frames = [m for m in ws.sent if m.get("type") == "history_trimmed"]
        assert trim_frames == []


def test_the_recap_keeps_the_first_request_and_how_each_message_ends():
    """A rule at the end of the first request must survive a long chat."""
    from routers.chat import _shorten_older_messages

    rule = "Never touch the billing page."
    first = {"role": "user", "content": "Build me a dashboard. " + "Details. " * 200 + rule}
    later = [
        {"role": "user" if n % 2 else "assistant", "content": f"note {n} " + "x " * 600 + f"end {n}"}
        for n in range(40)
    ]
    recap = _shorten_older_messages([first, *later])["content"]
    assert rule in recap
    assert recap.count("Build me a dashboard.") == 1
    assert "note 39" in recap and "end 39" in recap
    assert len(recap) < 13_000
