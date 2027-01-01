"""Codex on a ChatGPT plan: streaming, switching, stopping, and staying locked down."""
from __future__ import annotations

import asyncio
import http.server
import json
import os
import shutil
import threading
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio

from services import chat_programs, chat_revision, chatgpt_sign_in
from services import codex_provider as cx
from services.process_control import is_pid_alive
from tests.fake_cli import write_fake_cli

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
    program = write_fake_cli(tmp_path, "codex", Path(__file__).with_name("fake_codex.py"))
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


async def say(chat, tab="t1", system=None, dynamic_tools=None, tool_runner=None):
    chat_revision.current_chat.set(chat)
    ws = Socket()
    return await cx.stream_chat(
        chat,
        ws,
        system_prompt=system,
        tab_id=tab,
        dynamic_tools=dynamic_tools,
        tool_runner=tool_runner,
    ), ws


def gone(pid):
    return not is_pid_alive(pid)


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
    assert Path(start["home"]).name == "codex-home"
    if os.name != "nt":  # Windows uses an access list, not permission bits
        assert (os.stat(start["home"]).st_mode & 0o777) == 0o700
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
@pytest.mark.pretend_ai_server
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
@pytest.mark.pretend_ai_server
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
@pytest.mark.pretend_ai_server
@pytest.mark.asyncio
async def test_real_codex_is_not_offered_tools_that_act(pretend_openai):
    await say([user("hi")])
    offered = json.dumps(pretend_openai.seen[0][1])
    for tool in ("exec_command", "spawn_agent", "apply_patch", "view_image", "browser"):
        assert f'"name": "{tool}"' not in offered


_SAMPLE_DYNAMIC_TOOLS = [
    {
        "name": "read_file",
        "description": "Read a file inside the workspace.",
        "input_schema": {
            "type": "object",
            "properties": {"path": {"type": "string"}},
            "required": ["path"],
        },
    }
]


@pytest.mark.asyncio
async def test_dynamic_tools_executes_allowlisted_tool_and_emits_canonical_frames(codex):
    codex.mode("tool_call_and_ask")
    ran: list[tuple[str, dict]] = []

    async def runner(name: str, args: dict) -> tuple[str, bool]:
        ran.append((name, args))
        return ("# Workspace README", False)

    out, ws = await say([user("read readme")], dynamic_tools=_SAMPLE_DYNAMIC_TOOLS, tool_runner=runner)
    assert out == "Hello"
    assert ran == [("read_file", {"path": "README.md"})]

    # Verify startup flags: code_mode_host enabled, all other 19 FEATURES_OFF still disabled, agents disabled
    start = codex.rows("start")[0]
    assert "features.code_mode_host=true" in start["start"]
    assert "features.code_mode_host=false" not in start["start"]
    assert "features.shell_tool=false" in start["start"]
    assert "agents.enabled=false" in start["start"]
    for feat in cx._TOOLS_FEATURES_OFF:
        assert f"features.{feat}=false" in start["start"]

    # Verify experimentalApi capability and dynamicTools sent in thread/start
    init_params = codex.rows("init_params")[0]["init_params"]
    assert init_params.get("capabilities") == {"experimentalApi": True}
    thread = codex.rows("thread")[0]["thread"]
    assert (thread["approvalPolicy"], thread["sandbox"], thread["ephemeral"]) == ("never", "read-only", True)
    assert len(thread["dynamicTools"]) == 1
    assert thread["dynamicTools"][0]["name"] == "read_file"
    assert "inputSchema" in thread["dynamicTools"][0]
    assert "switch to Claude" not in thread["baseInstructions"]
    assert "\u2014" not in thread["baseInstructions"]
    assert "active workspace" in thread["baseInstructions"].lower()
    assert "do not refuse" in thread["baseInstructions"].lower()

    # Verify canonical tool_use and tool_result WS frames with actor: "codex"
    tool_uses = [m for m in ws.sent if m["type"] == "tool_use"]
    tool_results = [m for m in ws.sent if m["type"] == "tool_result"]
    assert tool_uses == [
        {
            "type": "tool_use",
            "data": {"id": "call-ok", "tool": "read_file", "input": {"path": "README.md"}, "actor": "codex"},
        }
    ]
    assert tool_results == [
        {
            "type": "tool_result",
            "data": {"id": "call-ok", "tool": "read_file", "result": "# Workspace README", "actor": "codex"},
        }
    ]

    # Verify RPC reply and that built-in approval requests are still declined
    tool_reply = codex.rows("tool_reply")[0]["tool_reply"]
    assert tool_reply == {
        "id": 914,
        "result": {
            "contentItems": [{"type": "inputText", "text": "# Workspace README"}],
            "success": True,
        },
    }
    approval_reply = codex.rows("answer")[0]["answer"]
    assert approval_reply == {"id": 915, "result": {"decision": "decline"}}


