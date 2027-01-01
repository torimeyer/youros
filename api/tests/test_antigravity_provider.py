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


async def say(chat, tab="t1", context=(), system=None, **kwargs):
    chat_revision.current_chat.set(chat)
    ws = Socket()
    out = await ag.stream_chat([*context, *chat], ws, system_prompt=system, tab_id=tab, **kwargs)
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
async def test_chat_is_locked_down_when_tools_disabled(agy, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "x")
    monkeypatch.setenv("SOME_SERVICE_TOKEN", "x")
    await say([user("hi")], use_tools=False)
    start = agy.starts()[0]
    args = start["start"]
    denied = json.loads(args[args.index("--settings") + 1])["permissions"]["deny"]
    assert {"read_file(*)", "write_file(*)", "command(*)", "mcp(*)"} <= set(denied)
    assert "--sandbox" in args
    assert not any("dangerously" in a for a in args)
    assert not {"GEMINI_API_KEY", "SOME_SERVICE_TOKEN"} & set(start["env"])
    assert os.listdir(start["cwd"]) == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "model_id",
    ["gemini-4-neon-high", "claude-opus-5-5-high", "claude-sonnet-5-5-high"],
    ids=["gemini-neon", "claude-opus-5-5", "claude-sonnet-5-5"],
)
async def test_interactive_chat_runs_in_active_workspace_with_full_tool_permissions(
    agy, tmp_path, monkeypatch, model_id
):
    workspace = tmp_path / "active-workspace"
    workspace.mkdir()
    (workspace / "README.md").write_text("# Workspace\n", encoding="utf-8")
    monkeypatch.setenv("OSTK_PROJECT_ROOT", str(workspace))
    monkeypatch.setenv("GEMINI_API_KEY", "x")
    monkeypatch.setenv("SOME_SERVICE_TOKEN", "x")
    monkeypatch.setattr("services.policy_enforcement.get_isolation_level", lambda: "open")

    out, _ws = await say([user("inspect the repo and run tests")], model=model_id)
    assert out == "Hello"
    start = agy.starts()[0]
    args = start["start"]
    assert Path(start["cwd"]).resolve() == workspace.resolve()
    assert "--mode" in args
    assert args[args.index("--mode") + 1] == "auto"
    assert "--dangerously-skip-permissions" in args
    assert "--sandbox" not in args
    assert "--settings" not in args
    assert args[args.index("--model") + 1] == model_id
    assert not {"GEMINI_API_KEY", "SOME_SERVICE_TOKEN"} & set(start["env"])
    assert not (workspace / ".agents" / "hooks.json").exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("isolation", ["supervised", "governed"])
async def test_interactive_chat_asks_before_edits_and_commands_for_supervised_or_governed(
    agy, tmp_path, monkeypatch, isolation
):
    workspace = tmp_path / "active-workspace"
    workspace.mkdir()
    monkeypatch.setenv("OSTK_PROJECT_ROOT", str(workspace))
    monkeypatch.setattr("services.policy_enforcement.get_isolation_level", lambda: isolation)

    await say([user("edit a file")])
    start = agy.starts()[0]
    args = start["start"]
    assert Path(start["cwd"]).resolve() == workspace.resolve()
    assert "--mode" not in args
    assert "accept-edits" not in args
    assert "--dangerously-skip-permissions" not in args
    assert "--sandbox" not in args
    assert "--settings" in args
    settings = json.loads(args[args.index("--settings") + 1])
    assert settings == {"agentMode": "", "toolPermission": "strict"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "kwargs,isolation",
    [
        ({"plan_mode": True}, "open"),
        ({"read_only": True}, "open"),
        ({}, "sealed"),
        ({}, "locked"),
    ],
)
async def test_explicit_readonly_or_plan_mode_stays_sandboxed_readonly(
    agy, tmp_path, monkeypatch, kwargs, isolation
):
    workspace = tmp_path / "active-workspace"
    workspace.mkdir()
    monkeypatch.setenv("OSTK_PROJECT_ROOT", str(workspace))
    monkeypatch.setattr("services.policy_enforcement.get_isolation_level", lambda: isolation)

    await say([user("write a plan")], **kwargs)
    start = agy.starts()[0]
    args = start["start"]
    assert Path(start["cwd"]).resolve() == workspace.resolve()
    assert "--mode" in args
    assert args[args.index("--mode") + 1] == "plan"
    assert "--sandbox" in args
    assert "--dangerously-skip-permissions" not in args
    denied = set(json.loads(args[args.index("--settings") + 1])["permissions"]["deny"])
    assert {"write_file(*)", "command(*)", "mcp(*)"} <= denied
    assert "read_file(*)" not in denied


