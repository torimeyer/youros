"""Tests for engine lifecycle helpers, menu-bar summary router, and Finder-safe CLI env coverage."""

from __future__ import annotations

import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient


@pytest.fixture()
def macos_lifecycle(monkeypatch: pytest.MonkeyPatch):
    """Force macOS launchd branch so parity tests pass on macOS, Linux, and Windows CI."""
    from services import engine_lifecycle

    monkeypatch.setattr(engine_lifecycle, "_is_windows", lambda: False)
    monkeypatch.setattr(engine_lifecycle, "_is_linux", lambda: False)


# ---------------------------------------------------------------------------
# 1. Engine lifecycle service tests
# ---------------------------------------------------------------------------


def test_stop_engine_commands_unload_watchdog_before_backend(macos_lifecycle):
    from services.engine_lifecycle import (
        BACKEND_LAUNCHD_LABEL,
        DEV_BACKEND_LAUNCHD_LABEL,
        DEV_WATCHDOG_LAUNCHD_LABEL,
        WATCHDOG_LAUNCHD_LABEL,
        build_stop_engine_commands,
    )

    assert BACKEND_LAUNCHD_LABEL == "com.youros.backend"
    assert WATCHDOG_LAUNCHD_LABEL == "com.youros.watchdog"
    assert DEV_BACKEND_LAUNCHD_LABEL == "com.youros.dev.backend"
    assert DEV_WATCHDOG_LAUNCHD_LABEL == "com.youros.dev.watchdog"

    cmds = build_stop_engine_commands(uid=501)
    assert cmds == [
        ["launchctl", "disable", "gui/501/com.youros.watchdog"],
        ["launchctl", "bootout", "gui/501/com.youros.watchdog"],
        ["launchctl", "disable", "gui/501/com.youros.backend"],
        ["launchctl", "bootout", "gui/501/com.youros.backend"],
    ]

    dev_cmds = build_stop_engine_commands(
        uid=501,
        backend_label=DEV_BACKEND_LAUNCHD_LABEL,
        watchdog_label=DEV_WATCHDOG_LAUNCHD_LABEL,
    )
    assert dev_cmds == [
        ["launchctl", "disable", "gui/501/com.youros.dev.watchdog"],
        ["launchctl", "bootout", "gui/501/com.youros.dev.watchdog"],
        ["launchctl", "disable", "gui/501/com.youros.dev.backend"],
        ["launchctl", "bootout", "gui/501/com.youros.dev.backend"],
    ]


def test_start_engine_commands_enable_without_destructive_kill(macos_lifecycle):
    from services.engine_lifecycle import (
        DEV_BACKEND_LAUNCHD_LABEL,
        DEV_WATCHDOG_LAUNCHD_LABEL,
        build_start_engine_commands,
    )

    # With plist paths: enable + bootstrap (never kickstart -k)
    bootstrap_cmds = build_start_engine_commands(
        uid=501,
        backend_plist_path="/Users/demo/Library/LaunchAgents/com.youros.backend.plist",
        watchdog_plist_path="/Users/demo/Library/LaunchAgents/com.youros.watchdog.plist",
    )
    assert bootstrap_cmds == [
        ["launchctl", "enable", "gui/501/com.youros.backend"],
        [
            "launchctl",
            "bootstrap",
            "gui/501",
            "/Users/demo/Library/LaunchAgents/com.youros.backend.plist",
        ],
        ["launchctl", "enable", "gui/501/com.youros.watchdog"],
        [
            "launchctl",
            "bootstrap",
            "gui/501",
            "/Users/demo/Library/LaunchAgents/com.youros.watchdog.plist",
        ],
    ]
    for cmd in bootstrap_cmds:
        assert "-k" not in cmd

    # Without plist paths: enable + kickstart WITHOUT -k
    kickstart_cmds = build_start_engine_commands(
        uid=501,
        backend_label=DEV_BACKEND_LAUNCHD_LABEL,
        watchdog_label=DEV_WATCHDOG_LAUNCHD_LABEL,
    )
    assert kickstart_cmds == [
        ["launchctl", "enable", "gui/501/com.youros.dev.backend"],
        ["launchctl", "kickstart", "gui/501/com.youros.dev.backend"],
        ["launchctl", "enable", "gui/501/com.youros.dev.watchdog"],
        ["launchctl", "kickstart", "gui/501/com.youros.dev.watchdog"],
    ]
    for cmd in kickstart_cmds:
        assert "-k" not in cmd

    # Backend-only start when include_watchdog=False
    backend_only = build_start_engine_commands(uid=501, include_watchdog=False)
    assert backend_only == [
        ["launchctl", "enable", "gui/501/com.youros.backend"],
        ["launchctl", "kickstart", "gui/501/com.youros.backend"],
    ]