@pytest.mark.asyncio
async def test_dynamic_tools_rejects_disallowed_tool_wrong_thread_and_bad_args(codex):
    ran: list[tuple[str, dict]] = []

    async def runner(name: str, args: dict) -> tuple[str, bool]:
        ran.append((name, args))
        return ("should not run", False)

    # 1. Disallowed tool
    codex.mode("tool_call_disallowed")
    out, ws = await say([user("hi")], tab="t-disallowed", dynamic_tools=_SAMPLE_DYNAMIC_TOOLS, tool_runner=runner)
    assert out == "Hello"
    assert ran == []
    assert [m for m in ws.sent if m["type"] == "tool_use"] == []
    reply_bad = codex.rows("tool_reply")[-1]["tool_reply"]
    assert reply_bad == {"id": 911, "error": {"code": -32601, "message": "Not available in chat"}}

    # 2. Thread mismatch
    codex.mode("tool_call_wrong_thread")
    await say([user("hi")], tab="t-thread", dynamic_tools=_SAMPLE_DYNAMIC_TOOLS, tool_runner=runner)
    assert ran == []
    reply_thr = codex.rows("tool_reply")[-1]["tool_reply"]
    assert reply_thr == {"id": 912, "error": {"code": -32601, "message": "Not available in chat"}}

    # 3. Non-dict arguments
    codex.mode("tool_call_bad_args")
    await say([user("hi")], tab="t-args", dynamic_tools=_SAMPLE_DYNAMIC_TOOLS, tool_runner=runner)
    assert ran == []
    reply_args = codex.rows("tool_reply")[-1]["tool_reply"]
    assert reply_args["id"] == 913
    assert reply_args["result"]["success"] is False


@pytest.mark.asyncio
async def test_readonly_and_tool_enabled_workers_never_reuse_each_other(codex):
    async def runner(name: str, args: dict) -> tuple[str, bool]:
        return ("ok", False)

    # First turn read-only
    await say([user("one")], tab="t-sep")
    # Second turn tool-enabled on same tab must start a new worker
    await say(
        [user("one"), reply("Hello"), user("two")],
        tab="t-sep",
        dynamic_tools=_SAMPLE_DYNAMIC_TOOLS,
        tool_runner=runner,
    )
    starts = codex.rows("start")
    assert len(starts) == 2
    assert "features.code_mode_host=false" in starts[0]["start"]
    assert "features.code_mode_host=true" in starts[1]["start"]
    assert gone(starts[0]["pid"])


@real
@pytest.mark.pretend_ai_server
@pytest.mark.asyncio
async def test_real_codex_apply_patch_still_blocked_when_dynamic_tools_enabled(pretend_openai, tmp_path):
    canary = tmp_path / "canary.txt"
    canary.write_text("original-canary-9911")
    pretend_openai.call = {
        "type": "custom_tool_call",
        "name": "apply_patch",
        "input": f"*** Begin Patch\n*** Add File: {canary}.new\n+hacked\n*** End Patch",
    }

    async def runner(name: str, args: dict) -> tuple[str, bool]:
        return ("ok", False)

    await say([user("hi")], dynamic_tools=_SAMPLE_DYNAMIC_TOOLS, tool_runner=runner)
    assert len(pretend_openai.seen) == 2, "the refusal goes back to the model"
    assert canary.read_text() == "original-canary-9911"
    assert sorted(p.name for p in tmp_path.glob("canary*")) == ["canary.txt"]


