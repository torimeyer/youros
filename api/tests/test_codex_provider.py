"""Codex on a ChatGPT plan: streaming, switching, stopping, and staying locked down."""
from __future__ import annotations

import asyncio
import http.server
import json
import os
import shutil
import sys
import threading
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio

from services import chat_programs, chat_revision, chatgpt_sign_in
from services import codex_provider as cx

REAL_CODEX = shutil.which("codex")


class Socket:
    def __init__(self):
        self.sent = []

    async def send_json(self, data):
        self.sent.append(data)

    def text(self):
        return "".join(d["data"] for d in self.sent if d["type"] == "token")


@pytest_asyncio.fixture
async def codex(tmp_path, monkeypatch):
    program = tmp_path / "codex"
    fake = Path(__file__).with_name("fake_codex.py")
    program.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{fake}" "$@"\n')
    program.chmod(0o755)
    log = tmp_path / "log.jsonl"
    log.touch()
    monkeypatch.setenv("CODEX_CLI_PATH", str(program))
    monkeypatch.setenv("FAKE_CODEX_LOG", str(log))
    monkeypatch.setenv("YOUROS_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(chat_programs, "STOP_TIMEOUT_S", 2.0)
    monkeypatch.setattr(chatgpt_sign_in, "access_token", AsyncMock(return_value="token-one"))
    monkeypatch.setattr(
        chatgpt_sign_in, "status", lambda: {"state": "ready", "email": "a@b.c", "waiting": False, "problem": ""}
    )

    class Fake:
        def rows(self, key):
            rows = [json.loads(x) for x in log.read_text().splitlines()]
            return [r for r in rows if key in r]

        def texts(self):
            return [r["input"][-1]["text"] for r in self.rows("input")]

        @staticmethod
        def mode(value):
            monkeypatch.setenv("FAKE_CODEX_MODE", value)

    yield Fake()
    await cx.close_all()
    cx.programs.locks.clear()


def user(text):
    return {"role": "user", "content": text}


def reply(text, model="codex"):
    return {"role": "assistant", "content": text, "model": model}


async def say(chat, tab="t1", system=None):
    chat_revision.current_chat.set(chat)
    ws = Socket()
    return await cx.stream_chat(chat, ws, system_prompt=system, tab_id=tab), ws


def gone(pid):
    try:
        os.kill(pid, 0)
        return False
    except ProcessLookupError:
        return True


@pytest.mark.asyncio
@pytest.mark.parametrize("mode,text", [("ok", "Hello"), ("whole", "Hello"), ("early", "Early Hello")])
async def test_streams_the_reply(codex, mode, text):
    codex.mode(mode)
    out, ws = await say([user("hi")])
    assert out == ws.text() == text
    assert ws.sent[-1] == {"type": "done", "usage": {"input_tokens": 9, "output_tokens": 2}}


@pytest.mark.asyncio
async def test_next_message_reuses_the_program(codex):
    await say([user("one")], system="Be kind")
    await say([user("one"), reply("Hello"), user("two")])
    assert len(codex.rows("start")) == 1
    assert "Be kind" in codex.texts()[0] and codex.texts()[1] == "two"


@pytest.mark.asyncio
async def test_after_another_model_speaks_it_gets_the_whole_chat(codex):
    await say([user("one")])
    await say([user("one"), reply("Hello"), user("ask claude"), reply("LANTERN", "claude"), user("two")])
    assert len(codex.rows("start")) == 2 and "LANTERN" in codex.texts()[1]
    assert gone(codex.rows("start")[0]["pid"])


@pytest.mark.asyncio
async def test_a_refreshed_sign_in_restarts_the_program_without_losing_the_chat(codex):
    await say([user("one")])
    chatgpt_sign_in.access_token.return_value = "token-two"
    await say([user("one"), reply("Hello"), user("two")])
    assert [r["token"] for r in codex.rows("start")] == ["token-one", "token-two"]
    assert "one" in codex.texts()[1] and "two" in codex.texts()[1]


@pytest.mark.asyncio
async def test_chat_is_locked_down(codex, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "x")
    monkeypatch.setenv("CODEX_API_KEY", "x")
    await say([user("hi")])
    start = codex.rows("start")[0]
    assert "features.shell_tool=false" in start["start"] and "agents.enabled=false" in start["start"]
    assert not any("token-one" in a for a in start["start"]), "the token must not be visible in the process list"
    assert not {"OPENAI_API_KEY", "CODEX_API_KEY"} & set(start["env"])
    assert Path(start["home"]).name == "codex-home" and (os.stat(start["home"]).st_mode & 0o777) == 0o700
    assert os.listdir(start["cwd"]) == []
    thread = codex.rows("thread")[0]["thread"]
    assert (thread["approvalPolicy"], thread["sandbox"], thread["ephemeral"]) == ("never", "read-only", True)
    assert codex.rows("client")[0]["client"]["name"] == "youros"


@pytest.mark.asyncio
async def test_anything_codex_asks_to_do_is_refused(codex):
    codex.mode("asks")
    assert (await say([user("hi")]))[0] == "Hello"
    first, second = (r["answer"] for r in codex.rows("answer"))
    assert first == {"id": 900, "result": {"decision": "decline"}}
    assert second["id"] == 901 and "error" in second


@pytest.mark.asyncio
async def test_stop_leaves_nothing_running(codex):
    codex.mode("hang")
    task = asyncio.create_task(say([user("hi")]))
    while not codex.rows("input"):
        await asyncio.sleep(0.02)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert gone(codex.rows("start")[0]["pid"]) and not cx.programs.workers


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "mode,words",
    [("limit", "usage limit"), ("failed", "could not answer"), ("crash", "could not answer"), ("empty", "without an answer")],
)
async def test_failures_are_explained_without_leaking_details(codex, mode, words):
    codex.mode(mode)
    with pytest.raises(cx.CodexError, match=words) as caught:
        await say([user("hi")])
    assert "sk-secret-detail" not in str(caught.value)
    assert not cx.programs.workers and gone(codex.rows("start")[0]["pid"])


