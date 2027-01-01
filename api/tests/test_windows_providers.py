"""AI program discovery, launching, tool setup, secrets, and ostk updates on Windows.

Windows is simulated by patching each module's own ``is_windows`` switch, never
``os.name`` (which breaks pathlib).
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import os
import shutil
import signal
import stat
import subprocess
import sys
import tarfile
import time
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from services import (
    antigravity_provider,
    chat_programs,
    claude_code_provider as ccp,
    cli_paths,
    codex_provider,
    gemini_cli_provider as gcp,
    ostk_secrets,
    provider_detection,
    token_metrics,
    upgrade_check,
    workspace_bootstrap,
)
from services.ostk import OstkError

REPO_ROOT = Path(__file__).resolve().parents[2]
MCP_QUIET = REPO_ROOT / "scripts" / "mcp-quiet.mjs"
_REAL_AGY_FIND_PROGRAM = antigravity_provider.find_program

# What npm writes today, for a script and for a native program.
NEW_JS_LAUNCHER = """@ECHO off
GOTO start
:find_dp0
SET dp0=%~dp0
EXIT /b
:start
SETLOCAL
CALL :find_dp0

IF EXIST "%dp0%\\node.exe" (
  SET "_prog=%dp0%\\node.exe"
) ELSE (
  SET "_prog=node"
  SET PATHEXT=%PATHEXT:;.JS;=;%
)