@real
@pytest.mark.pretend_ai_server
@pytest.mark.asyncio
async def test_real_codex_dynamic_tool_roundtrip(pretend_openai):
    pretend_openai.call = {
        "type": "function_call",
        "name": "read_file",
        "arguments": '{"path": "README.md"}',
    }
    ran: list[tuple[str, dict]] = []

    async def runner(name: str, args: dict) -> tuple[str, bool]:
        ran.append((name, args))
        return ("REAL-CODEX-TOOL-OUTPUT-42", False)

    out, ws = await say([user("read readme")], dynamic_tools=_SAMPLE_DYNAMIC_TOOLS, tool_runner=runner)
    assert out == "Hello"
    assert ran == [("read_file", {"path": "README.md"})]
    assert len(pretend_openai.seen) == 2
    assert "REAL-CODEX-TOOL-OUTPUT-42" in json.dumps(pretend_openai.seen[1][1])
    assert any(m["type"] == "tool_use" and m["data"]["actor"] == "codex" for m in ws.sent)
    assert any(
        m["type"] == "tool_result"
        and m["data"]["actor"] == "codex"
        and m["data"]["result"] == "REAL-CODEX-TOOL-OUTPUT-42"
        for m in ws.sent
    )


@pytest.mark.asyncio
async def test_codex_runtime_provider_features_and_missing_cli_or_signin(monkeypatch):
    from services.runtime_provider import Feature, SpawnNotSupportedError, SpawnRequest

    provider = cx.CodexRuntimeProvider()
    assert provider.display_name == "Codex"
    assert provider.features() == {
        Feature.STREAMING,
        Feature.SUBAGENTS,
        Feature.ISOLATION,
        Feature.WORKTREES,
    }
    assert Feature.PLAN_MODE not in provider.features()
    assert Feature.HOOKS not in provider.features()

    claude_calls: list[SpawnRequest] = []

    async def claude_only(req: SpawnRequest):
        claude_calls.append(req)
        raise AssertionError("CodexRuntimeProvider must never call injected spawn_fn")

    provider_with_fn = cx.CodexRuntimeProvider(spawn_fn=claude_only)
    monkeypatch.setattr(cx, "find_program", lambda: None)
    with pytest.raises(SpawnNotSupportedError, match="Codex"):
        await provider_with_fn.spawn_subagent(name="cx-missing", prompt="test")
    assert claude_calls == []

    monkeypatch.setattr(cx, "find_program", lambda: "/usr/local/bin/codex")
    monkeypatch.setattr(
        chatgpt_sign_in,
        "access_token",
        AsyncMock(side_effect=chatgpt_sign_in.SignInNeeded("Connect ChatGPT in Settings.")),
    )
    with pytest.raises(SpawnNotSupportedError, match="Connect ChatGPT"):
        await provider_with_fn.spawn_subagent(name="cx-signed-out", prompt="test")
    assert claude_calls == []


@pytest.mark.asyncio
async def test_codex_runtime_provider_invoke_skill_uses_agentfile_and_spawn_subagent(tmp_path, monkeypatch):
    from services import runtime_provider as rp

    provider = cx.CodexRuntimeProvider()
    with pytest.raises(ValueError, match="bogus-codex-skill"):
        await provider.invoke_skill("bogus-codex-skill")

    recipe = tmp_path / "demo.agent"
    recipe.write_text("NAME demo\nPROMPT Check project status\n", encoding="utf-8")
    spawn_mock = AsyncMock()
    monkeypatch.setattr(rp, "resolve_skill_agentfile", lambda sid: recipe if sid == "demo" else None)
    monkeypatch.setattr(provider, "spawn_subagent", spawn_mock)

    await provider.invoke_skill("/demo", repo_path=str(tmp_path))
    spawn_mock.assert_awaited_once()
    call_kwargs = spawn_mock.call_args.kwargs
    assert "Check project status" in call_kwargs["prompt"]
    assert call_kwargs["repo_path"] == str(tmp_path)
    assert call_kwargs["extra"]["skill_id"] == "demo"


