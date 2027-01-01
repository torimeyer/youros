"""Unified regression suite for workspace tool permissions across ALL interactive chat providers.

Verifies that every interactive local/control chat provider:
  - Claude CLI (claude_code_provider)
  - Codex (codex_provider with yourOS dynamicTools)
  - Antigravity Gemini (antigravity_provider with gemini-4-neon-high)
  - Antigravity Claude/Opus (antigravity_provider with claude-opus-5-5-high / claude-sonnet-5-5-high)
  - Gemini CLI (gemini_cli_provider)

runs with active workspace tool access (never trapped behind read-only / sandbox-blocked /
plan-mode walls) during normal interactive chat and mid-chat model switching, while:
  - Explicit read-only / plan / tools-disabled calls remain strictly restricted
  - Independent code review (review_runner.build_reviewer_command) stays strictly read-only sandboxed
"""
from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

from services import (
    antigravity_provider as ag,
    chat_programs,
    chat_revision,
    chatgpt_sign_in,
    claude_code_provider as cc,
    codex_provider as cx,
    gemini_cli_provider as gc,
    review_runner,
)
from tests.fake_cli import write_fake_cli


class _Socket:
    def __init__(self) -> None:
        self.sent: list[dict] = []

    async def send_json(self, data: dict) -> None:
        self.sent.append(data)


class _FakeStdout:
    def __init__(self, lines: list[bytes]) -> None:
        self._lines = list(lines)

    async def readline(self) -> bytes:
        if not self._lines:
            return b""
        return self._lines.pop(0)


class _FakeStderr:
    async def read(self) -> bytes:
        return b""


class _FakeProc:
    def __init__(self, stdout_lines: list[bytes], return_code: int = 0) -> None:
        self.stdout = _FakeStdout(stdout_lines)
        self.stderr = _FakeStderr()
        self.stdin = None
        self._rc = return_code

    @property
    def returncode(self) -> int:
        return self._rc

    async def wait(self) -> int:
        return self._rc

    def kill(self) -> None:
        pass


_WORKSPACE_DYNAMIC_TOOLS = [
    {"name": "read_file", "description": "Read a file.", "input_schema": {"type": "object", "properties": {}}},
    {"name": "write_file", "description": "Write a file.", "input_schema": {"type": "object", "properties": {}}},
    {"name": "edit_file", "description": "Edit a file.", "input_schema": {"type": "object", "properties": {}}},
    {"name": "run_command", "description": "Run a shell command.", "input_schema": {"type": "object", "properties": {}}},
]