endLocal & goto #_undefined_# 2>NUL || title %COMSPEC% & "%_prog%" {flags} "%dp0%\\{target}" %*
"""
NEW_EXE_LAUNCHER = """@ECHO off
GOTO start
:find_dp0
SET dp0=%~dp0
EXIT /b
:start
SETLOCAL
CALL :find_dp0
"%dp0%\\{target}"   %*
"""
OLD_JS_LAUNCHER = """@IF EXIST "%~dp0\\node.exe" (
  "%~dp0\\node.exe" "%~dp0\\{target}" %*
) ELSE (
  @SETLOCAL
  @SET PATHEXT=%PATHEXT:;.JS;=;%
  node "%~dp0\\{target}" %*
)
"""


def _launcher(folder: Path, name: str, template: str, target: str, flags: str = "") -> Path:
    real = folder.joinpath(*target.split("\\"))
    real.parent.mkdir(parents=True, exist_ok=True)
    real.write_bytes(b"MZ")
    path = folder / f"{name}.cmd"
    text = template.replace("{target}", target).replace("{flags}", flags)
    path.write_bytes(text.replace("\n", "\r\n").encode())
    return path


@pytest.fixture()
def windows(tmp_path, monkeypatch):
    """Pretend to be Windows, with nothing real reachable."""
    appdata = tmp_path / "Roaming"
    npm = appdata / "npm"
    npm.mkdir(parents=True)
    node_dir = tmp_path / "Program Files" / "nodejs"
    node_dir.mkdir(parents=True)
    (node_dir / "node.exe").write_bytes(b"MZ")
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("APPDATA", str(appdata))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "Local"))
    monkeypatch.setenv("ProgramFiles", str(node_dir.parent))
    monkeypatch.setenv("PATH", "")
    for name in ("PATHEXT", "YOUROS_BIN_DIR", "NVM_HOME", "NVM_SYMLINK", "VOLTA_HOME",
                 "GEMINI_CLI_PATH", "CODEX_CLI_PATH", "ANTIGRAVITY_CLI_PATH"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(cli_paths, "_is_windows", lambda: True)
    monkeypatch.setattr(antigravity_provider, "find_program", _REAL_AGY_FIND_PROGRAM)
    for module in (chat_programs, ccp, gcp, antigravity_provider, codex_provider,
                   provider_detection, token_metrics, upgrade_check):
        monkeypatch.setattr(module, "is_windows", lambda: True)
    return SimpleNamespace(npm=npm, node=str(node_dir / "node.exe"), home=home, appdata=appdata)


class FakeStdin:
    def __init__(self) -> None:
        self.data = b""
        self.closed = False

    def write(self, data: bytes) -> None:
        self.data += data

    async def drain(self) -> None:
        pass

    def close(self) -> None:
        self.closed = True


class FakeProc:
    def __init__(self, lines: list[dict] = (), returncode: int = 0) -> None:
        self._lines = [(json.dumps(line) + "\n").encode() for line in lines]
        self.stdin = FakeStdin()
        self.stdout = SimpleNamespace(readline=self._readline)
        self.stderr = SimpleNamespace(read=AsyncMock(return_value=b""))
        self.returncode = returncode
        self.pid = 4242
        self.killed = False

    async def _readline(self) -> bytes:
        return self._lines.pop(0) if self._lines else b""

    async def wait(self) -> int:
        return self.returncode

    async def communicate(self, input=None):  # noqa: A002 - matches asyncio's name
        self.sent = input
        return b"", b""

    def kill(self) -> None:
        self.killed = True


def _capture_exec(monkeypatch, proc):
    calls: list[tuple[list[str], dict]] = []

    async def fake_exec(*argv, **kwargs):
        calls.append((list(argv), kwargs))
        return proc

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
    return calls


# --- unwrapping .cmd launchers ---------------------------------------------------


def test_new_npm_launcher_becomes_node_with_its_own_flags(windows):
    path = _launcher(windows.npm, "gemini", NEW_JS_LAUNCHER,
                     "node_modules\\@google\\gemini-cli\\bundle\\gemini.js", "--no-warnings=DEP0040")
    js = windows.npm / "node_modules/@google/gemini-cli/bundle/gemini.js"
    assert cli_paths.unwrap_windows_cmd_shim(path) == [windows.node, "--no-warnings=DEP0040", str(js)]
    assert cli_paths.prepare_subprocess_argv([str(path), "-p", "a\nb & %PATH%"]) == [
        windows.node, "--no-warnings=DEP0040", str(js), "-p", "a\nb & %PATH%",
    ]


def test_old_npm_launcher_becomes_node(windows):
    path = _launcher(windows.npm, "codex", OLD_JS_LAUNCHER, "node_modules\\@openai\\codex\\bin\\codex.js")
    assert cli_paths.unwrap_windows_cmd_shim(path) == [
        windows.node, str(windows.npm / "node_modules/@openai/codex/bin/codex.js"),
    ]


def test_launcher_for_a_native_program_becomes_that_program(windows):
    path = _launcher(windows.npm, "claude", NEW_EXE_LAUNCHER,
                     "node_modules\\@anthropic-ai\\claude-code\\bin\\claude.exe")
    exe = str(windows.npm / "node_modules/@anthropic-ai/claude-code/bin/claude.exe")
    assert cli_paths.unwrap_windows_cmd_shim(path) == [exe]
    assert cli_paths.prepare_subprocess_argv(["claude", "auth", "status"]) == [exe, "auth", "status"]


def test_a_launcher_that_is_not_from_npm_is_left_alone(windows):
    path = windows.npm / "gcloud.cmd"
    path.write_text('@echo off\r\n"%COMSPEC%" /C python gcloud.py %*\r\n', encoding="utf-8")
    assert cli_paths.unwrap_windows_cmd_shim(path) is None
    assert cli_paths.prepare_subprocess_argv(["gcloud", "config"]) == [str(path), "config"]


def test_arguments_are_untouched_off_windows(monkeypatch):
    monkeypatch.setattr(cli_paths, "_is_windows", lambda: False)
    assert cli_paths.prepare_subprocess_argv(["gcloud", "config"]) == ["gcloud", "config"]


# --- finding each program ----------------------------------------------------------


@pytest.mark.parametrize("name, find", [
    ("claude", lambda: ccp._find_claude_binary()),
    ("gemini", lambda: gcp._find_gemini_binary()),
    ("codex", lambda: codex_provider.find_program()),
    ("agy", lambda: antigravity_provider.find_program()),
])
def test_finds_the_cmd_and_not_the_shell_script_beside_it(windows, name, find):
    script = windows.npm / name
    script.write_text("#!/bin/sh\n", encoding="utf-8")
    script.chmod(0o755)
    assert find() is None
    launcher = windows.npm / f"{name}.cmd"
    launcher.write_text("@echo off\r\n", encoding="utf-8")
    assert find() == str(launcher)


def test_program_path_override_still_wins(windows, tmp_path, monkeypatch):
    (windows.npm / "codex.cmd").write_text("@echo off\r\n", encoding="utf-8")
    chosen = tmp_path / "mine.exe"
    chosen.write_bytes(b"MZ")
    monkeypatch.setenv("CODEX_CLI_PATH", str(chosen))
    assert codex_provider.find_program() == str(chosen)


# --- Google and ostk checks ----------------------------------------------------------


@pytest.mark.asyncio
async def test_google_sign_in_is_found_in_appdata(windows, monkeypatch):
    monkeypatch.delenv("GOOGLE_APPLICATION_CREDENTIALS", raising=False)
    monkeypatch.setattr(subprocess, "run", MagicMock(side_effect=FileNotFoundError))
    assert await provider_detection.detect_vertex_ai() is False
    assert workspace_bootstrap._gemini_local_signed_in(windows.home) is False
    creds = windows.appdata / "gcloud" / "application_default_credentials.json"
    creds.parent.mkdir()
    creds.write_text("{}", encoding="utf-8")
    assert await provider_detection.detect_vertex_ai() is True
    assert workspace_bootstrap._gemini_local_signed_in(windows.home) is True


@pytest.mark.asyncio
async def test_gcloud_and_ostk_run_by_full_path(windows, monkeypatch):
    monkeypatch.delenv("GOOGLE_APPLICATION_CREDENTIALS", raising=False)
    gcloud = windows.npm / "gcloud.cmd"
    gcloud.write_text("@echo off\r\n", encoding="utf-8")
    ostk = windows.home / ".local" / "bin" / "ostk.exe"
    ostk.parent.mkdir(parents=True)
    ostk.write_bytes(b"MZ")
    seen = []

    def fake_run(cmd, **_kwargs):
        seen.append(cmd[0])
        return SimpleNamespace(returncode=0, stdout="{}", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    assert await provider_detection.detect_vertex_ai() is True
    trust = await provider_detection.detect_ostk_trust(force=True, cwd=windows.home)
    assert trust["ostk_available"] is True
    assert token_metrics._run_ostk_metrics_json() == {}
    assert seen == [str(gcloud), str(ostk), str(ostk)]


# --- long prompts ------------------------------------------------------------------------

LONG = "line one\n" + "word & %PATH% \u2192 " * 2000


def _claude_result(stdout=b"answer"):
    return SimpleNamespace(returncode=0, stdout=stdout, stderr=b"")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "on_windows, prompt, by_stdin",
    [
        (True, "hi", True),
        (True, LONG, True),
        (False, "hi", False),
        (False, LONG, True),
    ],
    ids=["win-short", "win-long", "posix-short", "posix-long"],
)
async def test_claude_complete_prompt_route(monkeypatch, on_windows, prompt, by_stdin):
    monkeypatch.setattr(cli_paths, "_is_windows", lambda: on_windows)
    monkeypatch.setattr(ccp, "_find_claude_binary", lambda: "/bin/claude")
    run = MagicMock(return_value=_claude_result())
    monkeypatch.setattr(subprocess, "run", run)
    assert await ccp.complete([{"role": "user", "content": prompt}]) == "answer"
    argv, kwargs = run.call_args.args[0], run.call_args.kwargs
    whole = ccp._messages_to_prompt([{"role": "user", "content": prompt}], None)
    if by_stdin:
        assert kwargs["input"] == whole.encode("utf-8")
        assert "--" not in argv and whole not in argv
    else:
        assert "input" not in kwargs
        assert argv[-2:] == ["--", whole]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "prompt, by_stdin",
    [("hi", False), (LONG, True)],
    ids=["short", "long"],
)
async def test_claude_one_off_chat_prompt_route(monkeypatch, prompt, by_stdin):
    monkeypatch.setattr(ccp, "_find_claude_binary", lambda: "/bin/claude")
    proc = FakeProc([{"type": "result", "usage": {}}])
    calls = _capture_exec(monkeypatch, proc)
    await ccp.stream_chat([{"role": "user", "content": prompt}], AsyncMock())
    argv, kwargs = calls[0]
    whole = ccp._messages_to_prompt([{"role": "user", "content": prompt}], None)
    if by_stdin or os.name == "nt":  # Windows always sends the prompt this way
        assert kwargs["stdin"] == asyncio.subprocess.PIPE
        assert proc.stdin.data == whole.encode("utf-8") and proc.stdin.closed
        assert "--" not in argv
    else:
        assert "stdin" not in kwargs
        assert argv[-2:] == ["--", whole]


def test_long_claude_instructions_move_to_a_private_file_only_on_windows(windows, tmp_path, monkeypatch):
    monkeypatch.setenv("YOUROS_HOME", str(tmp_path / "data"))
    assert ccp._system_prompt_args("short", "tab") == ["--append-system-prompt", "short"]
    flag, path = ccp._system_prompt_args(LONG, "tab")
    assert flag == "--append-system-prompt-file"
    assert Path(path).read_text(encoding="utf-8") == LONG
    if sys.platform != "win32":
        assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    old = Path(path).with_name("older.txt")
    old.write_text("x", encoding="utf-8")
    os.utime(old, (time.time() - 3 * 86400,) * 2)
    ccp._system_prompt_args(LONG, "tab")
    assert not old.exists() and Path(path).exists()
    monkeypatch.setattr(ccp, "is_windows", lambda: False)
    assert ccp._system_prompt_args(LONG, "tab") == ["--append-system-prompt", LONG]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "on_windows, prompt, by_stdin",
    [
        (True, "hi", True),
        (False, "hi", False),
        (False, LONG, True),
    ],
    ids=["win-short", "posix-short", "posix-long"],
)
async def test_gemini_chat_prompt_route(monkeypatch, on_windows, prompt, by_stdin):
    monkeypatch.setattr(cli_paths, "_is_windows", lambda: on_windows)
    monkeypatch.setattr(gcp, "_find_gemini_binary", lambda: "/bin/gemini")
    proc = FakeProc([{"type": "message", "role": "assistant", "content": "ok"}])
    calls = _capture_exec(monkeypatch, proc)
    assert await gcp.stream_chat([{"role": "user", "content": prompt}], AsyncMock()) == "ok"
    argv, kwargs = calls[0]
    whole = gcp._flatten_messages([{"role": "user", "content": prompt}], None)
    if by_stdin:
        # Gemini puts stdin in front of any -p text, so -p must not be there too.
        assert "-p" not in argv
        assert kwargs["stdin"] == asyncio.subprocess.PIPE
        assert proc.stdin.data == whole.encode("utf-8") and proc.stdin.closed
    else:
        assert "stdin" not in kwargs
        assert argv[1:3] == ["-p", whole]


@pytest.mark.asyncio
async def test_a_real_program_receives_a_long_prompt(tmp_path):
    script = "import sys; d=sys.stdin.buffer.read(); print(len(d), d.decode('utf-8')[:8])"
    proc = await asyncio.create_subprocess_exec(
        sys.executable, "-c", script, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE)
    big = LONG * 20
    chat_programs.send_prompt(proc, big)
    out = await asyncio.wait_for(proc.stdout.read(), 20)
    await proc.wait()
    assert out.decode().split()[0] == str(len(big.encode("utf-8")))


# --- ending programs -------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_stopping_a_chat_program_on_windows_ends_everything_it_started(windows, monkeypatch):
    proc = FakeProc()
    proc.returncode = None
    proc.terminate = MagicMock()
    ended = []

    async def end_tree(pid, **_kwargs):
        ended.append(pid)
        proc.returncode = 1
        return True

    monkeypatch.setattr(chat_programs, "kill_process_tree_async", end_tree)
    await chat_programs.stop(chat_programs.Worker(proc))
    assert ended == [4242]
    proc.terminate.assert_not_called()


def test_ending_a_program_now(windows, monkeypatch):
    ended = []
    monkeypatch.setattr(chat_programs, "kill_process_tree_sync", lambda pid: ended.append(pid) or True)
    proc = FakeProc()
    thread = chat_programs.kill_program(proc)
    thread.join(5)
    assert ended == [4242] and not proc.killed

    monkeypatch.setattr(chat_programs, "kill_process_tree_sync", lambda pid: False)
    chat_programs.kill_program(proc).join(5)
    assert proc.killed

    monkeypatch.setattr(chat_programs, "is_windows", lambda: False)
    other = FakeProc()
    assert chat_programs.kill_program(other) is None
    assert other.killed


# --- tool setup --------------------------------------------------------------------------------


def _add_tool(monkeypatch, entry, value=None):
    from routers import mcp_catalog

    monkeypatch.setattr(mcp_catalog, "_detect_existing_credential", lambda _e: None)
    run = MagicMock(return_value=SimpleNamespace(returncode=0, stdout="", stderr=""))
    monkeypatch.setattr(mcp_catalog.subprocess, "run", run)
    ok, message = mcp_catalog._run_mcp_add(entry, value)
    assert ok, message
    return run.call_args.args[0]


@pytest.fixture()
def windows_tools(windows):
    exe = windows.home / ".local" / "bin" / "claude.exe"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"MZ")
    node_dir = Path(windows.node).parent
    (node_dir / "npx.cmd").write_text("@echo off\r\n", encoding="utf-8")
    cli = node_dir / "node_modules" / "npm" / "bin" / "npx-cli.js"
    cli.parent.mkdir(parents=True)
    cli.write_text("", encoding="utf-8")
    return SimpleNamespace(claude=str(exe), node=windows.node, npx_cli=str(cli))


def test_adding_an_npm_tool_goes_through_cmd_on_windows(windows_tools, monkeypatch):
    entry = {"name": "GitHub", "slug": "github", "npm_package": "@modelcontextprotocol/server-github",
             "input_kind": "secret", "env_var": "TOKEN_NAME"}
    assert _add_tool(monkeypatch, entry, "abc") == [
        windows_tools.claude, "mcp", "add", "--transport", "stdio", "github", "-e", "TOKEN_NAME=abc",
        "--", "cmd", "/c", "npx", "-y", "@modelcontextprotocol/server-github",
    ]


def test_a_database_address_with_an_ampersand_skips_cmd(windows_tools, monkeypatch):
    # cmd would treat everything after & as a second command.
    entry = {"name": "Postgres", "slug": "postgres", "npm_package": "pg-tool", "input_kind": "url"}
    url = "postgres://host/db?sslmode=require&channel_binding=require"
    argv = _add_tool(monkeypatch, entry, url)
    assert argv[argv.index("--") + 1:] == [windows_tools.node, windows_tools.npx_cli, "-y", "pg-tool", url]


def test_adding_a_web_tool_is_unchanged_on_windows(windows_tools, monkeypatch):
    entry = {"name": "Vercel", "slug": "vercel", "npm_package": "x", "transport": "http",
             "http_url": "https://mcp.example.com"}
    assert _add_tool(monkeypatch, entry) == [
        windows_tools.claude, "mcp", "add", "--transport", "http", "vercel", "https://mcp.example.com",
    ]


def test_chat_tools_that_need_cmd_get_it_on_windows(windows, monkeypatch):
    entries = [
        {"name": "a", "allowed_in_chat": True, "command": "npx", "args": ["-y", "pkg"], "env": {"K": "v"}},
        {"name": "b", "allowed_in_chat": True, "config": {"command": "C:\\tools\\run.cmd"}},
        {"name": "c", "allowed_in_chat": True, "config": {"command": "cmd", "args": ["/c", "npx", "z"]}},
        {"name": "d", "allowed_in_chat": True, "command": "ostk", "args": ["kernel", "serve"]},
        {"name": "e", "allowed_in_chat": True, "url": "https://mcp.example.com"},
    ]
    monkeypatch.setattr(ccp.settings_store, "get", lambda *_a: entries)
    servers = json.loads(ccp._chat_mcp_config())["mcpServers"]
    assert servers == {
        "a": {"type": "stdio", "command": "cmd", "args": ["/c", "npx", "-y", "pkg"], "env": {"K": "v"}},
        "b": {"type": "stdio", "command": "cmd", "args": ["/c", "C:\\tools\\run.cmd"]},
        "c": {"command": "cmd", "args": ["/c", "npx", "z"]},
        "d": {"type": "stdio", "command": "ostk", "args": ["kernel", "serve"]},
        "e": {"type": "http", "url": "https://mcp.example.com"},
    }
    assert "command" in entries[1]["config"] and entries[1]["config"]["command"].endswith("run.cmd")

    monkeypatch.setattr(cli_paths, "_is_windows", lambda: False)
    unix = json.loads(ccp._chat_mcp_config())["mcpServers"]
    assert unix["a"]["command"] == "npx" and unix["b"] == {"command": "C:\\tools\\run.cmd"}


# --- scripts/mcp-quiet.mjs ------------------------------------------------------------------------

needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="Node.js is not installed")


def _quiet(*args, **kwargs):
    return subprocess.run(["node", str(MCP_QUIET), *args], capture_output=True, timeout=30, **kwargs)


@needs_node
def test_quiet_launcher_passes_everything_through():
    script = ("import sys; d=sys.stdin.buffer.read(); sys.stdout.buffer.write(d);"
              "sys.stderr.write('note'); sys.exit(7)")
    message = b'{"jsonrpc":"2.0"}\n' + "\u2192 caf\u00e9\r\n".encode("utf-8")
    done = _quiet(sys.executable, "-c", script, input=message)
    assert (done.returncode, done.stdout, done.stderr.replace(b"\r", b"")) == (7, message, b"note")


@needs_node
def test_quiet_launcher_reports_a_missing_program():
    done = _quiet("no-such-program-youros")
    assert done.returncode == 127
    assert done.stdout == b"" and b"no-such-program-youros" in done.stderr


@needs_node
@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no SIGTERM to forward")
def test_quiet_launcher_forwards_stop_requests():
    script = ("import signal,sys,time; signal.signal(signal.SIGTERM, lambda *_: sys.exit(5));"
              "print('up', flush=True); time.sleep(30)")
    proc = subprocess.Popen(["node", str(MCP_QUIET), sys.executable, "-c", script], stdout=subprocess.PIPE)
    try:
        assert proc.stdout.readline() == b"up\n"
        proc.send_signal(signal.SIGTERM)
        assert proc.wait(10) == 5
    finally:
        proc.kill()
        proc.stdout.close()


@needs_node
@pytest.mark.skipif(sys.platform == "win32", reason="uses a POSIX shell as the vanishing parent")
def test_quiet_launcher_ends_its_program_when_the_app_that_started_it_is_gone(tmp_path):
    from services.process_control import is_pid_alive

    pid_file = tmp_path / "pid"
    script = f"import os,time; open({str(pid_file)!r},'w').write(str(os.getpid())); time.sleep(60)"
    parent = subprocess.Popen([sys.executable, "-c", (
        "import subprocess,sys,time;"
        f"subprocess.Popen(['node', {str(MCP_QUIET)!r}, sys.executable, '-c', {script!r}]); time.sleep(60)")])
    try:
        deadline = time.monotonic() + 15
        while not (pid_file.exists() and pid_file.read_text()) and time.monotonic() < deadline:
            time.sleep(0.05)
        child = int(pid_file.read_text())
        parent.kill()
        parent.wait(5)
        while is_pid_alive(child) and time.monotonic() < deadline + 10:
            time.sleep(0.1)
        assert not is_pid_alive(child)
    finally:
        parent.kill()


def test_example_tool_file_works_on_every_system():
    servers = json.loads((REPO_ROOT / ".mcp.json.example").read_text(encoding="utf-8"))["mcpServers"]
    for server in servers.values():
        assert server["command"] == "node"
        assert server["args"][0] == "scripts/mcp-quiet.mjs"


# --- secrets when the system password store cannot be used -------------------------------------------

NO_STORE = [
    "ostk is not installed",
    "Error: secret-tool failed: program not found",
    "Error: secret-tool failed: No such file or directory (os error 2)",
    "secret-tool: The name org.freedesktop.secrets was not provided by any .service files\nfailed to store secret",
]


@pytest.fixture()
def secret_home(tmp_path, monkeypatch):
    monkeypatch.setenv("YOUROS_HOME", str(tmp_path / "data"))
    ostk_secrets._clear_cache()
    yield tmp_path / "data"
    ostk_secrets._clear_cache()


def _router_ostk(monkeypatch, **methods):
    fake = SimpleNamespace(secret_list=AsyncMock(return_value=[]), secret_set=AsyncMock(return_value="stored"))
    for name, value in methods.items():
        setattr(fake, name, value)
    monkeypatch.setattr("routers.secrets.ostk", fake)
    return fake


@pytest.mark.asyncio
@pytest.mark.parametrize("problem", NO_STORE)
async def test_secret_is_kept_in_a_private_file_when_there_is_no_store(client, secret_home, monkeypatch, problem):
    _router_ostk(monkeypatch, secret_set=AsyncMock(side_effect=OstkError(problem)))
    resp = await client.post("/api/secrets", json={"key": "MY_KEY", "value": "hush-hush"})
    body = resp.json()
    assert resp.status_code == 200
    assert (body["result"], body["key"], body["storage"]) == ("saved", "MY_KEY", "local_file")
    assert "not encrypted" in body["message"] and "hush-hush" not in resp.text
    path = secret_home / "secrets.json"
    assert json.loads(path.read_text(encoding="utf-8")) == {"MY_KEY": "hush-hush"}
    if sys.platform != "win32":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600


@pytest.mark.asyncio
@pytest.mark.parametrize("problem", [
    "keychain locked", "failed to store secret", "secret-tool failed: Permission denied",
    "ostk command timed out: ostk secret set MY_KEY --value hush-hush",
])
async def test_an_ordinary_failure_is_still_an_error(client, secret_home, monkeypatch, problem):
    _router_ostk(monkeypatch, secret_set=AsyncMock(side_effect=OstkError(problem)))
    resp = await client.post("/api/secrets", json={"key": "MY_KEY", "value": "hush-hush"})
    assert resp.status_code == 500
    assert "hush-hush" not in resp.text
    assert not (secret_home / "secrets.json").exists()


@pytest.mark.asyncio
async def test_kept_secrets_are_listed_used_and_deleted(client, secret_home, monkeypatch):
    _router_ostk(monkeypatch, secret_list=AsyncMock(return_value=[
        {"name": "ANTHROPIC_API_KEY", "available": False, "tag": "anthropic"}]))
    ostk_secrets.save_local_secret("ANTHROPIC_API_KEY", "hush-one")
    ostk_secrets.save_local_secret("OTHER", "hush-two")

    listed = await client.get("/api/secrets")
    assert "hush" not in listed.text
    assert listed.json()["secrets"] == [
        {"name": "ANTHROPIC_API_KEY", "available": True, "tag": "anthropic", "storage": "local_file"},
        {"name": "OTHER", "available": True, "tag": "", "storage": "local_file"},
    ]

    with patch("services.ostk.ostk", SimpleNamespace(secret_get=AsyncMock(return_value=""))):
        assert await ostk_secrets.get_anthropic_key() == "hush-one"

    assert (await client.delete("/api/secrets/ANTHROPIC_API_KEY")).status_code == 200
    assert (await client.delete("/api/secrets/ANTHROPIC_API_KEY")).status_code == 404
    assert json.loads((secret_home / "secrets.json").read_text(encoding="utf-8")) == {"OTHER": "hush-two"}


@pytest.mark.asyncio
async def test_key_status_says_where_a_kept_key_is(client, secret_home, monkeypatch):
    _router_ostk(monkeypatch)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    ostk_secrets.save_local_secret("ANTHROPIC_API_KEY", "hush")
    for name in ("detect_vertex_gemini", "detect_ostk_trust"):
        monkeypatch.setattr(provider_detection, name, AsyncMock(return_value={}))
    for name in ("is_claude_code_available", "is_gemini_cli_available"):
        monkeypatch.setattr(provider_detection, name, AsyncMock(return_value=False))
    body = (await client.get("/api/secrets/key-status")).json()
    assert body["anthropic"] is True and body["anthropic_source"] == "local_file"


@pytest.mark.asyncio
async def test_yourOS_does_not_pretend_to_delete_from_the_system_store(client, secret_home, monkeypatch):
    _router_ostk(monkeypatch, secret_list=AsyncMock(return_value=[
        {"name": "KEPT", "available": True, "tag": ""}]))
    assert (await client.delete("/api/secrets/KEPT")).status_code == 409


@pytest.mark.asyncio
async def test_saving_to_the_system_store_removes_the_file_copy(client, secret_home, monkeypatch):
    _router_ostk(monkeypatch)
    ostk_secrets.save_local_secret("MY_KEY", "old")
    resp = await client.post("/api/secrets", json={"key": "MY_KEY", "value": "new"})
    assert resp.json()["storage"] == "keychain"
    assert ostk_secrets.get_local_secret("MY_KEY") == ""


@pytest.mark.asyncio
async def test_a_damaged_secrets_file_is_never_overwritten(client, secret_home, monkeypatch):
    _router_ostk(monkeypatch, secret_set=AsyncMock(side_effect=OstkError("ostk is not installed")))
    secret_home.mkdir(parents=True, exist_ok=True)
    (secret_home / "secrets.json").write_text("{broken", encoding="utf-8")
    resp = await client.post("/api/secrets", json={"key": "MY_KEY", "value": "hush"})
    assert resp.status_code == 500 and "hush" not in resp.text
    assert (secret_home / "secrets.json").read_text(encoding="utf-8") == "{broken"
    assert ostk_secrets.local_secret_names() == []


# --- updating ostk -----------------------------------------------------------------------------------


def _zip(files: dict[str, bytes]) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        for name, data in files.items():
            archive.writestr(name, data)
    return out.getvalue()


def _tgz(files: dict[str, bytes]) -> bytes:
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as archive:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    return out.getvalue()


class FakeGitHub:
    """Stands in for httpx.AsyncClient. ``checksum`` None means there is no such file."""

    def __init__(self, archive: bytes, checksum: str | None, checksum_status: int | None = None) -> None:
        self.archive = archive
        self.checksum = checksum
        self.checksum_status = checksum_status or (200 if checksum is not None else 404)
        self.downloaded: list[str] = []

    def __call__(self, **_kwargs):
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        return False

    async def get(self, url, **_kwargs):
        if url.endswith(".sha256"):
            return SimpleNamespace(status_code=self.checksum_status, text=self.checksum or "")
        return SimpleNamespace(status_code=200, json=lambda: {"tag_name": "v9.9.9"})

    def stream(self, _method, url, **_kwargs):
        self.downloaded.append(url.rsplit("/", 1)[1])
        archive = self.archive

        class Response:
            status_code = 200

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_exc):
                return False

            async def aiter_bytes(self, _size):
                yield archive

        return Response()


@pytest.fixture()
def updating(tmp_path, monkeypatch):
    """Run the updater against a pretend home and a pretend release."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setattr(upgrade_check, "PROJECT_ROOT", tmp_path)

    async def run(github, system="Windows", machine="AMD64"):
        monkeypatch.setattr("platform.system", lambda: system)
        monkeypatch.setattr("platform.machine", lambda: machine)
        monkeypatch.setattr(upgrade_check, "is_windows", lambda: system == "Windows")
        monkeypatch.setattr(upgrade_check.httpx, "AsyncClient", github)
        return await upgrade_check._upgrade_ostk()

    return SimpleNamespace(run=run, bin=home / ".local" / "bin", project=tmp_path)