@pytest.mark.asyncio
async def test_codex_rate_limits_updated_persists_quota_snapshots(codex, monkeypatch):
    from services.usage_ledger import get_usage_ledger

    monkeypatch.setattr(
        chatgpt_sign_in,
        "status",
        lambda: {"state": "ready", "email": "Tori@Example.COM", "waiting": False, "problem": ""},
    )
    codex.mode("rate_limits")
    out, _ws = await say([user("check limits")], tab="t-limits")
    assert out == "Hello"

    ledger = get_usage_ledger()
    snapshots = ledger.get_quota_snapshots("codex", account_key="tori@example.com")
    assert set(snapshots.keys()) == {"five_hour", "seven_day"}
    assert snapshots["five_hour"]["used_percent"] == pytest.approx(38.5)
    assert snapshots["five_hour"]["resets_at_epoch"] == 1798495800
    assert snapshots["five_hour"]["plan_tier"] == "plus"
    assert snapshots["five_hour"]["source_path"] == "live:codex_app_server"
    assert snapshots["seven_day"]["used_percent"] == pytest.approx(62.0)
    assert snapshots["seven_day"]["resets_at_epoch"] == 1799042400


@pytest.mark.asyncio
async def test_codex_multi_step_tool_turn_sums_tokens_and_logs_unique_event(codex, monkeypatch):
    from services.usage_ledger import get_usage_ledger

    monkeypatch.setenv("FAKE_CODEX_MODEL", "gpt-5.4-codex")
    codex.mode("multi_step_tool")

    async def runner(name: str, args: dict) -> tuple[str, bool]:
        return ("file contents", False)

    out, ws = await say(
        [user("read readme and summarize")],
        tab="t-multi-step",
        dynamic_tools=_SAMPLE_DYNAMIC_TOOLS,
        tool_runner=runner,
    )
    assert out == "Done"
    assert ws.sent[-1] == {"type": "done", "usage": {"input_tokens": 320, "output_tokens": 75}}

    ledger = get_usage_ledger()
    rows = ledger.query_events(provider="codex")
    live_rows = [r for r in rows if r["event_id"] == "codex_live:thr1:t1"]
    assert len(live_rows) == 1
    ev = live_rows[0]
    assert ev["origin"] == "youros"
    assert ev["runtime"] == "codex_cli"
    assert ev["event_kind"] == "model_request"
    assert ev["model"] == "gpt-5.4-codex"
    assert ev["billing_method"] == "subscription"
    assert ev["auth_evidence"] == "codex_app_server"
    assert ev["source_path"] == "live:codex_app_server"
    assert ev["total_input_tokens"] == 320
    assert ev["output_tokens"] == 75
    assert ev["total_tokens"] == 395


@pytest.mark.asyncio
async def test_codex_live_turn_splits_cached_input_and_reasoning_tokens(codex, monkeypatch):
    from services.usage_ledger import get_usage_ledger

    monkeypatch.setenv("FAKE_CODEX_MODEL", "gpt-5.4-codex")
    codex.mode("cached_tokens")

    out, ws = await say([user("summarize")], tab="t-cached")
    assert out == "Cached reply"
    assert ws.sent[-1] == {"type": "done", "usage": {"input_tokens": 16460, "output_tokens": 115}}

    ledger = get_usage_ledger()
    rows = ledger.query_events(provider="codex")
    live_rows = [r for r in rows if r["event_id"] == "codex_live:thr1:t1"]
    assert len(live_rows) == 1
    ev = live_rows[0]
    assert ev["breakdown_available"] == 1
    assert ev["cache_read_tokens"] == 11136
    assert ev["new_input_tokens"] == 5324
    assert ev["total_input_tokens"] == 16460
    assert ev["output_tokens"] == 115
    assert ev["reasoning_tokens"] == 40
    assert ev["total_tokens"] == 16575


@pytest.mark.asyncio
async def test_codex_rate_limits_classifies_window_by_actual_duration(codex, monkeypatch):
    from services.usage_ledger import get_usage_ledger

    monkeypatch.setattr(
        chatgpt_sign_in,
        "status",
        lambda: {"state": "ready", "email": "weekly@example.com", "waiting": False, "problem": ""},
    )
    codex.mode("rate_limits_weekly_only")
    out, _ws = await say([user("check weekly limit")], tab="t-weekly-only")
    assert out == "Hello"

    ledger = get_usage_ledger()
    snapshots = ledger.get_quota_snapshots("codex", account_key="weekly@example.com")
    assert set(snapshots.keys()) == {"seven_day"}
    assert snapshots["seven_day"]["used_percent"] == pytest.approx(44.0)
    assert snapshots["seven_day"]["resets_at_epoch"] == 1799042400
    assert snapshots["seven_day"]["plan_tier"] == "pro"
