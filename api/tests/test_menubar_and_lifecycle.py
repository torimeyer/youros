"""Tests for engine lifecycle helpers, menu-bar summary router, and Finder-safe CLI env coverage."""

from __future__ import annotations

import os
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient


# ---------------------------------------------------------------------------
# 1. Engine lifecycle service tests
# ---------------------------------------------------------------------------


def test_stop_engine_commands_unload_watchdog_before_backend():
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


def test_start_engine_commands_enable_without_destructive_kill():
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


def test_restart_engine_commands_kickstart_backend_and_watchdog():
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


def test_execute_stop_engine_refuses_without_force_when_busy():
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


def test_execute_stop_engine_runs_watchdog_then_backend_when_idle_or_forced():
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


def test_execute_stop_and_restart_dry_run_never_invokes_runner():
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


def test_execute_restart_engine_gates_and_runs_kickstart():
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