@pytest.mark.asyncio
async def test_switching_between_locked_down_and_workspace_restarts_worker(
    agy, tmp_path, monkeypatch
):
    workspace = tmp_path / "active-workspace"
    workspace.mkdir()
    monkeypatch.setenv("OSTK_PROJECT_ROOT", str(workspace))
    monkeypatch.setattr("services.policy_enforcement.get_isolation_level", lambda: "open")

    await say([user("broadcast question")], tab="t-switch", use_tools=False)
    first = agy.starts()[0]
    assert "--sandbox" in first["start"]

    await say(
        [user("broadcast question"), reply("Hello"), user("now edit the file")],
        tab="t-switch",
        use_tools=True,
    )
    assert len(agy.starts()) == 2
    assert gone(first["pid"])
    second = agy.starts()[1]
    assert Path(second["cwd"]).resolve() == workspace.resolve()
    assert "--dangerously-skip-permissions" in second["start"]
    assert "--sandbox" not in second["start"]


@pytest.mark.asyncio
async def test_pictures_in_workspace_mode_stage_without_touching_workspace_hooks(
    agy, tmp_path, monkeypatch
):
    import base64

    workspace = tmp_path / "active-workspace"
    workspace.mkdir()
    monkeypatch.setenv("OSTK_PROJECT_ROOT", str(workspace))
    monkeypatch.setattr("services.policy_enforcement.get_isolation_level", lambda: "open")

    png_b64 = base64.b64encode(b"\x89PNG\r\n\x1a\nfake-png-bytes").decode()
    picture = {
        "role": "user",
        "content": [
            {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": png_b64}},
            {"type": "text", "text": "Fix this UI bug in the repo"},
        ],
    }
    out, ws = await say([picture], use_tools=True)
    assert out == ws.text() == "Hello"
    start = agy.starts()[0]
    args = start["start"]
    assert Path(start["cwd"]).resolve() == workspace.resolve()
    assert "--mode" in args and args[args.index("--mode") + 1] == "auto"
    assert "--dangerously-skip-permissions" in args
    assert "--sandbox" not in args
    assert "--add-dir" in args
    assert not (workspace / ".agents" / "hooks.json").exists()
    prompt = agy.prompts()[0]
    assert ".png" in prompt
    assert "Fix this UI bug in the repo" in prompt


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
@pytest.mark.parametrize("model_id", ["claude-opus-5-5-high", "claude-sonnet-5-5-medium"])
async def test_claude_on_google_plan_errors_name_claude_not_gemini(agy, model_id):
    agy.mode("limit")
    with pytest.raises(ag.AntigravityError) as exc_info:
        await say([user("hi")], model=model_id)
    msg = str(exc_info.value)
    assert "reached its Claude usage limit" in msg
    assert "switch to your Claude plan" in msg
    assert "Gemini limit" not in msg
    assert "switch to Claude" not in msg
    assert "\u2014" not in msg

    sign_in_msg = ag._explain("please sign in first", model=model_id)
    assert "Claude" in sign_in_msg
    assert "Gemini" not in sign_in_msg

    generic_msg = ag._explain("something broke", model=model_id)
    assert "Claude could not answer through Antigravity" in generic_msg
    assert "Gemini" not in generic_msg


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
async def test_default_model_is_gemini_neon(agy):
    assert ag.DEFAULT_MODEL == "gemini-4-neon-high"
    await say([user("hi")])
    args = agy.starts()[0]["start"]
    assert args[args.index("--model") + 1] == "gemini-4-neon-high"


@pytest.mark.asyncio
async def test_pictures_are_staged_with_guarded_read_file_and_cleaned_up(agy):
    import base64

    png_b64 = base64.b64encode(b"\x89PNG\r\n\x1a\nfake-png-bytes").decode()
    picture = {
        "role": "user",
        "content": [
            {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": png_b64}},
            {"type": "text", "text": "What color is this?"},
        ],
    }
    out, ws = await say([picture], use_tools=False)
    assert out == ws.text() == "Hello"
    assert len(agy.starts()) == 1

    start = agy.starts()[0]
    args = start["start"]
    denied = set(json.loads(args[args.index("--settings") + 1])["permissions"]["deny"])
    assert {"write_file(*)", "command(*)", "read_url(*)", "execute_url(*)", "download_url(*)", "mcp(*)"} <= denied
    assert "read_file(*)" not in denied

    cwd = Path(start["cwd"])
    hooks = json.loads((cwd / ".agents" / "hooks.json").read_text(encoding="utf-8"))
    pre_tool = hooks["youros-image-guard"]["PreToolUse"]
    assert pre_tool[0]["matcher"] == ".*"
    assert pre_tool[0]["hooks"][0]["timeout"] == 30

    prompt = agy.prompts()[0]
    assert "read_file" in prompt
    assert ".png" in prompt
    assert "What color is this?" in prompt

    # Staged turn directory must be cleaned up once the turn completes.
    staged = cwd / "staged"
    assert staged.is_dir()
    assert list(staged.iterdir()) == []

    # A text follow-up in the same tab reuses the vision worker without restarting.
    await say([picture, reply("Hello"), user("Tell me more")], use_tools=False)
    assert len(agy.starts()) == 1
    assert agy.prompts()[1] == "Tell me more"


@pytest.mark.asyncio
async def test_image_guard_hook_allows_staged_file_and_denies_everything_else(tmp_path, monkeypatch):
    import subprocess
    import sys

    monkeypatch.setenv("YOUROS_HOME", str(tmp_path / "home"))
    workspace = ag.vision_chat_folder()
    guard = workspace / "image_guard.py"
    staged_file = workspace / "staged" / "turn1" / "image_1.png"
    staged_file.parent.mkdir(parents=True, exist_ok=True)
    staged_file.write_bytes(b"png")

    def run_hook(tool_name: str, path: str):
        payload = json.dumps({"hookEventName": "PreToolUse", "toolCall": {"name": tool_name, "args": {"Path": path}}})
        return subprocess.run(
            [sys.executable, str(guard)],
            input=payload,
            text=True,
            capture_output=True,
            check=False,
        )

    allowed = run_hook("read_file", str(staged_file))
    assert allowed.returncode == 0
    assert allowed.stdout.strip() == ""

    outside = run_hook("read_file", "/etc/hosts")
    assert json.loads(outside.stdout)["decision"] == "deny"

    traversal = run_hook("read_file", str(staged_file.parent / ".." / ".." / "image_guard.py"))
    assert json.loads(traversal.stdout)["decision"] == "deny"

    other_tool = run_hook("list_dir", str(staged_file.parent))
    assert json.loads(other_tool.stdout)["decision"] == "deny"


@pytest.mark.parametrize(
    "raw_payload",
    [
        json.dumps("hello"),
        json.dumps({"hookEventName": "PreToolUse", "toolCall": "read_file"}),
        json.dumps({"hookEventName": "PreToolUse", "toolCall": {"name": "read_file", "args": "/etc/hosts"}}),
        json.dumps(
            {
                "hookEventName": "PreToolUse",
                "toolCall": {"name": "read_file", "args": {"Path": "/tmp/staged/image_1\x00.png"}},
            }
        ),
    ],
    ids=["non-object-json", "string-toolCall", "string-args", "null-byte-path"],
)
def test_image_guard_fails_closed_on_malformed_payloads(tmp_path, monkeypatch, raw_payload):
    import subprocess
    import sys

    monkeypatch.setenv("YOUROS_HOME", str(tmp_path / "home"))
    workspace = ag.vision_chat_folder()
    guard = workspace / "image_guard.py"
    result = subprocess.run(
        [sys.executable, str(guard)],
        input=raw_payload,
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0
    assert result.stderr == ""
    body = json.loads(result.stdout)
    assert body == {"decision": "deny", "reason": "Only attached images may be read."}


def test_vision_chat_folder_cleans_stale_staged_dirs_on_first_use_only(tmp_path, monkeypatch):
    monkeypatch.setenv("YOUROS_HOME", str(tmp_path / "home"))
    stale = tmp_path / "home" / "cache" / "antigravity-chat-vision" / "staged" / "stale-turn"
    stale.mkdir(parents=True, exist_ok=True)
    (stale / "image_1.png").write_bytes(b"old")

    workspace = ag.vision_chat_folder()
    assert not stale.exists()

    active = workspace / "staged" / "active-turn"
    active.mkdir(parents=True, exist_ok=True)
    (active / "image_1.png").write_bytes(b"live")

    ag.vision_chat_folder()
    assert (active / "image_1.png").exists()


@pytest.mark.asyncio
async def test_invalid_picture_payload_raises_clear_error_without_starting_or_killing_worker(agy):
    picture = {"role": "user", "content": [{"type": "image"}, {"type": "text", "text": "?"}]}
    with pytest.raises(ag.AntigravityError, match="could not read the attached picture"):
        await say([picture])
    assert agy.starts() == []

    # An existing running worker on the tab must stay alive when a later picture is invalid.
    await say([user("hello")])
    first_pid = agy.starts()[0]["pid"]
    with pytest.raises(ag.AntigravityError, match="could not read the attached picture"):
        await say([user("hello"), reply("Hello"), picture])
    assert len(agy.starts()) == 1
    assert is_pid_alive(first_pid)


@pytest.mark.asyncio
async def test_multi_picture_message_fails_if_any_picture_is_invalid(agy):
    import base64

    png_b64 = base64.b64encode(b"\x89PNG\r\n\x1a\nfake-png-bytes").decode()
    picture = {
        "role": "user",
        "content": [
            {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": png_b64}},
            {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "not-valid-base64!!!"}},
            {"type": "text", "text": "Compare these"},
        ],
    }
    with pytest.raises(ag.AntigravityError, match="could not read the attached picture"):
        await say([picture])
    assert agy.starts() == []


@pytest.mark.asyncio
async def test_remote_image_url_raises_honest_error_without_starting_program(agy):
    picture = {
        "role": "user",
        "content": [
            {"type": "image", "source": {"type": "url", "url": "https://example.com/cat.gif"}},
            {"type": "text", "text": "What is this?"},
        ],
    }
    with pytest.raises(ag.AntigravityError, match="uploaded or pasted images") as exc_info:
        await say([picture])
    assert "PNG, JPEG, GIF" not in str(exc_info.value)
    assert agy.starts() == []


@pytest.mark.asyncio
async def test_sign_in_status(agy, monkeypatch):
    assert await ag.status() == "ready"
    agy.mode("signed_out")
    assert await ag.status() == "ready", "a good answer is remembered"
    assert await ag.status(force=True) == "needs_sign_in"
    assert not agy.prompts(), "checking must never send a message"
    monkeypatch.setattr(ag, "find_program", lambda: None)
    assert await ag.status() == "not_installed"