def _sum(data: bytes, name: str = "ostk.zip") -> str:
    return f"{hashlib.sha256(data).hexdigest()} *{name}\n"


@pytest.mark.asyncio
@pytest.mark.parametrize("machine", ["AMD64", "ARM64"])
async def test_windows_update_installs_the_exe(updating, machine):
    archive = _zip({"ostk.exe": b"new", "../../evil.exe": b"bad", "README": b"x"})
    github = FakeGitHub(archive, _sum(archive))
    assert await updating.run(github, machine=machine) == "ostk updated to 9.9.9 successfully."
    assert github.downloaded == ["ostk-9.9.9-x86_64-pc-windows-msvc.zip"]
    assert {p.name: p.read_bytes() for p in updating.bin.iterdir()} == {"ostk.exe": b"new"}
    assert not list(updating.project.rglob("evil.exe"))


@pytest.mark.asyncio
@pytest.mark.parametrize("system, machine, expected", [
    ("Darwin", "arm64", "ostk-9.9.9-aarch64-apple-darwin.tar.gz"),
    ("Linux", "x86_64", "ostk-9.9.9-x86_64-unknown-linux-musl.tar.gz"),
])
async def test_mac_and_linux_updates_still_work(updating, system, machine, expected):
    archive = _tgz({"ostk": b"new"})
    github = FakeGitHub(archive, _sum(archive, "dist/x.tar.gz"))
    assert (await updating.run(github, system, machine)).startswith("ostk updated")
    assert github.downloaded == [expected]
    installed = updating.bin / "ostk"
    assert installed.read_bytes() == b"new"
    if sys.platform != "win32":
        assert os.access(installed, os.X_OK)
    assert [p.name for p in updating.bin.iterdir()] == ["ostk"]


