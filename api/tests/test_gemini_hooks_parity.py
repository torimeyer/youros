"""Parity tests for Gemini CLI 0.57.0 lifecycle hooks (needle ->3117).

Verifies:
1. .gitignore unignores .gemini/settings.json and .gemini/policies/** while
   ignoring transient .gemini/* files.
2. .gemini/settings.json is valid JSON and wires SessionStart, SessionEnd,
   BeforeAgent, BeforeTool, and AfterTool using $GEMINI_PROJECT_DIR.
3. Runtime-aware .claude/hooks/*.sh scripts produce gemini-cli-* agent rows
   with source="gemini-cli", default model="gemini-3.1-pro-preview", and clean
   JSON stdout under Gemini CLI, while preserving 100% backward compatibility
   (claude-code-*, source="claude-code") under Claude Code.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from httpx import ASGITransport, AsyncClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from main import app  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[2]
HOOKS_DIR = REPO_ROOT / ".claude" / "hooks"
GEMINI_SETTINGS_PATH = REPO_ROOT / ".gemini" / "settings.json"
GITIGNORE_PATH = REPO_ROOT / ".gitignore"


class _RecordedServer:
    """Thread-safe local HTTP server recording all hook requests."""

    def __init__(self) -> None:
        self.requests: list[dict] = []
        self._lock = threading.Lock()
        parent = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                with parent._lock:
                    parent.requests.append(
                        {
                            "method": "GET",
                            "path": self.path,
                            "body": None,
                        }
                    )
                payload = json.dumps({"agents": [], "tasks": []}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length", "0") or "0")
                raw = self.rfile.read(length).decode("utf-8", errors="replace") if length else ""
                parsed = None
                if raw.strip():
                    try:
                        parsed = json.loads(raw)
                    except Exception:
                        parsed = raw
                with parent._lock:
                    parent.requests.append(
                        {
                            "method": "POST",
                            "path": self.path,
                            "body": parsed,
                            "raw": raw,
                        }
                    )
                payload = json.dumps({"ok": True}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, fmt: str, *args: object) -> None:
                return

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.base_url = f"http://127.0.0.1:{self._httpd.server_port}"
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()
        self._thread.join(timeout=2)

    def snapshot(self) -> list[dict]:
        with self._lock:
            return list(self.requests)


@pytest.fixture()
def mock_youros_server():
    srv = _RecordedServer()
    try:
        yield srv
    finally:
        srv.close()


def _build_hook_env(
    tmp_path: Path,
    runtime: str,
    base_url: str,
    also_set_claude_dir: bool = False,
) -> tuple[dict[str, str], Path]:
    """Create a sandboxed environment for invoking hook scripts."""
    home_dir = tmp_path / f"home_{runtime}"
    proj_dir = tmp_path / f"proj_{runtime}"
    (home_dir / ".youros" / "subagents").mkdir(parents=True, exist_ok=True)
    # Stamp idle sweep so heartbeat-and-drain exits without background sweeps.
    (home_dir / ".youros" / "subagents" / "last-idle-sweep.stamp").write_text(
        str(int(time.time()))
    )
    (proj_dir / ".ostk").mkdir(parents=True, exist_ok=True)

    env = os.environ.copy()
    for key in (
        "CLAUDE_PROJECT_DIR",
        "CLAUDE_SESSION_ID",
        "GEMINI_PROJECT_DIR",
        "GEMINI_SESSION_ID",
        "GEMINI_CWD",
        "YOUROS_AGENT_NAME",
        "TORIOS_API_BASE",
    ):
        env.pop(key, None)

    env["HOME"] = str(home_dir)
    env["YOUROS_BACKEND_URL"] = base_url
    env["YOUROS_AGENTS_URL"] = f"{base_url}/api/agents"
    env["YOUROS_COMPLETE_URL_BASE"] = f"{base_url}/api/agents"
    env["YOUROS_DISABLE_COMPLETION_WATCHER"] = "1"

    if runtime == "gemini":
        env["GEMINI_PROJECT_DIR"] = str(proj_dir)
        if also_set_claude_dir:
            # Gemini CLI 0.57.0 sets CLAUDE_PROJECT_DIR alongside GEMINI_PROJECT_DIR.
            env["CLAUDE_PROJECT_DIR"] = str(proj_dir)
    elif runtime == "claude":
        env["CLAUDE_PROJECT_DIR"] = str(proj_dir)
    else:
        raise ValueError(f"unknown runtime: {runtime}")

    return env, proj_dir


# ---------------------------------------------------------------------------
# 1. .gitignore allowlist for .gemini
# ---------------------------------------------------------------------------


def test_gitignore_allows_gemini_settings_and_policies():
    """Verify .gitignore unignores .gemini/settings.json and .gemini/policies/**."""
    gitignore_lines = [
        line.strip() for line in GITIGNORE_PATH.read_text(encoding="utf-8").splitlines()
    ]
    for expected in (
        ".gemini/*",
        "!.gemini/settings.json",
        "!.gemini/policies/",
        "!.gemini/policies/**",
    ):
        assert expected in gitignore_lines, f"Missing {expected!r} in .gitignore"

    for allowed_rel in (
        ".gemini/settings.json",
        ".gemini/policies/readonly-critique.toml",
    ):
        proc = subprocess.run(
            ["git", "check-ignore", "-q", allowed_rel],
            cwd=REPO_ROOT,
            capture_output=True,
        )
        assert proc.returncode == 1, (
            f"{allowed_rel} must NOT be ignored by git (got rc={proc.returncode})"
        )

    for ignored_rel in (
        ".gemini/settings.local.json",
        ".gemini/tmp-session.jsonl",
    ):
        proc = subprocess.run(
            ["git", "check-ignore", "-q", ignored_rel],
            cwd=REPO_ROOT,
            capture_output=True,
        )
        assert proc.returncode == 0, (
            f"{ignored_rel} MUST be ignored by git (got rc={proc.returncode})"
        )


# ---------------------------------------------------------------------------
# 2. .gemini/settings.json schema and hook wiring
# ---------------------------------------------------------------------------


def test_gemini_settings_json_exists_and_wires_lifecycle_hooks():
    """Verify .gemini/settings.json wires all 5 Gemini CLI 0.57.0 hook events."""
    assert GEMINI_SETTINGS_PATH.is_file(), f"Missing {GEMINI_SETTINGS_PATH}"
    cfg = json.loads(GEMINI_SETTINGS_PATH.read_text(encoding="utf-8"))
    assert isinstance(cfg, dict)
    hooks = cfg.get("hooks")
    assert isinstance(hooks, dict), "Expected top-level 'hooks' object"

    for event_key in (
        "SessionStart",
        "SessionEnd",
        "BeforeAgent",
        "BeforeTool",
        "AfterTool",
    ):
        assert event_key in hooks, f"Missing hook event {event_key!r}"
        assert isinstance(hooks[event_key], list) and hooks[event_key]

    def _commands_for(event_key: str) -> list[tuple[str | None, list[str]]]:
        groups: list[tuple[str | None, list[str]]] = []
        for group in hooks[event_key]:
            matcher = group.get("matcher")
            cmds: list[str] = []
            for hk in group.get("hooks", []):
                assert hk.get("type") == "command"
                cmd = hk.get("command", "")
                assert cmd.startswith("$GEMINI_PROJECT_DIR/.claude/hooks/"), (
                    f"Hook command must use $GEMINI_PROJECT_DIR: {cmd!r}"
                )
                rel = cmd.removeprefix("$GEMINI_PROJECT_DIR/")
                script_path = REPO_ROOT / rel
                assert script_path.is_file(), f"Missing hook script: {script_path}"
                assert os.access(script_path, os.X_OK), (
                    f"Hook script not executable: {script_path}"
                )
                cmds.append(cmd)
            groups.append((matcher, cmds))
        return groups

    assert _commands_for("SessionStart") == [
        (None, ["$GEMINI_PROJECT_DIR/.claude/hooks/session-start.sh"])
    ]
    assert _commands_for("SessionEnd") == [
        (None, ["$GEMINI_PROJECT_DIR/.claude/hooks/session-end.sh"])
    ]
    assert _commands_for("BeforeAgent") == [
        (None, ["$GEMINI_PROJECT_DIR/.claude/hooks/prompt-header.sh"])
    ]

    before_tool = _commands_for("BeforeTool")
    assert len(before_tool) == 2
    bt_matcher, bt_agent_cmds = before_tool[0]
    assert bt_matcher is not None
    for subagent_tool in ("Agent", "codebase_investigator", "generalist"):
        assert re.search(bt_matcher, subagent_tool), (
            f"BeforeTool subagent matcher {bt_matcher!r} did not match {subagent_tool!r}"
        )
    assert not re.search(bt_matcher, "run_shell_command")
    assert bt_agent_cmds == ["$GEMINI_PROJECT_DIR/.claude/hooks/pre-agent-guard.sh"]
    assert before_tool[1] == (
        None,
        [
            "$GEMINI_PROJECT_DIR/.claude/hooks/heartbeat-and-drain.sh",
            "$GEMINI_PROJECT_DIR/.claude/hooks/pre-tool-guard.sh",
        ],
    )

    after_tool = _commands_for("AfterTool")
    assert len(after_tool) == 2
    at_matcher, at_agent_cmds = after_tool[0]
    assert at_matcher is not None
    for subagent_tool in ("Agent", "codebase_investigator", "generalist"):
        assert re.search(at_matcher, subagent_tool)
    assert not re.search(at_matcher, "run_shell_command")
    assert at_agent_cmds == [
        "$GEMINI_PROJECT_DIR/.claude/hooks/complete-agent.sh",
        "$GEMINI_PROJECT_DIR/.claude/hooks/post-agent-watch.sh",
    ]
    assert after_tool[1] == (
        None,
        ["$GEMINI_PROJECT_DIR/.claude/hooks/post-tool-watch.sh"],
    )


# ---------------------------------------------------------------------------
# 3. session-start.sh runtime parity (Gemini CLI vs Claude Code)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_session_start_gemini_registers_agent_and_passes_endpoint_contract(
    tmp_path: Path, mock_youros_server: _RecordedServer
):
    """Gemini SessionStart without model records 'unknown' and preserves .ostk/current_model."""
    # Also set CLAUDE_PROJECT_DIR=True here to prove compatibility with Gemini CLI 0.57.0
    # HookRunner, which exports both GEMINI_PROJECT_DIR and CLAUDE_PROJECT_DIR.
    env, proj_dir = _build_hook_env(
        tmp_path, "gemini", mock_youros_server.base_url, also_set_claude_dir=True
    )
    # Pre-seed Claude's real current_model to verify Gemini never overwrites it with "unknown".
    current_model_file = proj_dir / ".ostk" / "current_model"
    current_model_file.write_text("claude-opus-4-6\n", encoding="utf-8")

    payload = {
        "session_id": "gem9876543210abcdef",
        "cwd": str(proj_dir),
        "hook_event_name": "SessionStart",
        "source": "startup",
    }
    res = subprocess.run(
        ["bash", str(HOOKS_DIR / "session-start.sh")],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        env=env,
        timeout=10,
    )
    assert res.returncode == 0, res.stderr
    assert isinstance(json.loads(res.stdout), dict), (
        f"Gemini SessionStart stdout must be valid JSON, got {res.stdout!r}"
    )

    reg_reqs = [
        r for r in mock_youros_server.snapshot() if r["path"] == "/api/agents/register"
    ]
    assert len(reg_reqs) == 1, mock_youros_server.snapshot()
    body = reg_reqs[0]["body"]
    assert isinstance(body, dict)
    assert body["name"] == "gemini-cli-gem9876543"
    assert body["source"] == "gemini-cli"
    assert body["model"] == "unknown"
    assert body["status"] == "running"
    assert body["description"] == f"Gemini CLI session (cwd: {proj_dir})"
    assert current_model_file.read_text(encoding="utf-8").strip() == "claude-opus-4-6", (
        "Gemini SessionStart with no model must not overwrite .ostk/current_model"
    )

    # Verify the exact body is accepted with HTTP 200 by POST /api/agents/register.
    from routers.agents import agent_metadata

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        with patch("routers.agents.ostk") as mock_ostk, patch(
            "routers.agents._save_agent_state_async", AsyncMock()
        ), patch("routers.agents.chat_ack_bot", MagicMock()):
            mock_ostk._run = AsyncMock(return_value="")
            api_resp = await client.post("/api/agents/register", json=body)
    assert api_resp.status_code == 200, api_resp.text
    assert agent_metadata[body["name"]]["source"] == "gemini-cli"
    assert agent_metadata[body["name"]]["model"] == "unknown"

    agent_metadata.pop(body["name"], None)


@pytest.mark.asyncio
async def test_session_start_claude_backward_compatible_and_includes_source(
    tmp_path: Path, mock_youros_server: _RecordedServer
):
    """Claude SessionStart still registers claude-code-<sid> with source='claude-code'."""
    env, proj_dir = _build_hook_env(tmp_path, "claude", mock_youros_server.base_url)
    payload = {
        "session_id": "cld1234567890abcdef",
        "cwd": str(proj_dir),
        "hook_event_name": "SessionStart",
    }
    res = subprocess.run(
        ["bash", str(HOOKS_DIR / "session-start.sh")],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        env=env,
        timeout=10,
    )
    assert res.returncode == 0, res.stderr

    reg_reqs = [
        r for r in mock_youros_server.snapshot() if r["path"] == "/api/agents/register"
    ]
    assert len(reg_reqs) == 1, mock_youros_server.snapshot()
    body = reg_reqs[0]["body"]
    assert isinstance(body, dict)
    assert body["name"] == "claude-code-cld1234567"
    assert body["source"] == "claude-code"
    assert body["model"] == "claude-sonnet-4-6"
    assert body["status"] == "running"
    assert body["description"] == f"Claude Code session (cwd: {proj_dir})"

    from routers.agents import agent_metadata

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        with patch("routers.agents.ostk") as mock_ostk, patch(
            "routers.agents._save_agent_state_async", AsyncMock()
        ), patch("routers.agents.chat_ack_bot", MagicMock()):
            mock_ostk._run = AsyncMock(return_value="")
            api_resp = await client.post("/api/agents/register", json=body)
    assert api_resp.status_code == 200, api_resp.text
    assert agent_metadata[body["name"]]["source"] == "claude-code"

    agent_metadata.pop(body["name"], None)


# ---------------------------------------------------------------------------
# 4. heartbeat-and-drain.sh + session-end.sh lifecycle parity
# ---------------------------------------------------------------------------


def test_heartbeat_and_session_end_gemini_and_claude_prefixes_match(
    tmp_path: Path, mock_youros_server: _RecordedServer
):
    """Verify heartbeat-and-drain.sh and session-end.sh target matching runtime prefixes."""
    # --- Gemini lifecycle ---
    gem_env, gem_proj = _build_hook_env(
        tmp_path, "gemini", mock_youros_server.base_url
    )
    hb_gem = subprocess.run(
        ["bash", str(HOOKS_DIR / "heartbeat-and-drain.sh")],
        input=json.dumps(
            {
                "session_id": "gem9876543210abcdef",
                "cwd": str(gem_proj),
                "hook_event_name": "BeforeTool",
                "tool_name": "run_shell_command",
                "tool_input": {"command": "git status"},
            }
        ),
        capture_output=True,
        text=True,
        env=gem_env,
        timeout=10,
    )
    assert hb_gem.returncode == 0, hb_gem.stderr
    assert isinstance(json.loads(hb_gem.stdout), dict), (
        f"Gemini heartbeat stdout must be JSON, got {hb_gem.stdout!r}"
    )

    deadline = time.time() + 3.0
    while time.time() < deadline:
        paths = [r["path"] for r in mock_youros_server.snapshot()]
        if "/api/agents/gemini-cli-gem9876543/heartbeat" in paths:
            break
        time.sleep(0.05)
    assert "/api/agents/gemini-cli-gem9876543/heartbeat" in [
        r["path"] for r in mock_youros_server.snapshot()
    ], mock_youros_server.snapshot()

    end_gem = subprocess.run(
        ["bash", str(HOOKS_DIR / "session-end.sh")],
        input=json.dumps(
            {
                "session_id": "gem9876543210abcdef",
                "cwd": str(gem_proj),
                "hook_event_name": "SessionEnd",
                "reason": "exit",
            }
        ),
        capture_output=True,
        text=True,
        env=gem_env,
        timeout=10,
    )
    assert end_gem.returncode == 0, end_gem.stderr
    assert isinstance(json.loads(end_gem.stdout), dict)
    assert "/api/agents/gemini-cli-gem9876543/complete" in [
        r["path"] for r in mock_youros_server.snapshot()
    ], mock_youros_server.snapshot()

    # --- Claude lifecycle ---
    cld_env, cld_proj = _build_hook_env(
        tmp_path, "claude", mock_youros_server.base_url
    )
    hb_cld = subprocess.run(
        ["bash", str(HOOKS_DIR / "heartbeat-and-drain.sh")],
        input=json.dumps(
            {
                "session_id": "cld1234567890abcdef",
                "cwd": str(cld_proj),
                "hook_event_name": "PreToolUse",
                "tool_name": "Bash",
                "tool_input": {"command": "git status"},
            }
        ),
        capture_output=True,
        text=True,
        env=cld_env,
        timeout=10,
    )
    assert hb_cld.returncode == 0, hb_cld.stderr

    deadline = time.time() + 3.0
    while time.time() < deadline:
        paths = [r["path"] for r in mock_youros_server.snapshot()]
        if "/api/agents/claude-code-cld1234567/heartbeat" in paths:
            break
        time.sleep(0.05)
    assert "/api/agents/claude-code-cld1234567/heartbeat" in [
        r["path"] for r in mock_youros_server.snapshot()
    ], mock_youros_server.snapshot()

    end_cld = subprocess.run(
        ["bash", str(HOOKS_DIR / "session-end.sh")],
        input=json.dumps(
            {
                "session_id": "cld1234567890abcdef",
                "cwd": str(cld_proj),
                "hook_event_name": "SessionEnd",
            }
        ),
        capture_output=True,
        text=True,
        env=cld_env,
        timeout=10,
    )
    assert end_cld.returncode == 0, end_cld.stderr
    assert "/api/agents/claude-code-cld1234567/complete" in [
        r["path"] for r in mock_youros_server.snapshot()
    ], mock_youros_server.snapshot()


# ---------------------------------------------------------------------------
# 5. pre-tool-guard.sh, post-tool-watch.sh, prompt-header.sh Gemini parity
# ---------------------------------------------------------------------------


def test_pre_tool_guard_gemini_handles_before_tool_and_bash_guards(
    tmp_path: Path, mock_youros_server: _RecordedServer
):
    """pre-tool-guard.sh handles Gemini BeforeTool payloads cleanly with JSON stdout."""
    gem_env, gem_proj = _build_hook_env(
        tmp_path, "gemini", mock_youros_server.base_url
    )

    # Safe shell command -> exit 0, clean JSON stdout
    ok_res = subprocess.run(
        ["bash", str(HOOKS_DIR / "pre-tool-guard.sh")],
        input=json.dumps(
            {
                "session_id": "gem9876543",
                "cwd": str(gem_proj),
                "hook_event_name": "BeforeTool",
                "tool_name": "run_shell_command",
                "tool_input": {"command": "git status -sb"},
            }
        ),
        capture_output=True,
        text=True,
        env=gem_env,
        timeout=10,
    )
    assert ok_res.returncode == 0, ok_res.stderr
    assert isinstance(json.loads(ok_res.stdout), dict)

    # Reserved zsh variable in Gemini run_shell_command -> triggers bash_guards advice on stderr,
    # while stdout remains valid JSON.
    bad_zsh_res = subprocess.run(
        ["bash", str(HOOKS_DIR / "pre-tool-guard.sh")],
        input=json.dumps(
            {
                "session_id": "gem9876543",
                "cwd": str(gem_proj),
                "hook_event_name": "BeforeTool",
                "tool_name": "run_shell_command",
                "tool_input": {"command": "path=/tmp/broken"},
            }
        ),
        capture_output=True,
        text=True,
        env=gem_env,
        timeout=10,
    )
    assert bad_zsh_res.returncode == 0
    assert "read-only variable" in bad_zsh_res.stderr
    assert isinstance(json.loads(bad_zsh_res.stdout), dict)

    # Subagent tool skipped cleanly with JSON stdout
    sub_res = subprocess.run(
        ["bash", str(HOOKS_DIR / "pre-tool-guard.sh")],
        input=json.dumps(
            {
                "session_id": "gem9876543",
                "cwd": str(gem_proj),
                "hook_event_name": "BeforeTool",
                "tool_name": "codebase_investigator",
                "tool_input": {"objective": "inspect hooks"},
            }
        ),
        capture_output=True,
        text=True,
        env=gem_env,
        timeout=10,
    )
    assert sub_res.returncode == 0
    assert isinstance(json.loads(sub_res.stdout), dict)


def test_post_tool_watch_and_prompt_header_gemini_json_hygiene(
    tmp_path: Path, mock_youros_server: _RecordedServer
):
    """post-tool-watch.sh (AfterTool) and prompt-header.sh (BeforeAgent) emit valid JSON."""
    gem_env, gem_proj = _build_hook_env(
        tmp_path, "gemini", mock_youros_server.base_url
    )

    # Enable edit_postwatch in sandboxed rules.json so 3 consecutive Gemini `replace`
    # edits trigger SAA REMINDER, proving plain-text rule output is wrapped in AfterTool JSON.
    rules_path = Path(gem_env["HOME"]) / ".youros" / "rules.json"
    rules_path.write_text(json.dumps({"rules": {"edit_postwatch": {"enabled": True}}}))
    target_file = str(gem_proj / "sample.py")
    last_out = ""
    for _ in range(3):
        ptw = subprocess.run(
            ["bash", str(HOOKS_DIR / "post-tool-watch.sh")],
            input=json.dumps(
                {
                    "session_id": "gem9876543",
                    "cwd": str(gem_proj),
                    "hook_event_name": "AfterTool",
                    "tool_name": "replace",
                    "tool_input": {"file_path": target_file},
                    "tool_response": {"llmContent": "ok"},
                }
            ),
            capture_output=True,
            text=True,
            env=gem_env,
            timeout=10,
        )
        assert ptw.returncode == 0, ptw.stderr
        parsed_ptw = json.loads(ptw.stdout)
        assert isinstance(parsed_ptw, dict)
        last_out = ptw.stdout

    parsed_third = json.loads(last_out)
    assert parsed_third["hookSpecificOutput"]["hookEventName"] == "AfterTool"
    assert "SAA REMINDER" in parsed_third["hookSpecificOutput"]["additionalContext"]

    # BeforeAgent -> prompt-header.sh wraps standing rules in BeforeAgent additionalContext JSON
    ph_gem = subprocess.run(
        ["bash", str(HOOKS_DIR / "prompt-header.sh")],
        input=json.dumps(
            {
                "session_id": "gem9876543",
                "cwd": str(gem_proj),
                "hook_event_name": "BeforeAgent",
                "prompt": "status check",
            }
        ),
        capture_output=True,
        text=True,
        env=gem_env,
        timeout=10,
    )
    assert ph_gem.returncode == 0, ph_gem.stderr
    parsed_ph = json.loads(ph_gem.stdout)
    assert parsed_ph["hookSpecificOutput"]["hookEventName"] == "BeforeAgent"
    assert "STANDING RULES:" in parsed_ph["hookSpecificOutput"]["additionalContext"]

    # Claude UserPromptSubmit -> prompt-header.sh keeps plain-text output
    cld_env, cld_proj = _build_hook_env(
        tmp_path, "claude", mock_youros_server.base_url
    )
    ph_cld = subprocess.run(
        ["bash", str(HOOKS_DIR / "prompt-header.sh")],
        input=json.dumps(
            {
                "session_id": "cld1234567",
                "cwd": str(cld_proj),
                "hook_event_name": "UserPromptSubmit",
                "prompt": "status check",
            }
        ),
        capture_output=True,
        text=True,
        env=cld_env,
        timeout=10,
    )
    assert ph_cld.returncode == 0, ph_cld.stderr
    assert "STANDING RULES:" in ph_cld.stdout


def test_subagent_hooks_gemini_handle_investigator_and_generalist_cleanly(
    tmp_path: Path, mock_youros_server: _RecordedServer
):
    """pre-agent-guard.sh, complete-agent.sh, and post-agent-watch.sh emit clean JSON on Gemini subagent tools."""
    gem_env, gem_proj = _build_hook_env(
        tmp_path, "gemini", mock_youros_server.base_url
    )

    pre_res = subprocess.run(
        ["bash", str(HOOKS_DIR / "pre-agent-guard.sh")],
        input=json.dumps(
            {
                "session_id": "gem9876543",
                "cwd": str(gem_proj),
                "hook_event_name": "BeforeTool",
                "tool_name": "codebase_investigator",
                "tool_input": {"objective": "read-only codebase check"},
            }
        ),
        capture_output=True,
        text=True,
        env=gem_env,
        timeout=10,
    )
    assert pre_res.returncode == 0, pre_res.stderr
    assert isinstance(json.loads(pre_res.stdout), dict)

    comp_res = subprocess.run(
        ["bash", str(HOOKS_DIR / "complete-agent.sh")],
        input=json.dumps(
            {
                "session_id": "gem9876543",
                "cwd": str(gem_proj),
                "hook_event_name": "AfterTool",
                "tool_name": "generalist",
                "tool_input": {"request": "summarize"},
                "tool_response": {"llmContent": "done"},
            }
        ),
        capture_output=True,
        text=True,
        env=gem_env,
        timeout=10,
    )
    assert comp_res.returncode == 0, comp_res.stderr
    assert isinstance(json.loads(comp_res.stdout), dict)

    watch_res = subprocess.run(
        ["bash", str(HOOKS_DIR / "post-agent-watch.sh")],
        input=json.dumps(
            {
                "session_id": "gem9876543",
                "cwd": str(gem_proj),
                "hook_event_name": "AfterTool",
                "tool_name": "codebase_investigator",
                "tool_input": {"objective": "read-only check"},
                "tool_response": {"llmContent": "report"},
            }
        ),
        capture_output=True,
        text=True,
        env=gem_env,
        timeout=10,
    )
    assert watch_res.returncode == 0, watch_res.stderr
    assert isinstance(json.loads(watch_res.stdout), dict)


# ---------------------------------------------------------------------------
# 6. Item 16 (3117): Gemini subagent AfterTool without tool_use_id must not
#    touch Claude's shared last.bg / last.name pointers
# ---------------------------------------------------------------------------


def test_complete_agent_gemini_without_tool_use_id_preserves_claude_last_files(
    tmp_path: Path, mock_youros_server: _RecordedServer
):
    """Gemini AfterTool without tool_use_id exits {} without reading or truncating last.bg/last.name."""
    gem_env, gem_proj = _build_hook_env(
        tmp_path, "gemini", mock_youros_server.base_url
    )
    subagents_dir = Path(gem_env["HOME"]) / ".youros" / "subagents"
    last_name = subagents_dir / "last.name"
    last_bg = subagents_dir / "last.bg"

    # Case A: Claude background subagent markers present (both last.name and last.bg).
    last_name.write_text("claude-worker-live\n", encoding="utf-8")
    last_bg.write_text("1\n", encoding="utf-8")

    res_bg = subprocess.run(
        ["bash", str(HOOKS_DIR / "complete-agent.sh")],
        input=json.dumps(
            {
                "session_id": "gem9876543",
                "cwd": str(gem_proj),
                "hook_event_name": "AfterTool",
                "tool_name": "generalist",
                "tool_input": {"request": "inspect"},
                "tool_response": {"llmContent": "finished"},
            }
        ),
        capture_output=True,
        text=True,
        env=gem_env,
        timeout=10,
    )
    assert res_bg.returncode == 0, res_bg.stderr
    assert json.loads(res_bg.stdout) == {}
    assert last_bg.read_text(encoding="utf-8").strip() == "1", (
        "Gemini AfterTool without tool_use_id must not truncate Claude's last.bg"
    )
    assert last_name.read_text(encoding="utf-8").strip() == "claude-worker-live", (
        "Gemini AfterTool without tool_use_id must not modify Claude's last.name"
    )
    assert mock_youros_server.snapshot() == [], mock_youros_server.snapshot()

    # Case B: Foreground Claude subagent marker present (last.name only, no last.bg).
    last_bg.unlink()
    res_fg = subprocess.run(
        ["bash", str(HOOKS_DIR / "complete-agent.sh")],
        input=json.dumps(
            {
                "session_id": "gem9876543",
                "cwd": str(gem_proj),
                "hook_event_name": "AfterTool",
                "tool_name": "codebase_investigator",
                "tool_input": {"objective": "check"},
                "tool_response": {"llmContent": "finished"},
            }
        ),
        capture_output=True,
        text=True,
        env=gem_env,
        timeout=10,
    )
    assert res_fg.returncode == 0, res_fg.stderr
    assert json.loads(res_fg.stdout) == {}
    assert last_name.read_text(encoding="utf-8").strip() == "claude-worker-live", (
        "Gemini AfterTool without tool_use_id must not clear Claude's last.name"
    )
    complete_reqs = [
        r for r in mock_youros_server.snapshot() if "/complete" in r["path"]
    ]
    assert complete_reqs == [], f"Unexpected /complete posted: {complete_reqs}"

    # Case C: Claude PostToolUse without tool_use_id still falls back to last.name.
    cld_env, cld_proj = _build_hook_env(
        tmp_path, "claude", mock_youros_server.base_url
    )
    cld_last_name = Path(cld_env["HOME"]) / ".youros" / "subagents" / "last.name"
    cld_last_name.write_text("claude-fg-worker\n", encoding="utf-8")
    res_cld = subprocess.run(
        ["bash", str(HOOKS_DIR / "complete-agent.sh")],
        input=json.dumps(
            {
                "session_id": "cld1234567",
                "cwd": str(cld_proj),
                "hook_event_name": "PostToolUse",
                "tool_name": "Agent",
                "tool_response": {"output": "all done"},
            }
        ),
        capture_output=True,
        text=True,
        env=cld_env,
        timeout=10,
    )
    assert res_cld.returncode == 0, res_cld.stderr
    assert "/api/agents/claude-fg-worker/complete" in [
        r["path"] for r in mock_youros_server.snapshot()
    ], mock_youros_server.snapshot()


def test_post_agent_watch_gemini_without_tool_use_id_ignores_claude_last_name(
    tmp_path: Path, mock_youros_server: _RecordedServer
):
    """Gemini post-agent-watch.sh without tool_use_id exits {} without reading last.name."""
    gem_env, gem_proj = _build_hook_env(
        tmp_path, "gemini", mock_youros_server.base_url
    )
    subagents_dir = Path(gem_env["HOME"]) / ".youros" / "subagents"
    last_name = subagents_dir / "last.name"
    last_name.write_text("claude-worker-live\n", encoding="utf-8")

    # Enable both rules so we catch any fallback read of last.name.
    rules_path = Path(gem_env["HOME"]) / ".youros" / "rules.json"
    rules_path.write_text(
        json.dumps(
            {
                "rules": {
                    "auto_monitor_spawn": {"enabled": True},
                    "scaffold_commit_watcher": {"enabled": True},
                }
            }
        ),
        encoding="utf-8",
    )
    gem_env["TORIOS_API_BASE"] = mock_youros_server.base_url

    watch_res = subprocess.run(
        ["bash", str(HOOKS_DIR / "post-agent-watch.sh")],
        input=json.dumps(
            {
                "session_id": "gem9876543",
                "cwd": str(gem_proj),
                "hook_event_name": "AfterTool",
                "tool_name": "codebase_investigator",
                "tool_input": {"objective": "read-only check"},
                "tool_response": {"llmContent": "report"},
            }
        ),
        capture_output=True,
        text=True,
        env=gem_env,
        timeout=10,
    )
    assert watch_res.returncode == 0, watch_res.stderr
    assert json.loads(watch_res.stdout) == {}
    assert last_name.read_text(encoding="utf-8").strip() == "claude-worker-live"
    assert "claude-worker-live" not in watch_res.stderr, watch_res.stderr
    assert mock_youros_server.snapshot() == [], mock_youros_server.snapshot()


# ---------------------------------------------------------------------------
# 7. Item 17 (3117): session-end.sh skips /complete when YOUROS_AGENT_NAME set
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("runtime", ["claude", "gemini"])
def test_session_end_skips_complete_when_youros_agent_name_is_set(
    tmp_path: Path, mock_youros_server: _RecordedServer, runtime: str
):
    """Backend-spawned agents (YOUROS_AGENT_NAME set) must not overwrite pending_summary via session-end.sh."""
    env, proj_dir = _build_hook_env(tmp_path, runtime, mock_youros_server.base_url)
    env["YOUROS_AGENT_NAME"] = "spawned-worker-42"

    res = subprocess.run(
        ["bash", str(HOOKS_DIR / "session-end.sh")],
        input=json.dumps(
            {
                "session_id": f"{runtime[:3]}9988776655",
                "cwd": str(proj_dir),
                "hook_event_name": "SessionEnd",
                "reason": "exit",
            }
        ),
        capture_output=True,
        text=True,
        env=env,
        timeout=10,
    )
    assert res.returncode == 0, res.stderr
    if runtime == "gemini":
        assert json.loads(res.stdout) == {}

    complete_reqs = [
        r for r in mock_youros_server.snapshot() if "/api/agents/" in r["path"] and r["path"].endswith("/complete")
    ]
    assert complete_reqs == [], (
        f"session-end.sh must skip /complete when YOUROS_AGENT_NAME is set, got: {complete_reqs}"
    )


# ---------------------------------------------------------------------------
# 8. Item 19 (3117): Gemini completion announcements move from BeforeTool to AfterTool
# ---------------------------------------------------------------------------


def test_gemini_completion_announcements_preserved_in_before_tool_and_drained_in_after_tool(
    tmp_path: Path, mock_youros_server: _RecordedServer
):
    """heartbeat-and-drain.sh preserves pending announcements for Gemini; post-tool-watch.sh drains and emits AfterTool additionalContext."""
    gem_env, gem_proj = _build_hook_env(
        tmp_path, "gemini", mock_youros_server.base_url
    )
    annc_file = (
        Path(gem_env["HOME"])
        / ".youros"
        / "subagents"
        / "pending-completion-announcements.jsonl"
    )
    annc_row = {
        "name": "worker-alpha",
        "status": "completed",
        "summary": "shipped fix",
        "completed_at": "2026-11-26T17:00:00Z",
    }
    annc_file.write_text(json.dumps(annc_row) + "\n", encoding="utf-8")

    # 1. BeforeTool (heartbeat-and-drain.sh) MUST leave pending-completion-announcements.jsonl intact
    #    and emit empty {} JSON for Gemini (since Gemini CLI 0.57.0 ignores BeforeTool additionalContext).
    hb_res = subprocess.run(
        ["bash", str(HOOKS_DIR / "heartbeat-and-drain.sh")],
        input=json.dumps(
            {
                "session_id": "gem9876543210abcdef",
                "cwd": str(gem_proj),
                "hook_event_name": "BeforeTool",
                "tool_name": "run_shell_command",
                "tool_input": {"command": "git status"},
            }
        ),
        capture_output=True,
        text=True,
        env=gem_env,
        timeout=10,
    )
    assert hb_res.returncode == 0, hb_res.stderr
    assert json.loads(hb_res.stdout) == {}, f"Expected {{}} on Gemini BeforeTool, got {hb_res.stdout!r}"
    assert annc_file.is_file() and "worker-alpha" in annc_file.read_text(encoding="utf-8"), (
        "heartbeat-and-drain.sh must not drain pending-completion-announcements.jsonl for Gemini"
    )

    # 2. AfterTool (post-tool-watch.sh) drains the file and emits AfterTool additionalContext.
    ptw_res = subprocess.run(
        ["bash", str(HOOKS_DIR / "post-tool-watch.sh")],
        input=json.dumps(
            {
                "session_id": "gem9876543210abcdef",
                "cwd": str(gem_proj),
                "hook_event_name": "AfterTool",
                "tool_name": "run_shell_command",
                "tool_input": {"command": "git status"},
                "tool_response": {"llmContent": "clean"},
            }
        ),
        capture_output=True,
        text=True,
        env=gem_env,
        timeout=10,
    )
    assert ptw_res.returncode == 0, ptw_res.stderr
    parsed_ptw = json.loads(ptw_res.stdout)
    assert parsed_ptw["hookSpecificOutput"]["hookEventName"] == "AfterTool"
    ctx = parsed_ptw["hookSpecificOutput"]["additionalContext"]
    assert "AGENT LANDED" in ctx
    assert "worker-alpha" in ctx
    assert "shipped fix" in ctx
    assert not annc_file.exists(), "post-tool-watch.sh must drain and remove pending-completion-announcements.jsonl"

    # 3. Collision test: rule output (SAA REMINDER) + pending announcement on the SAME AfterTool call
    #    must produce ONE valid JSON object containing both messages.
    rules_path = Path(gem_env["HOME"]) / ".youros" / "rules.json"
    rules_path.write_text(json.dumps({"rules": {"edit_postwatch": {"enabled": True}}}))
    target_file = str(gem_proj / "collision.py")
    for _ in range(2):
        subprocess.run(
            ["bash", str(HOOKS_DIR / "post-tool-watch.sh")],
            input=json.dumps(
                {
                    "session_id": "gem9876543210abcdef",
                    "cwd": str(gem_proj),
                    "hook_event_name": "AfterTool",
                    "tool_name": "replace",
                    "tool_input": {"file_path": target_file},
                    "tool_response": {"llmContent": "ok"},
                }
            ),
            capture_output=True,
            text=True,
            env=gem_env,
            timeout=10,
            check=True,
        )

    annc_file.write_text(
        json.dumps(
            {
                "name": "worker-beta",
                "status": "completed",
                "summary": "merged pr",
                "completed_at": "2026-11-26T17:01:00Z",
            }
        )
        + "\n",
        encoding="utf-8",
    )
    ptw_both = subprocess.run(
        ["bash", str(HOOKS_DIR / "post-tool-watch.sh")],
        input=json.dumps(
            {
                "session_id": "gem9876543210abcdef",
                "cwd": str(gem_proj),
                "hook_event_name": "AfterTool",
                "tool_name": "replace",
                "tool_input": {"file_path": target_file},
                "tool_response": {"llmContent": "ok"},
            }
        ),
        capture_output=True,
        text=True,
        env=gem_env,
        timeout=10,
    )
    assert ptw_both.returncode == 0, ptw_both.stderr
    parsed_both = json.loads(ptw_both.stdout)
    assert parsed_both["hookSpecificOutput"]["hookEventName"] == "AfterTool"
    both_ctx = parsed_both["hookSpecificOutput"]["additionalContext"]
    assert "SAA REMINDER" in both_ctx
    assert "AGENT LANDED" in both_ctx
    assert "worker-beta" in both_ctx
    assert not annc_file.exists()

    # 4. Claude backward compatibility: PreToolUse drains pending announcements in plain text.
    cld_env, cld_proj = _build_hook_env(
        tmp_path, "claude", mock_youros_server.base_url
    )
    cld_annc = (
        Path(cld_env["HOME"])
        / ".youros"
        / "subagents"
        / "pending-completion-announcements.jsonl"
    )
    cld_annc.write_text(json.dumps(annc_row) + "\n", encoding="utf-8")
    hb_cld = subprocess.run(
        ["bash", str(HOOKS_DIR / "heartbeat-and-drain.sh")],
        input=json.dumps(
            {
                "session_id": "cld1234567890abcdef",
                "cwd": str(cld_proj),
                "hook_event_name": "PreToolUse",
                "tool_name": "Bash",
                "tool_input": {"command": "git status"},
            }
        ),
        capture_output=True,
        text=True,
        env=cld_env,
        timeout=10,
    )
    assert hb_cld.returncode == 0, hb_cld.stderr
    assert "AGENT LANDED" in hb_cld.stdout
    assert "worker-alpha" in hb_cld.stdout
    assert not cld_annc.exists()


# ---------------------------------------------------------------------------
# 9. Item 22: agent_completion_watcher_singleton.sh cleanup scoped to sandbox
# ---------------------------------------------------------------------------


def test_agent_completion_watcher_singleton_test_is_sandbox_scoped():
    """agent_completion_watcher_singleton.sh must copy the watcher into $SCRATCH and scope kills to $SCRATCH."""
    script_path = HOOKS_DIR / "tests" / "agent_completion_watcher_singleton.sh"
    src = script_path.read_text(encoding="utf-8")
    assert 'pgrep -f "agent-completion-watcher.sh"' not in src, (
        "Unscoped pgrep -f 'agent-completion-watcher.sh' kills live watchers on the machine"
    )
    assert 'pgrep -f "$SCRATCH"' in src, (
        "agent_completion_watcher_singleton.sh must scope process cleanup to $SCRATCH"
    )
    assert re.search(r"cp\s+\"[^\"]+\"\s+\"\$WATCHER\"", src), (
        "agent_completion_watcher_singleton.sh must copy the watcher script into $SCRATCH"
    )


# ---------------------------------------------------------------------------
# 10. Item 21 (3117): Gemini model name + backend/reaper/watcher liveness parity
# ---------------------------------------------------------------------------


def test_session_start_gemini_without_model_does_not_create_current_model_file(
    tmp_path: Path, mock_youros_server: _RecordedServer
):
    """When .ostk/current_model does not exist, Gemini SessionStart with no model must not write 'unknown'."""
    env, proj_dir = _build_hook_env(tmp_path, "gemini", mock_youros_server.base_url)
    current_model_file = proj_dir / ".ostk" / "current_model"
    assert not current_model_file.exists()

    res = subprocess.run(
        ["bash", str(HOOKS_DIR / "session-start.sh")],
        input=json.dumps(
            {
                "session_id": "gem1122334455",
                "cwd": str(proj_dir),
                "hook_event_name": "SessionStart",
            }
        ),
        capture_output=True,
        text=True,
        env=env,
        timeout=10,
    )
    assert res.returncode == 0, res.stderr
    assert not current_model_file.exists(), (
        "session-start.sh must not write 'unknown' into .ostk/current_model"
    )
    reg_reqs = [r for r in mock_youros_server.snapshot() if r["path"] == "/api/agents/register"]
    assert len(reg_reqs) == 1
    assert reg_reqs[0]["body"]["model"] == "unknown"


def test_recover_stale_agents_keeps_active_gemini_cli_sessions_alive(monkeypatch):
    """Item 21: _recover_stale_agents must keep active gemini-cli rows running across restarts."""
    from datetime import datetime, timedelta, timezone
    import routers.agents as agents_mod

    now = datetime.now(timezone.utc)
    recent_hb = (now - timedelta(seconds=30)).isoformat()
    old_hb = (now - timedelta(hours=2)).isoformat()
    fake_pid = 777777
    killed_pids: list[tuple[int, int]] = []

    saved_meta = dict(agents_mod.agent_metadata)
    try:
        agents_mod.agent_metadata.clear()
        agents_mod.agent_metadata["gemini-cli-live-hb"] = {
            "source": "gemini-cli",
            "status": "running",
            "spawned_at": recent_hb,
            "last_heartbeat_at": recent_hb,
        }
        agents_mod.agent_metadata["gemini-cli-orphan-pid"] = {
            "source": "gemini-cli",
            "status": "running",
            "spawned_at": old_hb,
            "last_heartbeat_at": old_hb,
            "pid": fake_pid,
        }

        monkeypatch.setattr(agents_mod, "_save_agent_state", lambda: None)
        monkeypatch.setattr(agents_mod, "_is_pid_alive", lambda pid: pid == fake_pid)
        monkeypatch.setattr(agents_mod, "_is_pid_my_child", lambda pid: False)
        monkeypatch.setattr(os, "kill", lambda pid, sig: killed_pids.append((pid, sig)))

        agents_mod._recover_stale_agents()

        assert killed_pids == [], f"Live gemini-cli PID must not be signalled: {killed_pids}"
        assert agents_mod.agent_metadata["gemini-cli-live-hb"]["status"] == "running", (
            "Active gemini-cli session with fresh heartbeat must not be marked abandoned on restart"
        )
        assert agents_mod.agent_metadata["gemini-cli-orphan-pid"]["status"] == "running", (
            "Active gemini-cli session with live orphan PID must not be marked abandoned on restart"
        )
    finally:
        agents_mod.agent_metadata.clear()
        agents_mod.agent_metadata.update(saved_meta)


def test_ghost_reaper_includes_gemini_cli_alongside_claude_code(tmp_path, monkeypatch):
    """Item 21: ghost_reaper keeps live gemini-cli sessions and reaps dead/wallclock ghosts."""
    from datetime import datetime, timedelta, timezone
    from services.ghost_reaper import find_wallclock_exceeded, reap_ghost_agents

    now = datetime(2026, 11, 26, 18, 0, 0, tzinfo=timezone.utc)
    fresh = (now - timedelta(minutes=1)).isoformat()
    stale = (now - timedelta(minutes=10)).isoformat()
    old_spawn = (now - timedelta(hours=7)).isoformat()

    (tmp_path / "gemini-ghost.md").write_text("")
    (tmp_path / "gemini-live.md").write_text("")

    registry = {
        "gemini-ghost": {"source": "gemini-cli", "status": "running", "last_heartbeat_at": stale},
        "gemini-live": {"source": "gemini-cli", "status": "running", "last_heartbeat_at": fresh},
    }
    victims = reap_ghost_agents(registry, tmp_path, now)
    assert victims == ["gemini-ghost"]

    monkeypatch.setattr(os, "kill", lambda pid, sig: None)
    wc_reg = {
        "gemini-stuck": {
            "source": "gemini-cli",
            "status": "running",
            "spawned_at": old_spawn,
            "pid": 54321,
        }
    }
    exceeded = find_wallclock_exceeded(wc_reg, tmp_path, now)
    assert exceeded == [("gemini-stuck", 54321)]


def test_agent_completion_watcher_tracks_gemini_cli_subagents_and_skips_main_sessions(tmp_path):
    """Item 21: agent-completion-watcher.sh polls all sources and announces gemini-cli subagent landings."""
    watcher_src = (HOOKS_DIR / "lib" / "agent-completion-watcher.sh").read_text(encoding="utf-8")
    assert "?source=claude-code&summary=1" not in watcher_src, (
        "Watcher curl must not filter out gemini-cli agents with ?source=claude-code"
    )
    assert "?summary=1" in watcher_src

    # Extract POLL_PY block from agent-completion-watcher.sh and run it directly against a fixture.
    m = re.search(r"POLL_PY='\n(.*?)\n'", watcher_src, re.DOTALL)
    assert m is not None, "Could not locate POLL_PY block in agent-completion-watcher.sh"
    poll_py = m.group(1)

    resp_file = tmp_path / "resp.json"
    annc_file = tmp_path / "annc.jsonl"
    state_file = tmp_path / "state.jsonl"
    count_file = tmp_path / "count.txt"

    # Poll 1: gemini subagent running + gemini main session running
    resp_file.write_text(
        json.dumps(
            {
                "agents": [
                    {"name": "gemini-worker-1", "source": "gemini-cli", "status": "running"},
                    {"name": "gemini-cli-abc1234567", "source": "gemini-cli", "status": "running"},
                    {"name": "claude-code-def1234567", "source": "claude-code", "status": "running"},
                ]
            }
        ),
        encoding="utf-8",
    )
    r1 = subprocess.run(
        [sys.executable, "-c", poll_py, str(resp_file), str(annc_file), str(state_file), str(count_file)],
        capture_output=True,
        text=True,
        check=True,
    )
    assert r1.returncode == 0
    assert count_file.read_text(encoding="utf-8").strip() == "1"
    state_rows = [json.loads(line) for line in state_file.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert state_rows == [{"name": "gemini-worker-1", "status": "running"}]

    # Poll 2: gemini subagent completes -> announcement emitted
    resp_file.write_text(
        json.dumps(
            {
                "agents": [
                    {"name": "gemini-worker-1", "source": "gemini-cli", "status": "completed"},
                    {"name": "gemini-cli-abc1234567", "source": "gemini-cli", "status": "completed"},
                ]
            }
        ),
        encoding="utf-8",
    )
    r2 = subprocess.run(
        [sys.executable, "-c", poll_py, str(resp_file), str(annc_file), str(state_file), str(count_file)],
        capture_output=True,
        text=True,
        check=True,
    )
    assert r2.returncode == 0
    assert count_file.read_text(encoding="utf-8").strip() == "0"
    annc_rows = [json.loads(line) for line in annc_file.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(annc_rows) == 1
    assert annc_rows[0]["name"] == "gemini-worker-1"
    assert annc_rows[0]["status"] == "completed"



