"""TDD unit tests for cross-platform Windows native support core helpers."""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import threading
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest


def test_run_server_loop_factory_returns_proactor_for_win32():
    import run_server

    factory = run_server.build_loop_factory(platform_name="win32")
    assert callable(factory)
    assert run_server.build_loop_factory(platform_name="darwin") is None
    assert run_server.build_loop_factory(platform_name="linux") is None


def test_main_faulthandler_skips_when_sigusr1_missing():
    import main as api_main

    with patch.object(api_main._signal, "SIGUSR1", None, create=True):
        assert api_main._register_optional_stack_dump_signal() is False


def test_atomic_write_json_works_without_os_fchmod_and_retries_permission_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from services import atomic_io

    monkeypatch.delattr(os, "fchmod", raising=False)
    real_replace = os.replace
    attempts = {"count": 0}

    def flaky_replace(src, dst):
        attempts["count"] += 1
        if attempts["count"] < 3:
            raise PermissionError(5, "Access is denied")
        return real_replace(src, dst)

    monkeypatch.setattr(atomic_io, "_is_windows", lambda: True)
    monkeypatch.setattr(os, "replace", flaky_replace)

    target = tmp_path / "settings.json"
    atomic_io.atomic_write_json(target, {"ok": True}, mode=atomic_io.SECRET_FILE_MODE)
    assert target.exists()
    assert attempts["count"] == 3


def test_exclusive_file_lock_serializes_threads(tmp_path: Path):
    from services.atomic_io import exclusive_file_lock

    lock_file = tmp_path / "ledger.lock"
    events: list[str] = []

    def worker(label: str):
        with exclusive_file_lock(lock_file):
            events.append(f"enter:{label}")
            events.append(f"exit:{label}")

    t1 = threading.Thread(target=worker, args=("a",))
    t2 = threading.Thread(target=worker, args=("b",))
    t1.start()
    t2.start()
    t1.join(timeout=5)
    t2.join(timeout=5)
    assert events in (
        ["enter:a", "exit:a", "enter:b", "exit:b"],
        ["enter:b", "exit:b", "enter:a", "exit:a"],
    )


def test_secret_files_windows_ntfs_acl_runs_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from services import secret_files

    calls: list[list[str]] = []

    def fake_run(cmd, **kwargs):
        calls.append(list(cmd))
        res = MagicMock()
        res.returncode = 0
        res.stdout = "USER INFORMATION\n----------------\nUser Name   SID\n==========  =============\npc\\alex     S-1-5-21-100-200-300-1001\n"
        return res

    monkeypatch.setattr(secret_files, "_is_windows", lambda: True)
    monkeypatch.setattr(subprocess, "run", fake_run)

    secret = tmp_path / "settings.json"
    secret.write_text("{}", encoding="utf-8")

    changed_first = secret_files.tighten_secret_file_modes(tmp_path)
    assert any("icacls" in str(c[0]).lower() for c in calls)
    assert len(changed_first) >= 1

    calls.clear()
    changed_second = secret_files.tighten_secret_file_modes(tmp_path)
    assert calls == []
    assert changed_second == []


def test_process_control_liveness_and_detached_kwargs():
    from services import process_control

    assert process_control.is_pid_alive(os.getpid()) is True
    assert process_control.is_pid_alive(999_999_991) is False
    assert process_control.is_pid_alive(-5) is False
    assert process_control.is_pid_alive(None) is False

    win_kw = process_control.detached_subprocess_kwargs(platform_name="win32")
    assert "creationflags" in win_kw
    assert "start_new_session" not in win_kw

    unix_kw = process_control.detached_subprocess_kwargs(platform_name="darwin")
    assert unix_kw == {"start_new_session": True}


def test_platform_helpers_dir_link_and_windows_clipboard_notify(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from services import platform_helpers

    target = tmp_path / "real_needles"
    target.mkdir()
    (target / "issues.jsonl").write_text('{"id":"1"}\n', encoding="utf-8")
    link = tmp_path / "linked_needles"

    assert platform_helpers.create_dir_link(target, link) is True
    assert platform_helpers.is_dir_link(link) is True
    assert (link / "issues.jsonl").is_file()

    monkeypatch.setattr(platform_helpers, "current_platform", lambda: "windows")
    assert platform_helpers.is_windows() is True

    captured_cmds: list[list[str]] = []

    def fake_stdin(cmd, text):
        captured_cmds.append(cmd)
        return True

    def fake_run(cmd):
        captured_cmds.append(cmd)
        return True

    monkeypatch.setattr(platform_helpers, "_run_with_stdin", fake_stdin)
    monkeypatch.setattr(platform_helpers, "_run", fake_run)
    assert platform_helpers.clipboard_copy("hello → world") is True
    assert platform_helpers.notify("yourOS", "Task complete") is True
    assert len(captured_cmds) == 2


def test_youros_paths_claude_slug_codec_and_os_absolute(tmp_path: Path):
    from services.youros_paths import (
        decode_claude_project_slug,
        encode_claude_project_slug,
        is_os_absolute_path,
    )

    assert encode_claude_project_slug("C:\\Users\\alice\\my-app") == "C--Users-alice-my-app"
    assert encode_claude_project_slug("/Users/alice/my-app") == "-Users-alice-my-app"

    assert is_os_absolute_path("C:\\Users\\alice\\spec.md") is True
    assert is_os_absolute_path("d:/work/repo/spec.md") is True
    assert is_os_absolute_path("\\\\server\\share\\spec.md") is True
    assert is_os_absolute_path("~/specs/a.md") is True
    assert is_os_absolute_path("~\\specs\\a.md") is True
    assert is_os_absolute_path("/Users/alice/a.md") is True
    assert is_os_absolute_path("relative/spec.md") is False

    real_proj = tmp_path / "my-hyphen-app"
    real_proj.mkdir()
    encoded = encode_claude_project_slug(real_proj)
    assert decode_claude_project_slug(encoded) == real_proj.resolve()


def test_cli_paths_windows_extension_priority_and_npm_cmd_unwrapping(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from services import cli_paths

    npm_dir = tmp_path / "npm"
    npm_dir.mkdir()
    # Extensionless POSIX shell script that npm creates alongside .cmd on Windows
    (npm_dir / "gemini").write_text("#!/bin/sh\necho bad\n", encoding="utf-8")
    js_entry = npm_dir / "node_modules" / "@google" / "gemini-cli" / "dist" / "index.js"
    js_entry.parent.mkdir(parents=True)
    js_entry.write_text("console.log('ok');\n", encoding="utf-8")
    cmd_file = npm_dir / "gemini.cmd"
    cmd_file.write_text(
        '@ECHO off\r\n"%~dp0\\node.exe" "%~dp0\\node_modules\\@google\\gemini-cli\\dist\\index.js" %*\r\n',
        encoding="utf-8",
    )
    node_exe = npm_dir / "node.exe"
    node_exe.write_bytes(b"MZfake")

    monkeypatch.setattr(cli_paths, "_is_windows", lambda: True)
    monkeypatch.setattr(cli_paths.shutil, "which", lambda _name: None)

    resolved = cli_paths.resolve_cli_binary("gemini", extra_dirs=[npm_dir])
    assert resolved == str(cmd_file)

    argv = cli_paths.prepare_subprocess_argv(
        [resolved, "-p", "multiline\nprompt & %TEMP%"],
        extra_dirs=[npm_dir],
    )
    assert argv == [
        str(node_exe),
        str(js_entry),
        "-p",
        "multiline\nprompt & %TEMP%",
    ]