@pytest.mark.asyncio
@pytest.mark.parametrize("checksum, status", [("0" * 64 + " *x", None), ("not a checksum", None), ("", 500)])
async def test_a_download_that_cannot_be_checked_is_refused(updating, checksum, status):
    updating.bin.mkdir(parents=True)
    (updating.bin / "ostk.exe").write_bytes(b"old")
    message = await updating.run(FakeGitHub(_zip({"ostk.exe": b"new"}), checksum, status))
    assert message.startswith("Error updating ostk")
    assert {p.name: p.read_bytes() for p in updating.bin.iterdir()} == {"ostk.exe": b"old"}


@pytest.mark.asyncio
async def test_an_update_without_a_published_checksum_still_installs(updating):
    assert (await updating.run(FakeGitHub(_zip({"ostk.exe": b"new"}), None))).startswith("ostk updated")


@pytest.mark.asyncio
@pytest.mark.parametrize("archive", [_zip({"other.exe": b"x"}), b"not a zip"])
async def test_a_bad_archive_changes_nothing(updating, archive):
    message = await updating.run(FakeGitHub(archive, _sum(archive)))
    assert message.startswith("Error updating ostk")
    assert not updating.bin.exists() or list(updating.bin.iterdir()) == []


@pytest.mark.asyncio
async def test_a_running_exe_is_moved_aside(updating, monkeypatch):
    updating.bin.mkdir(parents=True)
    dest = updating.bin / "ostk.exe"
    dest.write_bytes(b"old")
    real = os.replace

    def locked(src, dst):
        # Windows will not write over a running program but does let it be renamed.
        if Path(dst) == dest and dest.exists():
            raise PermissionError(5, "Access is denied")
        real(src, dst)

    monkeypatch.setattr(os, "replace", locked)
    archive = _zip({"ostk.exe": b"new"})
    assert (await updating.run(FakeGitHub(archive, _sum(archive)))).startswith("ostk updated")
    assert dest.read_bytes() == b"new"
    assert (updating.bin / "ostk.exe.old").read_bytes() == b"old"

    monkeypatch.setattr(os, "replace", real)
    assert (await updating.run(FakeGitHub(archive, _sum(archive)))).startswith("ostk updated")
    assert [p.name for p in updating.bin.iterdir()] == ["ostk.exe"]