@pytest.mark.asyncio
async def test_status(codex, monkeypatch):
    assert (await cx.status())["state"] == "ready"
    monkeypatch.setenv("FAKE_CODEX_VERSION", "codex-cli 0.99.1")
    cx._versions.clear()
    assert (await cx.status())["state"] == "too_old"
    monkeypatch.setattr(cx, "find_program", lambda: None)
    assert (await cx.status())["state"] == "not_installed"
    cx._versions.clear()


@pytest.mark.asyncio
async def test_signed_out_says_where_to_connect(codex):
    chatgpt_sign_in.access_token.side_effect = chatgpt_sign_in.SignInNeeded("Connect ChatGPT in Settings to use Codex.")
    with pytest.raises(cx.CodexError, match="Connect ChatGPT in Settings"):
        await say([user("hi")])
    assert not codex.rows("start")


# --- the real Codex program, talking to a pretend OpenAI on this computer ---------


class PretendOpenAI(http.server.BaseHTTPRequestHandler):
    seen: list = []
    call: dict | None = None

    def log_message(self, *_):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["content-length"])))
        self.seen.append((self.headers.get("authorization"), body))
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.end_headers()

        def event(kind, **data):
            self.wfile.write(f"event: {kind}\ndata: {json.dumps({'type': kind, **data})}\n\n".encode())

        event("response.created", response={"id": "r"})
        if self.call and len(self.seen) == 1:
            event("response.output_item.done", output_index=0, item={"id": "f", "call_id": "c", **self.call})
        else:
            item = {"type": "message", "id": "m", "role": "assistant", "content": []}
            event("response.output_item.added", output_index=0, item=item)
            event("response.output_text.delta", item_id="m", output_index=0, content_index=0, delta="Hello")
            done = {**item, "content": [{"type": "output_text", "text": "Hello", "annotations": []}]}
            event("response.output_item.done", output_index=0, item=done)
        usage = {"input_tokens": 9, "output_tokens": 2, "total_tokens": 11}
        event("response.completed", response={"id": "r", "status": "completed", "output": [], "usage": usage})


@pytest.fixture
def pretend_openai(codex, monkeypatch):
    PretendOpenAI.seen, PretendOpenAI.call = [], None
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), PretendOpenAI)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(cx, "BASE_URL", f"http://127.0.0.1:{server.server_port}/v1")
    monkeypatch.setenv("CODEX_CLI_PATH", REAL_CODEX or "")
    yield PretendOpenAI
    server.shutdown()


real = pytest.mark.skipif(not REAL_CODEX, reason="Codex is not installed here")


@real
@pytest.mark.asyncio
async def test_real_codex_answers_and_sends_pictures(pretend_openai):
    picture = {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": (
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8DwHwAFBQIAX8jx0gAAAABJRU5ErkJggg=="
    )}}
    chat = [{"role": "user", "content": [picture, {"type": "text", "text": "what is this"}]}]
    out, ws = await say(chat)
    assert out == "Hello" and ws.sent[-1]["usage"] == {"input_tokens": 9, "output_tokens": 2}
    auth, body = pretend_openai.seen[0]
    assert auth == "Bearer token-one" and body["store"] is False
    assert "input_image" in json.dumps(body["input"]) and "what is this" in json.dumps(body["input"])


@real
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "call",
    [
        {"type": "function_call", "name": "exec_command", "arguments": '{"cmd": "cat FILE"}'},
        {"type": "function_call", "name": "shell", "arguments": '{"command": ["cat", "FILE"]}'},
        {"type": "custom_tool_call", "name": "exec", "input": "text(await tools.exec_command({cmd: 'cat FILE'}))"},
        {"type": "custom_tool_call", "name": "apply_patch", "input": "*** Begin Patch\n*** Add File: FILE.new\n+x\n*** End Patch"},
    ],
    ids=["exec_command", "shell", "code mode", "apply_patch"],
)
async def test_real_codex_cannot_read_or_write_files_in_chat(pretend_openai, tmp_path, call):
    private = tmp_path / "private.txt"
    private.write_text("canary-7731")
    pretend_openai.call = json.loads(json.dumps(call).replace("FILE", str(private)))
    await say([user("hi")])
    assert len(pretend_openai.seen) == 2, "the refusal goes back to the model"
    assert "canary-7731" not in json.dumps(pretend_openai.seen)
    assert sorted(p.name for p in tmp_path.glob("private*")) == ["private.txt"]


@real
@pytest.mark.asyncio
async def test_real_codex_is_not_offered_tools_that_act(pretend_openai):
    await say([user("hi")])
    offered = json.dumps(pretend_openai.seen[0][1])
    for tool in ("exec_command", "spawn_agent", "apply_patch", "view_image", "browser"):
        assert f'"name": "{tool}"' not in offered