def test_validate_profile_labels_blocks_dev_profile_from_production_labels():
    from services.engine_lifecycle import (
        BACKEND_LAUNCHD_LABEL,
        DEV_BACKEND_LAUNCHD_LABEL,
        DEV_WATCHDOG_LAUNCHD_LABEL,
        WATCHDOG_LAUNCHD_LABEL,
        validate_profile_labels,
    )

    # Valid release and dev combinations succeed
    validate_profile_labels(
        is_dev_profile=False,
        backend_label=BACKEND_LAUNCHD_LABEL,
        watchdog_label=WATCHDOG_LAUNCHD_LABEL,
    )
    validate_profile_labels(
        is_dev_profile=True,
        backend_label=DEV_BACKEND_LAUNCHD_LABEL,
        watchdog_label=DEV_WATCHDOG_LAUNCHD_LABEL,
    )

    # Dev profile targeting either production label raises ValueError
    with pytest.raises(ValueError, match="com.youros.backend"):
        validate_profile_labels(
            is_dev_profile=True,
            backend_label=BACKEND_LAUNCHD_LABEL,
            watchdog_label=DEV_WATCHDOG_LAUNCHD_LABEL,
        )
    with pytest.raises(ValueError, match="com.youros.watchdog"):
        validate_profile_labels(
            is_dev_profile=True,
            backend_label=DEV_BACKEND_LAUNCHD_LABEL,
            watchdog_label=WATCHDOG_LAUNCHD_LABEL,
        )


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX flock and 0600 file mode test")
def test_lifecycle_operation_lock_enforces_0600_and_flock_exclusion(tmp_path: Path):
    import fcntl
    import stat

    from services.engine_lifecycle import lifecycle_operation_lock

    lock_dir = tmp_path / "app_support"
    with lifecycle_operation_lock(lock_dir) as lock_path:
        assert lock_path == lock_dir / "lifecycle.lock"
        assert lock_path.is_file()
        assert stat.S_IMODE(lock_path.stat().st_mode) == 0o600

        probe_fd = os.open(str(lock_path), os.O_RDWR)
        try:
            with pytest.raises(BlockingIOError):
                fcntl.flock(probe_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        finally:
            os.close(probe_fd)

    # Lock is released cleanly on context exit
    probe_fd = os.open(str(lock_dir / "lifecycle.lock"), os.O_RDWR)
    try:
        fcntl.flock(probe_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.flock(probe_fd, fcntl.LOCK_UN)
    finally:
        os.close(probe_fd)


def test_restart_engine_commands_kickstart_backend_and_watchdog(macos_lifecycle):
    from services.engine_lifecycle import build_restart_engine_commands

    cmds = build_restart_engine_commands(uid=501)
    assert cmds == [
        ["launchctl", "kickstart", "-k", "gui/501/com.youros.backend"],
        ["launchctl", "kickstart", "-k", "gui/501/com.youros.watchdog"],
    ]


def test_check_safe_to_restart_or_stop_warnings():
    from services.engine_lifecycle import check_safe_to_restart_or_stop

    idle = check_safe_to_restart_or_stop(0, 0)
    assert idle == {
        "safe": True,
        "requires_confirmation": False,
        "running_agents": 0,
        "pending_approvals": 0,
        "warning": None,
    }

    with_agents = check_safe_to_restart_or_stop(2, 0)
    assert with_agents["safe"] is False
    assert with_agents["requires_confirmation"] is True
    assert with_agents["running_agents"] == 2
    assert with_agents["pending_approvals"] == 0
    assert with_agents["warning"] is not None
    assert "2 agents" in with_agents["warning"]

    with_approval = check_safe_to_restart_or_stop(0, 1)
    assert with_approval["safe"] is False
    assert with_approval["requires_confirmation"] is True
    assert with_approval["warning"] is not None
    assert "1 approval" in with_approval["warning"]

    with_both = check_safe_to_restart_or_stop(1, 3)
    assert with_both["safe"] is False
    assert with_both["requires_confirmation"] is True
    assert with_both["warning"] is not None
    assert "1 agent" in with_both["warning"]
    assert "3 approvals" in with_both["warning"]


def test_execute_stop_engine_refuses_without_force_when_busy(macos_lifecycle):
    from services.engine_lifecycle import execute_stop_engine

    called: list[list[str]] = []

    def fake_runner(cmd: list[str]):
        called.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    res_agents = execute_stop_engine(
        running_agents=2,
        pending_approvals=0,
        force=False,
        uid=501,
        runner=fake_runner,
    )
    assert res_agents["status"] == "confirmation_required"
    assert res_agents["executed"] is False
    assert res_agents["requires_confirmation"] is True
    assert res_agents["warning"] is not None
    assert called == []

    res_approvals = execute_stop_engine(
        running_agents=0,
        pending_approvals=1,
        force=False,
        uid=501,
        runner=fake_runner,
    )
    assert res_approvals["status"] == "confirmation_required"
    assert res_approvals["executed"] is False
    assert called == []


def test_execute_stop_engine_runs_watchdog_then_backend_when_idle_or_forced(macos_lifecycle):
    from services.engine_lifecycle import execute_stop_engine

    called: list[list[str]] = []

    def fake_runner(cmd: list[str]):
        called.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    idle_res = execute_stop_engine(
        running_agents=0,
        pending_approvals=0,
        uid=501,
        runner=fake_runner,
    )
    assert idle_res["status"] == "stopped"
    assert idle_res["ok"] is True
    assert idle_res["executed"] is True
    assert called == [
        ["launchctl", "disable", "gui/501/com.youros.watchdog"],
        ["launchctl", "bootout", "gui/501/com.youros.watchdog"],
        ["launchctl", "disable", "gui/501/com.youros.backend"],
        ["launchctl", "bootout", "gui/501/com.youros.backend"],
    ]

    called.clear()
    forced_res = execute_stop_engine(
        running_agents=3,
        pending_approvals=1,
        force=True,
        uid=501,
        runner=fake_runner,
    )
    assert forced_res["status"] == "stopped"
    assert forced_res["executed"] is True
    assert len(called) == 4
    assert called[0][-1].endswith("com.youros.watchdog")
    assert called[1][-1].endswith("com.youros.watchdog")
    assert called[2][-1].endswith("com.youros.backend")
    assert called[3][-1].endswith("com.youros.backend")


def test_execute_stop_and_restart_dry_run_never_invokes_runner(macos_lifecycle):
    from services.engine_lifecycle import execute_restart_engine, execute_stop_engine

    called: list[list[str]] = []

    def fake_runner(cmd: list[str]):
        called.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    stop_dry = execute_stop_engine(dry_run=True, uid=501, runner=fake_runner)
    assert stop_dry["status"] == "dry_run"
    assert stop_dry["executed"] is False
    assert stop_dry["commands"] == [
        ["launchctl", "disable", "gui/501/com.youros.watchdog"],
        ["launchctl", "bootout", "gui/501/com.youros.watchdog"],
        ["launchctl", "disable", "gui/501/com.youros.backend"],
        ["launchctl", "bootout", "gui/501/com.youros.backend"],
    ]
    assert called == []

    restart_dry = execute_restart_engine(dry_run=True, uid=501, runner=fake_runner)
    assert restart_dry["status"] == "dry_run"
    assert restart_dry["executed"] is False
    assert restart_dry["commands"][0] == [
        "launchctl",
        "kickstart",
        "-k",
        "gui/501/com.youros.backend",
    ]
    assert called == []


def test_execute_restart_engine_gates_and_runs_kickstart(macos_lifecycle):
    from services.engine_lifecycle import execute_restart_engine

    called: list[list[str]] = []

    def fake_runner(cmd: list[str]):
        called.append(cmd)
        # Simulate watchdog not loaded while backend succeeds.
        if cmd[-1].endswith("com.youros.watchdog"):
            return subprocess.CompletedProcess(cmd, 113, stdout="", stderr="Could not find service")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    blocked = execute_restart_engine(
        running_agents=1,
        pending_approvals=0,
        force=False,
        uid=501,
        runner=fake_runner,
    )
    assert blocked["status"] == "confirmation_required"
    assert blocked["executed"] is False
    assert called == []

    ok = execute_restart_engine(
        running_agents=1,
        pending_approvals=1,
        force=True,
        uid=501,
        runner=fake_runner,
    )
    assert ok["status"] == "restarted"
    assert ok["ok"] is True
    assert ok["executed"] is True
    assert called == [
        ["launchctl", "kickstart", "-k", "gui/501/com.youros.backend"],
        ["launchctl", "kickstart", "-k", "gui/501/com.youros.watchdog"],
    ]


# ---------------------------------------------------------------------------
# 2. Menu-bar summary and lifecycle-check router tests
# ---------------------------------------------------------------------------


def _make_menubar_client() -> TestClient:
    from routers.menubar import router as menubar_router

    app = FastAPI()
    app.include_router(menubar_router, prefix="/api")
    return TestClient(app)


def test_menubar_summary_idle_state():
    import routers.menubar as mb

    client = _make_menubar_client()
    with (
        patch.object(mb, "_count_running_agents", return_value=0),
        patch.object(mb, "_count_pending_approvals", return_value=0),
        patch.object(mb, "_count_tasks_completed_today", new_callable=AsyncMock, return_value=0),
    ):
        resp = client.get("/api/menubar/summary")

    assert resp.status_code == 200
    data = resp.json()
    assert data["engine_status"] == "running"
    assert data["running_agents"] == 0
    assert data["pending_approvals"] == 0
    assert data["tasks_completed_today"] == 0
    assert data["badge_count"] == 0
    assert data["badge_kind"] == "idle"
    assert data["summary_line"] == "All quiet"
    parsed_ts = datetime.fromisoformat(data["checked_at"])
    assert parsed_ts.tzinfo is not None


def test_menubar_summary_running_agents_state():
    import routers.menubar as mb

    client = _make_menubar_client()
    with (
        patch.object(mb, "_count_running_agents", return_value=3),
        patch.object(mb, "_count_pending_approvals", return_value=0),
        patch.object(mb, "_count_tasks_completed_today", new_callable=AsyncMock, return_value=4),
    ):
        resp = client.get("/api/menubar/summary")

    assert resp.status_code == 200
    data = resp.json()
    assert data["running_agents"] == 3
    assert data["pending_approvals"] == 0
    assert data["tasks_completed_today"] == 4
    assert data["badge_count"] == 3
    assert data["badge_kind"] == "running"
    assert data["summary_line"] == "3 agents running"


def test_menubar_summary_pending_approvals_prioritized_in_badge():
    import routers.menubar as mb

    client = _make_menubar_client()
    with (
        patch.object(mb, "_count_running_agents", return_value=3),
        patch.object(mb, "_count_pending_approvals", return_value=1),
        patch.object(mb, "_count_tasks_completed_today", new_callable=AsyncMock, return_value=2),
    ):
        resp = client.get("/api/menubar/summary")

    assert resp.status_code == 200
    data = resp.json()
    assert data["running_agents"] == 3
    assert data["pending_approvals"] == 1
    assert data["badge_count"] == 1
    assert data["badge_kind"] == "approval"
    assert data["summary_line"] == "3 agents running, 1 approval waiting"


def test_menubar_summary_counts_live_notifications_and_tool_approvals():
    import routers.menubar as mb
    from services import tool_approvals
    from services.notifications import Notification, notifications_service

    tool_approvals._reset_for_tests()
    try:
        tool_approvals.request_approval("run_command", {"command": "rm -rf /tmp/demo"})
        fake_notifs = [
            Notification(
                id="n1",
                type="approval_needed",
                title="Approve budget",
                body="Agent needs approval",
                read=False,
                created_at=datetime.now(timezone.utc).isoformat(),
            ),
            Notification(
                id="n2",
                type="info",
                title="FYI",
                body="Not an approval",
                read=False,
                created_at=datetime.now(timezone.utc).isoformat(),
            ),
        ]
        with patch.object(notifications_service, "list_unread", return_value=fake_notifs):
            assert mb._count_pending_approvals() == 2
    finally:
        tool_approvals._reset_for_tests()


def test_menubar_summary_falls_back_gracefully_when_sources_raise():
    import routers.menubar as mb
    from services import tool_approvals
    from services.notifications import notifications_service
    from services.ostk import ostk

    client = _make_menubar_client()
    with (
        patch("routers.agents._load_deleted_agents", side_effect=RuntimeError("agent store down")),
        patch.object(notifications_service, "list_unread", side_effect=OSError("disk error")),
        patch.object(tool_approvals, "_pending", None),
        patch.object(ostk, "list_tasks", new_callable=AsyncMock, side_effect=RuntimeError("ostk down")),
    ):
        resp = client.get("/api/menubar/summary")

    assert resp.status_code == 200
    data = resp.json()
    assert data["engine_status"] == "running"
    assert data["running_agents"] == 0
    assert data["pending_approvals"] == 0
    assert data["tasks_completed_today"] == 0
    assert data["badge_count"] == 0
    assert data["badge_kind"] == "idle"
    assert data["summary_line"] == "All quiet"


def test_menubar_lifecycle_check_uses_live_counts():
    import routers.menubar as mb

    client = _make_menubar_client()
    with (
        patch.object(mb, "_count_running_agents", return_value=2),
        patch.object(mb, "_count_pending_approvals", return_value=1),
    ):
        resp = client.get("/api/menubar/lifecycle-check")

    assert resp.status_code == 200
    data = resp.json()
    assert data["safe"] is False
    assert data["requires_confirmation"] is True
    assert data["running_agents"] == 2
    assert data["pending_approvals"] == 1
    assert data["warning"] is not None


# ---------------------------------------------------------------------------
# 3. Full augmented_subprocess_env coverage under stripped Finder PATH
# ---------------------------------------------------------------------------

_FINDER_PATH = "/usr/bin:/bin:/usr/sbin:/sbin"


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX/macOS Homebrew PATH augmentation")
def test_claude_code_provider_env_augments_finder_path_and_strips_auth(monkeypatch):
    from services.claude_code_provider import _build_subprocess_env

    monkeypatch.setenv("PATH", _FINDER_PATH)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-secret")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "tok-secret")
    monkeypatch.setenv("CLAUDE_API_KEY", "claude-secret")

    env = _build_subprocess_env()
    path_entries = env["PATH"].split(os.pathsep)
    assert "/opt/homebrew/bin" in path_entries
    assert "/usr/local/bin" in path_entries
    assert "ANTHROPIC_API_KEY" not in env
    assert "ANTHROPIC_AUTH_TOKEN" not in env
    assert "CLAUDE_API_KEY" not in env


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX/macOS Homebrew PATH augmentation")
@pytest.mark.asyncio
async def test_claude_invoke_skill_env_augments_finder_path_and_strips_auth(monkeypatch):
    from services.claude_code_provider import ClaudeCodeRuntimeProvider

    monkeypatch.setenv("PATH", _FINDER_PATH)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-secret")
    monkeypatch.setenv("CLAUDE_API_KEY", "claude-secret")

    captured_env: dict[str, str] = {}

    class _FakeProc:
        returncode = 0

        async def communicate(self):
            return b"ok", b""

    async def _fake_exec(*args, **kwargs):
        captured_env.update(kwargs.get("env") or {})
        return _FakeProc()

    provider = ClaudeCodeRuntimeProvider()
    with (
        patch("shutil.which", return_value="/opt/homebrew/bin/claude"),
        patch("asyncio.create_subprocess_exec", side_effect=_fake_exec),
    ):
        await provider.invoke_skill("review")

    path_entries = captured_env["PATH"].split(os.pathsep)
    assert "/opt/homebrew/bin" in path_entries
    assert "/usr/local/bin" in path_entries
    assert "ANTHROPIC_API_KEY" not in captured_env
    assert "CLAUDE_API_KEY" not in captured_env


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX/macOS Homebrew PATH augmentation")
def test_gemini_cli_provider_env_augments_finder_path_and_preserves_key_rules(monkeypatch):
    import services.gemini_cli_provider as gcp

    monkeypatch.setenv("PATH", _FINDER_PATH)
    monkeypatch.setenv("GOOGLE_API_KEY", "goog-secret")
    monkeypatch.setenv("GEMINI_API_KEY", "gem-secret")

    with patch.object(gcp, "_gemini_install_dirs", return_value=[]):
        env_oauth = gcp._build_subprocess_env()
        env_key = gcp._build_subprocess_env(api_key="explicit-key")

    oauth_path = env_oauth["PATH"].split(os.pathsep)
    assert "/opt/homebrew/bin" in oauth_path
    assert "/usr/local/bin" in oauth_path
    assert "GOOGLE_API_KEY" not in env_oauth
    assert "GEMINI_API_KEY" not in env_oauth

    key_path = env_key["PATH"].split(os.pathsep)
    assert "/opt/homebrew/bin" in key_path
    assert env_key["GEMINI_API_KEY"] == "explicit-key"
    assert "GOOGLE_API_KEY" not in env_key


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX/macOS Homebrew PATH augmentation")
def test_codex_provider_env_augments_finder_path_and_strips_secrets(monkeypatch, tmp_path):
    import services.codex_provider as cx

    monkeypatch.setenv("PATH", _FINDER_PATH)
    monkeypatch.setenv("YOUROS_HOME", str(tmp_path / "youros-home"))
    monkeypatch.setenv("OPENAI_API_KEY", "sk-openai-secret")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-secret")

    fake_program = str(tmp_path / "custom-bin" / "codex")
    env = cx._env(fake_program)
    path_entries = env["PATH"].split(os.pathsep)

    assert path_entries[0] == str(Path(fake_program).parent)
    assert "/opt/homebrew/bin" in path_entries
    assert "/usr/local/bin" in path_entries
    assert "OPENAI_API_KEY" not in env
    assert "ANTHROPIC_API_KEY" not in env
    assert env["CODEX_HOME"] == str(tmp_path / "youros-home" / "codex-home")


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX/macOS Homebrew PATH augmentation")
@pytest.mark.asyncio
async def test_spec_critique_live_llm_augments_finder_path_for_claude_and_gemini(monkeypatch, tmp_path):
    import routers.spec_critique as sc
    import services.gemini_cli_provider as gcp

    monkeypatch.setenv("PATH", _FINDER_PATH)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-secret")
    monkeypatch.setenv("GOOGLE_API_KEY", "goog-secret")
    monkeypatch.setenv("GEMINI_API_KEY", "gem-secret")

    captured: list[dict[str, str]] = []

    class _FakeProc:
        returncode = 0

        async def communicate(self):
            return b"- Bullet one", b""

    async def _fake_exec(*args, **kwargs):
        captured.append(dict(kwargs.get("env") or {}))
        return _FakeProc()

    with (
        patch.object(sc, "resolve_cli_binary", return_value="/opt/homebrew/bin/claude"),
        patch.object(gcp, "_find_gemini_binary", return_value="/opt/homebrew/bin/gemini"),
        patch.object(gcp, "_gemini_install_dirs", return_value=[]),
        patch("asyncio.create_subprocess_exec", side_effect=_fake_exec),
    ):
        claude_out = await sc._run_optional_live_critique("claude", None, "# Spec", [], tmp_path)
        gemini_out = await sc._run_optional_live_critique("gemini", None, "# Spec", [], tmp_path)

    assert claude_out == "- Bullet one"
    assert gemini_out == "- Bullet one"
    assert len(captured) == 2

    claude_env, gemini_env = captured
    assert "/opt/homebrew/bin" in claude_env["PATH"].split(os.pathsep)
    assert "ANTHROPIC_API_KEY" not in claude_env

    assert "/opt/homebrew/bin" in gemini_env["PATH"].split(os.pathsep)
    assert "GOOGLE_API_KEY" not in gemini_env
    assert "GEMINI_API_KEY" not in gemini_env


# ---------------------------------------------------------------------------
# 4. Windows task parameterization & dev-isolation lifecycle tests
# ---------------------------------------------------------------------------


def test_windows_command_builders_support_release_and_dev_task_names(
    monkeypatch: pytest.MonkeyPatch,
):
    from services import engine_lifecycle as el

    monkeypatch.setattr(el, "_is_windows", lambda: True)
    monkeypatch.setattr(el, "_is_linux", lambda: False)

    # Release defaults
    assert el.build_stop_engine_commands() == [
        ["schtasks", "/End", "/TN", el.WATCHDOG_TASK_NAME],
        ["schtasks", "/End", "/TN", el.BACKEND_TASK_NAME],
    ]
    assert el.build_start_engine_commands() == [
        ["schtasks", "/Change", "/TN", el.BACKEND_TASK_NAME, "/Enable"],
        ["schtasks", "/Run", "/TN", el.BACKEND_TASK_NAME],
        ["schtasks", "/Change", "/TN", el.WATCHDOG_TASK_NAME, "/Enable"],
        ["schtasks", "/Run", "/TN", el.WATCHDOG_TASK_NAME],
    ]
    assert el.build_start_engine_commands(include_watchdog=False) == [
        ["schtasks", "/Change", "/TN", el.BACKEND_TASK_NAME, "/Enable"],
        ["schtasks", "/Run", "/TN", el.BACKEND_TASK_NAME],
    ]
    assert el.build_restart_engine_commands() == [
        ["schtasks", "/Run", "/TN", el.RESTART_TASK_NAME],
    ]

    # Dev task names
    assert el.build_stop_engine_commands(
        backend_task_name=el.DEV_BACKEND_TASK_NAME,
        watchdog_task_name=el.DEV_WATCHDOG_TASK_NAME,
    ) == [
        ["schtasks", "/End", "/TN", el.DEV_WATCHDOG_TASK_NAME],
        ["schtasks", "/End", "/TN", el.DEV_BACKEND_TASK_NAME],
    ]
    assert el.build_start_engine_commands(
        backend_task_name=el.DEV_BACKEND_TASK_NAME,
        watchdog_task_name=el.DEV_WATCHDOG_TASK_NAME,
    ) == [
        ["schtasks", "/Change", "/TN", el.DEV_BACKEND_TASK_NAME, "/Enable"],
        ["schtasks", "/Run", "/TN", el.DEV_BACKEND_TASK_NAME],
        ["schtasks", "/Change", "/TN", el.DEV_WATCHDOG_TASK_NAME, "/Enable"],
        ["schtasks", "/Run", "/TN", el.DEV_WATCHDOG_TASK_NAME],
    ]
    assert el.build_restart_engine_commands(
        restart_task_name=el.DEV_RESTART_TASK_NAME,
    ) == [
        ["schtasks", "/Run", "/TN", el.DEV_RESTART_TASK_NAME],
    ]


def test_windows_executors_and_registration_use_custom_dev_task_names(
    monkeypatch: pytest.MonkeyPatch,
):
    from services import engine_lifecycle as el

    monkeypatch.setattr(el, "_is_windows", lambda: True)
    monkeypatch.setattr(el, "_is_linux", lambda: False)

    seen: list[list[str]] = []

    def stop_runner(cmd: list[str]):
        seen.append(cmd)
        # Dev watchdog is idle -> schtasks /End exits 1, which must be ignored
        # for the parameterized dev watchdog task name.
        if cmd == ["schtasks", "/End", "/TN", el.DEV_WATCHDOG_TASK_NAME]:
            return {"returncode": 1, "stdout": "", "stderr": "INFO: task not running"}
        return {"returncode": 0, "stdout": "", "stderr": ""}

    stop_res = el.execute_stop_engine(
        runner=stop_runner,
        backend_task_name=el.DEV_BACKEND_TASK_NAME,
        watchdog_task_name=el.DEV_WATCHDOG_TASK_NAME,
    )
    assert stop_res["ok"] is True
    assert stop_res["status"] == "stopped"
    assert seen == [
        ["schtasks", "/Query", "/TN", el.DEV_BACKEND_TASK_NAME],
        ["schtasks", "/End", "/TN", el.DEV_WATCHDOG_TASK_NAME],
        ["schtasks", "/End", "/TN", el.DEV_BACKEND_TASK_NAME],
    ]

    # When the dev backend task is not registered, report not_managed cleanly.
    seen.clear()

    def missing_dev_runner(cmd: list[str]):
        seen.append(cmd)
        return {"returncode": 1, "stdout": "", "stderr": "ERROR: cannot find the file"}

    assert (
        el._is_windows_task_registered(
            missing_dev_runner, backend_task_name=el.DEV_BACKEND_TASK_NAME
        )
        is False
    )
    assert seen == [["schtasks", "/Query", "/TN", el.DEV_BACKEND_TASK_NAME]]

    unmanaged = el.execute_restart_engine(
        runner=missing_dev_runner,
        backend_task_name=el.DEV_BACKEND_TASK_NAME,
        watchdog_task_name=el.DEV_WATCHDOG_TASK_NAME,
        restart_task_name=el.DEV_RESTART_TASK_NAME,
    )
    assert unmanaged["status"] == "not_managed"
    assert unmanaged["ok"] is False

    # Dev restart runs the dev restart task and fails cleanly if it errors.
    seen.clear()

    def restart_ok_runner(cmd: list[str]):
        seen.append(cmd)
        return {"returncode": 0, "stdout": "", "stderr": ""}

    restarted = el.execute_restart_engine(
        runner=restart_ok_runner,
        backend_task_name=el.DEV_BACKEND_TASK_NAME,
        watchdog_task_name=el.DEV_WATCHDOG_TASK_NAME,
        restart_task_name=el.DEV_RESTART_TASK_NAME,
    )
    assert restarted["ok"] is True
    assert restarted["status"] == "restarted"
    assert seen == [
        ["schtasks", "/Query", "/TN", el.DEV_BACKEND_TASK_NAME],
        ["schtasks", "/Run", "/TN", el.DEV_RESTART_TASK_NAME],
    ]

    def restart_fail_runner(cmd: list[str]):
        if cmd[1] == "/Query":
            return {"returncode": 0, "stdout": "", "stderr": ""}
        return {"returncode": 1, "stdout": "", "stderr": "ERROR: access denied"}

    failed = el.execute_restart_engine(
        runner=restart_fail_runner,
        backend_task_name=el.DEV_BACKEND_TASK_NAME,
        watchdog_task_name=el.DEV_WATCHDOG_TASK_NAME,
        restart_task_name=el.DEV_RESTART_TASK_NAME,
    )
    assert failed["ok"] is False
    assert failed["status"] == "error"


def test_windows_dev_profile_validation_rejects_production_task_names():
    from services import engine_lifecycle as el

    # Release profile allows production task names.
    el.validate_profile_labels(
        profile="release",
        backend_task_name=el.BACKEND_TASK_NAME,
        watchdog_task_name=el.WATCHDOG_TASK_NAME,
        restart_task_name=el.RESTART_TASK_NAME,
    )
    # Dev profile allows \yourOS-Dev\* task names.
    el.validate_profile_labels(
        profile="dev",
        backend_task_name=el.DEV_BACKEND_TASK_NAME,
        watchdog_task_name=el.DEV_WATCHDOG_TASK_NAME,
        restart_task_name=el.DEV_RESTART_TASK_NAME,
    )

    # Dev profile rejects any \yourOS\* production task name.
    with pytest.raises(ValueError, match=r"\\yourOS\\Backend"):
        el.validate_profile_labels(
            profile="dev",
            backend_task_name=el.BACKEND_TASK_NAME,
            watchdog_task_name=el.DEV_WATCHDOG_TASK_NAME,
            restart_task_name=el.DEV_RESTART_TASK_NAME,
        )
    with pytest.raises(ValueError, match=r"\\yourOS\\Watchdog"):
        el.validate_profile_labels(
            profile="dev",
            backend_task_name=el.DEV_BACKEND_TASK_NAME,
            watchdog_task_name=el.WATCHDOG_TASK_NAME,
            restart_task_name=el.DEV_RESTART_TASK_NAME,
        )
    with pytest.raises(ValueError, match=r"\\yourOS\\Restart"):
        el.validate_windows_task_names(
            profile="dev",
            backend_task_name=el.DEV_BACKEND_TASK_NAME,
            watchdog_task_name=el.DEV_WATCHDOG_TASK_NAME,
            restart_task_name=el.RESTART_TASK_NAME,
        )


# ---------------------------------------------------------------------------
# 5. Linux systemd --user lifecycle tests
# ---------------------------------------------------------------------------


def test_linux_systemd_command_builders_use_expected_flags(
    monkeypatch: pytest.MonkeyPatch,
):
    from services import engine_lifecycle as el

    monkeypatch.setattr(el, "_is_windows", lambda: False)
    monkeypatch.setattr(el, "_is_linux", lambda: True)

    assert el.build_stop_engine_commands() == [
        ["systemctl", "--user", "disable", "--now", "youros-engine.service"],
    ]
    assert el.build_start_engine_commands() == [
        ["systemctl", "--user", "enable", "--now", "youros-engine.service"],
    ]
    assert el.build_restart_engine_commands() == [
        ["systemctl", "--user", "restart", "--no-block", "youros-engine.service"],
    ]

    # Custom unit name flows through every builder.
    custom = "youros-dev-engine.service"
    assert el.build_stop_engine_commands(backend_unit=custom) == [
        ["systemctl", "--user", "disable", "--now", custom],
    ]
    assert el.build_start_engine_commands(backend_unit=custom) == [
        ["systemctl", "--user", "enable", "--now", custom],
    ]
    assert el.build_restart_engine_commands(backend_unit=custom) == [
        ["systemctl", "--user", "restart", "--no-block", custom],
    ]


def test_linux_unmanaged_fallback_and_unit_file_persists_after_stop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from services import engine_lifecycle as el

    monkeypatch.setattr(el, "_is_windows", lambda: False)
    monkeypatch.setattr(el, "_is_linux", lambda: True)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)

    called: list[list[str]] = []

    def fake_runner(cmd: list[str]):
        called.append(cmd)
        return {"returncode": 0, "stdout": "", "stderr": ""}

    # No unit file on disk -> terminal-started engine returns not_managed cleanly.
    assert el._is_linux_unit_installed() is False
    stop_unmanaged = el.execute_stop_engine(runner=fake_runner)
    assert stop_unmanaged["status"] == "not_managed"
    assert stop_unmanaged["ok"] is False
    assert stop_unmanaged["executed"] is False
    assert called == []

    restart_unmanaged = el.execute_restart_engine(runner=fake_runner)
    assert restart_unmanaged["status"] == "not_managed"
    assert restart_unmanaged["ok"] is False
    assert restart_unmanaged["executed"] is False
    assert called == []

    # Install the user unit file on disk -> stop runs disable --now and the unit
    # file remains installed so a subsequent restart is still managed.
    unit_dir = tmp_path / ".config" / "systemd" / "user"
    unit_dir.mkdir(parents=True)
    unit_file = unit_dir / el.LINUX_BACKEND_UNIT
    unit_file.write_text("[Unit]\nDescription=yourOS Engine\n", encoding="utf-8")

    assert el._is_linux_unit_installed() is True
    stopped = el.execute_stop_engine(runner=fake_runner)
    assert stopped["ok"] is True
    assert stopped["status"] == "stopped"
    assert called == [["systemctl", "--user", "disable", "--now", el.LINUX_BACKEND_UNIT]]

    # Unit file still exists on disk after stop/disable, so restart still works.
    assert el._is_linux_unit_installed() is True
    called.clear()
    restarted = el.execute_restart_engine(runner=fake_runner)
    assert restarted["ok"] is True
    assert restarted["status"] == "restarted"
    assert called == [
        ["systemctl", "--user", "restart", "--no-block", el.LINUX_BACKEND_UNIT]
    ]


def test_linux_systemd_not_loaded_exit_codes_and_messages_handled_cleanly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from services import engine_lifecycle as el

    monkeypatch.setattr(el, "_is_windows", lambda: False)
    monkeypatch.setattr(el, "_is_linux", lambda: True)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)

    unit_dir = tmp_path / ".config" / "systemd" / "user"
    unit_dir.mkdir(parents=True)
    (unit_dir / el.LINUX_BACKEND_UNIT).write_text("[Unit]\n", encoding="utf-8")

    for rc, stderr in (
        (4, ""),
        (5, ""),
        (1, "Unit youros-engine.service not loaded."),
        (1, "Unit youros-engine.service could not be found."),
        (1, "Failed to disable unit: Unit file does not exist."),
    ):
        res = el.execute_stop_engine(
            runner=lambda _cmd, _rc=rc, _err=stderr: {
                "returncode": _rc,
                "stdout": "",
                "stderr": _err,
            }
        )
        assert res["ok"] is True, f"Expected stop ok for rc={rc} stderr={stderr!r}"
        assert res["status"] == "stopped"

    # A genuine non-not-loaded failure still reports error.
    hard_err = el.execute_stop_engine(
        runner=lambda _cmd: {
            "returncode": 1,
            "stdout": "",
            "stderr": "Failed to connect to bus: No medium found",
        }
    )
    assert hard_err["ok"] is False
    assert hard_err["status"] == "error"
