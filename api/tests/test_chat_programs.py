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


@pytest.mark.asyncio
async def test_tab_programs_reused_session_injects_decision_delta_and_handles_retirement(tmp_path, monkeypatch):
    from services import decisions_store

    monkeypatch.setenv("YOUROS_HOME", str(tmp_path / "youros"))
    repo_a = tmp_path / "repo_a"
    repo_b = tmp_path / "repo_b"
    repo_a.mkdir()
    repo_b.mkdir()

    active_repo = {"path": repo_a}
    monkeypatch.setattr("services.decisions_store.resolve_repo_root", lambda repo_root=None: active_repo["path"].resolve())

    decisions_store.record_decision("DB", "Postgres", repo_root=repo_a)
    decisions_store.record_decision("Cache", "Redis", repo_root=repo_a)

    starts: list[str] = []
    asks: list[str] = []
    fail_next = {"flag": False}

    async def start(setup: str) -> Worker:
        starts.append(setup)
        return Worker(proc=_FakeProc(), setup=setup)

    async def ask(worker: Worker, question, websocket) -> tuple[str, dict]:
        asks.append(question.text)
        if fail_next["flag"]:
            fail_next["flag"] = False
            raise RuntimeError("transient network error")
        return "ok", {"input_tokens": 10, "output_tokens": 5}

    programs = TabPrograms("codex", start, ask)
    ws = _FakeWebSocket()
    try:
        # Turn 1: fresh session
        c1 = [{"id": "u1", "role": "user", "content": "Hello"}]
        tok = chat_revision.current_chat.set(c1)
        try:
            await programs.answer(c1, system_prompt="sys", setup="s", tab_id="t1", websocket=ws)
        finally:
            chat_revision.current_chat.reset(tok)
        assert len(starts) == 1

        # Retire Cache, keep DB -> Turn 2 on t1 fails! Worker is dropped and state is NOT advanced.
        decisions_store.retire_decision("Cache", repo_root=repo_a)
        fail_next["flag"] = True
        c2 = [
            {"id": "u1", "role": "user", "content": "Hello"},
            {"id": "a1", "role": "assistant", "content": "ok", "model": "codex"},
            {"id": "u2", "role": "user", "content": "Check cache"},
        ]
        tok = chat_revision.current_chat.set(c2)
        try:
            with pytest.raises(RuntimeError):
                await programs.answer(c2, system_prompt="sys", setup="s", tab_id="t1", websocket=ws)
        finally:
            chat_revision.current_chat.reset(tok)
        assert "[Project Decisions Updated]" in asks[-1]
        assert "Retired since last turn: cache" in asks[-1]

        # Retry the SAME failed tab t1: starts fresh with updated system_prompt containing current decisions
        tok = chat_revision.current_chat.set(c2)
        try:
            await programs.answer(
                c2,
                system_prompt="sys\n" + decisions_store.format_active_decisions_block(
                    decisions_store.resolve_decisions(repo_a)["active"]
                ),
                setup="s",
                tab_id="t1",
                websocket=ws,
            )
        finally:
            chat_revision.current_chat.reset(tok)
        assert "Postgres" in asks[-1]
        assert "Redis" not in asks[-1]

        # Now on live reused tab t1, add Queue and retire DB -> reused turn injects delta!
        decisions_store.record_decision("Queue", "NATS", repo_root=repo_a)
        decisions_store.retire_decision("DB", repo_root=repo_a)

        c3 = [
            *c2,
            {"id": "a2", "role": "assistant", "content": "ok", "model": "codex"},
            {"id": "u3", "role": "user", "content": "What changed?"},
        ]
        tok = chat_revision.current_chat.set(c3)
        try:
            await programs.answer(c3, system_prompt="sys", setup="s", tab_id="t1", websocket=ws)
        finally:
            chat_revision.current_chat.reset(tok)

        assert "[Project Decisions Updated]" in asks[-1]
        assert "Retired since last turn: db" in asks[-1]
        assert "NATS" in asks[-1]
        assert "What changed?" in asks[-1]

        # Switching active repo_root must invalidate reuse and start a fresh worker
        starts_before_switch = len(starts)
        active_repo["path"] = repo_b
        c4 = [
            *c3,
            {"id": "a3", "role": "assistant", "content": "ok", "model": "codex"},
            {"id": "u4", "role": "user", "content": "Now in repo B"},
        ]
        tok = chat_revision.current_chat.set(c4)
        try:
            await programs.answer(c4, system_prompt="sys", setup="s", tab_id="t1", websocket=ws)
        finally:
            chat_revision.current_chat.reset(tok)
        assert len(starts) == starts_before_switch + 1
    finally:
        await programs.close_all()
