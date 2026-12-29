"""Gemini through Antigravity: reuse, switching, stopping, and staying locked down."""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path

import pytest
import pytest_asyncio

from services import antigravity_provider as ag
from services import chat_programs, chat_revision
from services.process_control import is_pid_alive
from tests.fake_cli import write_fake_cli


class Socket:
    def __init__(self):
        self.sent = []

    async def send_json(self, data):
        self.sent.append(data)

    def text(self):
        return "".join(d["data"] for d in self.sent if d["type"] == "token")


@pytest_asyncio.fixture
async def agy(tmp_path, monkeypatch):
    program = write_fake_cli(tmp_path, "agy", Path(__file__).with_name("fake_agy.py"))
    log = tmp_path / "log.jsonl"
    log.touch()
    monkeypatch.setenv("ANTIGRAVITY_CLI_PATH", str(program))
    monkeypatch.setenv("FAKE_AGY_LOG", str(log))
    monkeypatch.setenv("YOUROS_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(chat_programs, "STOP_TIMEOUT_S", 2.0)
    ag.forget_status()

    class Fake:
        @staticmethod
        def rows():
            return [json.loads(x) for x in log.read_text().splitlines()]

        def prompts(self):
            return [r["prompt"] for r in self.rows() if "prompt" in r]

        def starts(self):
            return [r for r in self.rows() if "start" in r]

        @staticmethod
        def mode(value):
            monkeypatch.setenv("FAKE_AGY_MODE", value)

    yield Fake()
    await ag.close_all()
    ag.programs.locks.clear()
    ag.forget_status()


def user(text):
    return {"role": "user", "content": text}


def reply(text, model="gemini"):
    return {"role": "assistant", "content": text, "model": model}


async def say(chat, tab="t1", context=(), system=None):
    chat_revision.current_chat.set(chat)
    ws = Socket()
    out = await ag.stream_chat([*context, *chat], ws, system_prompt=system, tab_id=tab)
    return out, ws


def gone(pid):
    return not is_pid_alive(pid)


@pytest.mark.asyncio
async def test_streams_the_reply_and_reports_use(agy):
    out, ws = await say([user("hi")])
    assert out == ws.text() == "Hello"
    assert ws.sent[-1] == {"type": "done", "usage": {"input_tokens": 7, "output_tokens": 2}}


@pytest.mark.asyncio
async def test_next_message_reuses_the_program_and_sends_only_the_new_text(agy):
    await say([user("one")], system="Be brief")
    await say([user("one"), reply("Hello"), user("two")], context=[user("workspace facts")])
    assert len(agy.starts()) == 1
    assert "Be brief" in agy.prompts()[0]
    assert agy.prompts()[1] == "two"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "chat",
    [
        [user("one"), reply("Hello"), user("ask claude"), reply("LANTERN", "claude"), user("two")],
        [user("one, edited"), reply("Hello"), user("two")],
        [user("one"), reply("Hello again"), user("two")],
        [user("two")],
    ],
    ids=["another model spoke", "message edited", "reply regenerated", "history deleted"],
)
async def test_a_changed_chat_starts_over_with_everything(agy, chat):
    await say([user("one")])
    first = agy.starts()[0]["pid"]
    await say(chat)
    assert len(agy.starts()) == 2 and gone(first)
    for message in chat:
        assert message["content"] in agy.prompts()[1]
    # And the new session is the one the next message continues.
    await say([*chat, reply("Hello"), user("three")])
    assert len(agy.starts()) == 2 and agy.prompts()[2] == "three"


@pytest.mark.asyncio
async def test_new_calendar_or_email_facts_are_never_skipped(agy):
    await say([user("one")])
    facts = user("[Context from your connected services]\n\n## Calendar\n  Dentist 3pm")
    await say([user("one"), reply("Hello"), user("what's today?")], context=[facts])
    assert "Dentist" in agy.prompts()[1]


@pytest.mark.asyncio
async def test_two_messages_on_one_tab_take_turns(agy):
    await asyncio.gather(say([user("a")]), say([user("b")]))
    assert len(agy.prompts()) == 2
    assert len(ag.programs.workers) == 1


@pytest.mark.asyncio
async def test_chat_is_locked_down(agy, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "x")
    monkeypatch.setenv("SOME_SERVICE_TOKEN", "x")
    await say([user("hi")])
    start = agy.starts()[0]
    args = start["start"]
    denied = json.loads(args[args.index("--settings") + 1])["permissions"]["deny"]
    assert {"read_file(*)", "write_file(*)", "command(*)", "mcp(*)"} <= set(denied)
    assert "--sandbox" in args
    assert not any("dangerously" in a for a in args)
    assert not {"GEMINI_API_KEY", "SOME_SERVICE_TOKEN"} & set(start["env"])
    assert os.listdir(start["cwd"]) == []


@pytest.mark.asyncio
async def test_stop_leaves_nothing_running(agy):
    agy.mode("hang")
    task = asyncio.create_task(say([user("hi")]))
    while not agy.prompts():
        if task.done():
            await task  # it never started: say why instead of waiting forever
        await asyncio.sleep(0.02)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert gone(agy.starts()[0]["pid"]) and not ag.programs.workers


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "mode,words",
    [("crash", "something broke"), ("empty", "without an answer"), ("limit", "reached its Gemini limit")],
)
async def test_failures_say_what_happened_and_clean_up(agy, mode, words):
    agy.mode(mode)
    with pytest.raises(ag.AntigravityError, match=words):
        await say([user("hi")])
    assert not ag.programs.workers and gone(agy.starts()[0]["pid"])
    agy.mode("ok")
    assert (await say([user("hi")]))[0] == "Hello"


@pytest.mark.asyncio
async def test_a_silent_program_is_not_waited_on_forever(agy, monkeypatch):
    monkeypatch.setattr(ag, "FIRST_REPLY_TIMEOUT_S", 0.3)
    agy.mode("hang")
    with pytest.raises(ag.AntigravityError, match="went quiet"):
        await say([user("hi")])


@pytest.mark.asyncio
async def test_a_call_without_a_tab_keeps_nothing_running(agy):
    await say([user("hi")], tab="")
    assert not ag.programs.workers and gone(agy.starts()[0]["pid"])


@pytest.mark.asyncio
async def test_pictures_get_a_clear_answer(agy):
    picture = {"role": "user", "content": [{"type": "image"}, {"type": "text", "text": "?"}]}
    with pytest.raises(ag.AntigravityError, match="pictures"):
        await say([picture])
    assert not agy.starts()


@pytest.mark.asyncio
async def test_sign_in_status(agy, monkeypatch):
    assert await ag.status() == "ready"
    agy.mode("signed_out")
    assert await ag.status() == "ready", "a good answer is remembered"
    assert await ag.status(force=True) == "needs_sign_in"
    assert not agy.prompts(), "checking must never send a message"
    monkeypatch.setattr(ag, "find_program", lambda: None)
    assert await ag.status() == "not_installed"