@pytest.mark.asyncio
async def test_all_interactive_chat_providers_grant_workspace_tool_access_and_mid_chat_switch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = tmp_path / "active-repo"
    workspace.mkdir()
    (workspace / "app.py").write_text("print('ok')\n", encoding="utf-8")

    monkeypatch.setenv("OSTK_PROJECT_ROOT", str(workspace))
    monkeypatch.setenv("YOUROS_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(chat_programs, "STOP_TIMEOUT_S", 2.0)
    monkeypatch.setattr("services.policy_enforcement.get_isolation_level", lambda: "open")
    monkeypatch.setattr("services.remote_access.remote_tools_allowed", lambda: True)

    tab_id = "tab-midchat-switch"
    chat_history: list[dict] = [{"role": "user", "content": "Inspect app.py and run tests"}]

    # 1. Claude CLI interactive chat turn
    claude_lines = [
        (json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": "Claude ok"}]}}) + "\n").encode(),
        (json.dumps({"type": "result", "usage": {"input_tokens": 5, "output_tokens": 2}}) + "\n").encode(),
    ]
    claude_proc = _FakeProc(claude_lines)
    claude_ws = _Socket()
    with (
        patch.object(cc, "_find_claude_binary", return_value="/usr/local/bin/claude"),
        patch.object(cc, "_get_or_start_warm_proc", new=AsyncMock(side_effect=RuntimeError("use cold"))),
        patch("asyncio.create_subprocess_exec", new=AsyncMock(return_value=claude_proc)) as mock_claude_exec,
    ):
        reply = await cc.stream_chat(chat_history, claude_ws, tab_id=tab_id)
    assert reply == "Claude ok"
    claude_args, _claude_kw = mock_claude_exec.call_args
    assert "--dangerously-skip-permissions" in claude_args
    assert "--tools=" not in claude_args
    assert "--permission-mode" not in claude_args

    # 2. Mid-chat switch to Antigravity Gemini Neon AND Antigravity Claude Opus 5.5
    fake_agy = write_fake_cli(tmp_path, "agy", Path(__file__).with_name("fake_agy.py"))
    agy_log = tmp_path / "agy.jsonl"
    agy_log.touch()
    monkeypatch.setenv("ANTIGRAVITY_CLI_PATH", str(fake_agy))
    monkeypatch.setenv("FAKE_AGY_LOG", str(agy_log))
    ag.forget_status()

    try:
        chat_history = [
            *chat_history,
            {"role": "assistant", "content": "Claude ok", "model": "claude"},
            {"role": "user", "content": "keep going claude hit its limit"},
        ]
        chat_revision.current_chat.set(chat_history)
        gem_out = await ag.stream_chat(chat_history, _Socket(), tab_id=tab_id, model="gemini-4-neon-high")
        assert gem_out == "Hello"

        chat_history = [
            *chat_history,
            {"role": "assistant", "content": gem_out, "model": "gemini"},
            {"role": "user", "content": "now try opus on google plan"},
        ]
        chat_revision.current_chat.set(chat_history)
        opus_out = await ag.stream_chat(chat_history, _Socket(), tab_id=f"{tab_id}:claude", model="claude-opus-5-5-high")
        assert opus_out == "Hello"

        agy_starts = [json.loads(line) for line in agy_log.read_text().splitlines() if '"start"' in line]
        assert len(agy_starts) == 2
        for start_row, expected_model in zip(agy_starts, ("gemini-4-neon-high", "claude-opus-5-5-high")):
            args = start_row["start"]
            assert Path(start_row["cwd"]).resolve() == workspace.resolve()
            assert args[args.index("--model") + 1] == expected_model
            assert args[args.index("--mode") + 1] == "auto"
            assert "--dangerously-skip-permissions" in args
            assert "--sandbox" not in args
            assert "--settings" not in args
    finally:
        await ag.close_all()
        ag.programs.locks.clear()
        ag.forget_status()

    # 3. Mid-chat switch to Codex with yourOS dynamicTools
    fake_codex = write_fake_cli(tmp_path, "codex", Path(__file__).with_name("fake_codex.py"))
    codex_log = tmp_path / "codex.jsonl"
    codex_log.touch()
    monkeypatch.setenv("CODEX_CLI_PATH", str(fake_codex))
    monkeypatch.setenv("FAKE_CODEX_LOG", str(codex_log))
    monkeypatch.setattr(chatgpt_sign_in, "access_token", AsyncMock(return_value="token-one"))
    monkeypatch.setattr(
        chatgpt_sign_in,
        "status",
        lambda: {"state": "ready", "email": "dev@example.com", "waiting": False, "problem": ""},
    )

    async def _noop_runner(name: str, args: dict) -> tuple[str, bool]:
        return ("ok", False)

    try:
        chat_history = [
            *chat_history,
            {"role": "assistant", "content": opus_out, "model": "claude"},
            {"role": "user", "content": "codex keep going"},
        ]
        chat_revision.current_chat.set(chat_history)
        cx_out = await cx.stream_chat(
            chat_history,
            _Socket(),
            tab_id=tab_id,
            dynamic_tools=_WORKSPACE_DYNAMIC_TOOLS,
            tool_runner=_noop_runner,
        )
        assert cx_out == "Hello"
        codex_rows = [json.loads(line) for line in codex_log.read_text().splitlines()]
        cx_start = next(r for r in codex_rows if "start" in r)["start"]
        cx_thread = next(r for r in codex_rows if "thread" in r)["thread"]
        assert "features.code_mode_host=true" in cx_start
        tool_names = {t["name"] for t in cx_thread["dynamicTools"]}
        assert {"read_file", "write_file", "edit_file", "run_command"} <= tool_names
        assert "cannot open files" not in cx_thread["baseInstructions"].lower()
        assert "active workspace" in cx_thread["baseInstructions"].lower()
    finally:
        await cx.close_all()
        cx.programs.locks.clear()

    # 4. Mid-chat switch to Gemini CLI
    gemini_proc = _FakeProc([(json.dumps({"type": "token", "data": "Gemini CLI ok"}) + "\n").encode()])
    with (
        patch.object(gc, "_find_gemini_binary", return_value="/usr/local/bin/gemini"),
        patch("asyncio.create_subprocess_exec", new=AsyncMock(return_value=gemini_proc)) as mock_gc_exec,
    ):
        gc_out = await gc.stream_chat(chat_history, _Socket(), tab_id=tab_id)
    assert gc_out == "Gemini CLI ok"
    gc_args, gc_kw = mock_gc_exec.call_args
    assert "--skip-trust" in gc_args
    assert gc_args[gc_args.index("--approval-mode") + 1] == "yolo"
    assert "--admin-policy" not in gc_args
    assert Path(gc_kw["cwd"]).resolve() == workspace.resolve()


def test_review_runner_stays_strictly_readonly_sandboxed_for_all_providers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    review_dir = tmp_path / "review-snap"
    review_dir.mkdir()
    isolated_home = tmp_path / "iso-home"
    isolated_home.mkdir()
    schema_path = isolated_home / "schema.json"
    output_path = isolated_home / "out.json"

    monkeypatch.setattr(review_runner, "_find_cli_binary", lambda rt: f"/usr/local/bin/{rt}")
    monkeypatch.setattr(
        review_runner,
        "_resolve_codex_review_auth",
        lambda **_kw: ("tok-review", "dev@example.com", None),
    )

    # Gemini reviewer (Antigravity) must stay strictly plan + sandbox + deny-write + PreToolUse hook
    gem_args, _ = review_runner.build_reviewer_command(
        "gemini", review_dir, "review this", schema_path, output_path, isolated_home
    )
    assert gem_args[gem_args.index("--mode") + 1] == "plan"
    assert "--sandbox" in gem_args
    assert "--dangerously-skip-permissions" not in gem_args
    gem_denied = set(json.loads(gem_args[gem_args.index("--settings") + 1])["permissions"]["deny"])
    assert {"write_file(*)", "command(*)", "mcp(*)"} <= gem_denied
    assert (review_dir / ".agents" / "hooks.json").is_file()

    # Codex reviewer must stay strictly read-only with shell_tool disabled
    cx_args, _ = review_runner.build_reviewer_command(
        "codex", review_dir, "review this", schema_path, output_path, isolated_home
    )
    assert cx_args[cx_args.index("-s") + 1] == "read-only"
    assert "features.shell_tool=false" in cx_args
    assert "--dangerously-bypass-approvals-and-sandbox" not in cx_args

    # Claude reviewer must stay strictly Read,Grep,Glob with no session persistence
    cl_args, _ = review_runner.build_reviewer_command(
        "claude", review_dir, "review this", schema_path, output_path, isolated_home
    )
    assert cl_args[cl_args.index("--tools") + 1] == "Read,Grep,Glob"
    assert "--dangerously-skip-permissions" not in cl_args


@pytest.mark.asyncio
@pytest.mark.parametrize("isolation", ["supervised", "governed"])
async def test_supervised_and_governed_isolation_uses_asking_mode_on_claude_and_antigravity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, isolation: str
) -> None:
    workspace = tmp_path / "active-repo"
    workspace.mkdir()
    monkeypatch.setenv("OSTK_PROJECT_ROOT", str(workspace))
    monkeypatch.setenv("YOUROS_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(chat_programs, "STOP_TIMEOUT_S", 2.0)
    monkeypatch.setattr("services.policy_enforcement.get_isolation_level", lambda: isolation)
    monkeypatch.setattr("services.remote_access.remote_tools_allowed", lambda: True)

    chat_history: list[dict] = [{"role": "user", "content": "Edit app.py"}]

    # Claude CLI asks before edits and commands via --permission-mode default.
    claude_lines = [
        (json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": "Asking"}]}}) + "\n").encode(),
        (json.dumps({"type": "result", "usage": {"input_tokens": 5, "output_tokens": 2}}) + "\n").encode(),
    ]
    claude_proc = _FakeProc(claude_lines)
    with (
        patch.object(cc, "_find_claude_binary", return_value="/usr/local/bin/claude"),
        patch.object(cc, "_get_or_start_warm_proc", new=AsyncMock(side_effect=RuntimeError("use cold"))),
        patch("asyncio.create_subprocess_exec", new=AsyncMock(return_value=claude_proc)) as mock_claude_exec,
    ):
        await cc.stream_chat(chat_history, _Socket(), tab_id=f"tab-ask-{isolation}")
    claude_args, _ = mock_claude_exec.call_args
    assert "--dangerously-skip-permissions" not in claude_args
    assert claude_args[claude_args.index("--permission-mode") + 1] == "default"

    # Antigravity (both Gemini and Opus on Google plan) must use strict asking settings, never accept-edits.
    fake_agy = write_fake_cli(tmp_path, "agy", Path(__file__).with_name("fake_agy.py"))
    agy_log = tmp_path / f"agy-{isolation}.jsonl"
    agy_log.touch()
    monkeypatch.setenv("ANTIGRAVITY_CLI_PATH", str(fake_agy))
    monkeypatch.setenv("FAKE_AGY_LOG", str(agy_log))
    ag.forget_status()
    try:
        chat_revision.current_chat.set(chat_history)
        await ag.stream_chat(chat_history, _Socket(), tab_id=f"tab-ag-gem-{isolation}", model="gemini-4-neon-high")
        await ag.stream_chat(chat_history, _Socket(), tab_id=f"tab-ag-opus-{isolation}", model="claude-opus-5-5-high")
        starts = [json.loads(line) for line in agy_log.read_text().splitlines() if '"start"' in line]
        assert len(starts) == 2
        for row in starts:
            args = row["start"]
            assert "--mode" not in args
            assert "accept-edits" not in args
            assert "--dangerously-skip-permissions" not in args
            assert json.loads(args[args.index("--settings") + 1]) == {
                "agentMode": "",
                "toolPermission": "strict",
            }
    finally:
        await ag.close_all()
        ag.programs.locks.clear()
        ag.forget_status()