def test_old_exe_comes_back_if_the_new_one_cannot_be_placed(tmp_path, monkeypatch):
    dest, staged = tmp_path / "ostk.exe", tmp_path / "staged.exe"
    dest.write_bytes(b"old")
    staged.write_bytes(b"new")
    real = os.replace

    def fail(src, dst):
        if Path(src) == staged:
            raise PermissionError(5, "Access is denied")
        real(src, dst)

    monkeypatch.setattr(os, "replace", fail)
    monkeypatch.setattr(upgrade_check, "is_windows", lambda: True)
    with pytest.raises(PermissionError):
        upgrade_check._place_binary(staged, dest)
    assert dest.read_bytes() == b"old"


def test_windows_stops_the_old_daemon_only_if_it_is_really_ostk(tmp_path, monkeypatch):
    (tmp_path / ".ostk").mkdir(exist_ok=True)
    (tmp_path / ".ostk" / "anchor.pid").write_text(
        json.dumps({"pid": 777, "ostk_version": "1.0.0"}), encoding="utf-8")
    ended = []
    monkeypatch.setattr(upgrade_check, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(upgrade_check, "is_windows", lambda: True)
    monkeypatch.setattr(upgrade_check, "kill_process_tree_sync", lambda pid: ended.append(pid) or True)
    monkeypatch.setattr(upgrade_check, "find_pids_matching", lambda _text: [1, 2])
    upgrade_check._restart_stale_daemon("2.0.0")
    assert ended == []
    monkeypatch.setattr(upgrade_check, "find_pids_matching", lambda _text: [1, 777])
    upgrade_check._restart_stale_daemon("2.0.0")
    assert ended == [777]


@pytest.fixture(autouse=True)
def mac_approval(monkeypatch):
    monkeypatch.setattr("services.native_approval.platform", "darwin")
    monkeypatch.setattr("services.native_approval._active_console", lambda: True)
    monkeypatch.setattr("services.native_approval._authenticate", lambda reason: True)
