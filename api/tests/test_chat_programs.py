"""Tests for unified TabPrograms lifecycle and saved-token usage passthrough (Item 33)."""
from __future__ import annotations

import pytest

from services import chat_revision
from services.chat_programs import TabPrograms, Worker


class _FakeWebSocket:
    def __init__(self) -> None:
        self.frames: list[dict] = []

    async def send_json(self, payload: dict) -> None:
        self.frames.append(payload)


class _FakeStdin:
    def close(self) -> None:
        pass


class _FakeProc:
    def __init__(self) -> None:
        self.returncode: int | None = None
        self.stdin = _FakeStdin()
        self.pid = 999999

    def terminate(self) -> None:
        self.returncode = 0

    def kill(self) -> None:
        self.returncode = -9

    async def wait(self) -> int:
        if self.returncode is None:
            self.returncode = 0
        return self.returncode


@pytest.mark.asyncio
async def test_tab_programs_passes_saved_token_counts_and_reuses_claude_worker():
    starts: list[str] = []
    asks: list[str] = []

    async def start(setup: str) -> Worker:
        starts.append(setup)
        return Worker(proc=_FakeProc(), setup=setup)

    async def ask(worker: Worker, question, websocket) -> tuple[str, dict]:
        asks.append(question.text)
        return "Hello from Claude", {
            "input_tokens": 120,
            "output_tokens": 45,
            "cache_read_input_tokens": 900,
            "cache_creation_input_tokens": 150,
        }

    programs = TabPrograms("claude", start, ask)
    ws = _FakeWebSocket()
    try:
        turn1_chat = [{"id": "u1", "role": "user", "content": "First question"}]
        tok1 = chat_revision.current_chat.set(turn1_chat)
        try:
            reply1 = await programs.answer(
                turn1_chat,
                system_prompt="You are helpful.",
                setup="claude-sonnet:/tmp",
                tab_id="tab-claude-1",
                websocket=ws,
            )
        finally:
            chat_revision.current_chat.reset(tok1)
        assert reply1 == "Hello from Claude"
        done_frame = next(f for f in ws.frames if f.get("type") == "done")
        assert done_frame["usage"] == {
            "input_tokens": 120,
            "output_tokens": 45,
            "cache_read_input_tokens": 900,
            "cache_creation_input_tokens": 150,
        }
        assert len(starts) == 1

        # Second turn in the same tab reuses the warm Claude worker without restarting.
        turn2_chat = [
            {"id": "u1", "role": "user", "content": "First question"},
            {"id": "a1", "role": "assistant", "content": "Hello from Claude", "model": "claude"},
            {"id": "u2", "role": "user", "content": "Follow up"},
        ]
        tok2 = chat_revision.current_chat.set(turn2_chat)
        try:
            reply2 = await programs.answer(
                turn2_chat,
                system_prompt="You are helpful.",
                setup="claude-sonnet:/tmp",
                tab_id="tab-claude-1",
                websocket=ws,
            )
        finally:
            chat_revision.current_chat.reset(tok2)
        assert reply2 == "Hello from Claude"
        assert len(starts) == 1
        assert asks[-1] == "Follow up"
    finally:
        await programs.close_all()
