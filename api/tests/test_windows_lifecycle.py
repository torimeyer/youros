"""Tests for Windows server ownership, watchdog safety, and lifecycle controls."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "scripts"))

import run_server  # noqa: E402
import youros_ctl  # noqa: E402


def _fake_repo_python() -> str:
    return str(youros_ctl.REPO_DIR / "api" / ".venv" / "Scripts" / "pythonw.exe")


def _fake_server_command(repo: Path | None = None, exe: str | None = None) -> str:
    target_repo = repo or youros_ctl.REPO_DIR
    python_exe = exe or str(target_repo / "api" / ".venv" / "Scripts" / "pythonw.exe")
    server_py = target_repo / "api" / "run_server.py"
    return f'"{python_exe}" -X utf8 "{server_py}" --host 127.0.0.1 --port 8000'


def _write_pid_record(
    home: Path,
    port: int,
    payload: dict | str,
) -> Path:
    pid_path = home / "run" / f"backend-{port}.pid"
    pid_path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(payload, dict):
        pid_path.write_text(json.dumps(payload), encoding="utf-8")
    else:
        pid_path.write_text(payload, encoding="utf-8")
    return pid_path


@pytest.fixture()
def win_ctl(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    home = tmp_path / "youros_home"
    home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("YOUROS_HOME", str(home))
    monkeypatch.setenv("YOUROS_DATA_DIR", str(home))
    monkeypatch.setattr(youros_ctl, "_is_windows", lambda: True)
    monkeypatch.setattr(youros_ctl, "is_pid_alive", lambda pid: pid > 0)
    monkeypatch.setattr(youros_ctl, "backend_is_healthy", lambda *_a, **_kw: False)
    return home


# ---------------------------------------------------------------------------
# Steps 253-257: Windows process & watchdog ownership safety
# ---------------------------------------------------------------------------


def test_stale_windows_pid_pointing_to_foreign_web_server_is_ignored(
    win_ctl: Path, monkeypatch: pytest.MonkeyPatch
):
    """Step 253: A stale PID file pointing to an unrelated uvicorn/web server must not match."""
    foreign_pid = 4321
    # Legacy plain-integer PID file left behind before Windows recycled the PID.
    _write_pid_record(win_ctl, 8000, f"{foreign_pid}\n")

    fake_table = {
        foreign_pid: youros_ctl.Proc(
            pid=foreign_pid,
            ppid=1,
            command=r'"C:\Users\alice\other-project\.venv\Scripts\python.exe" -m uvicorn main:app --port 8000',
        )
    }
    monkeypatch.setattr(youros_ctl, "process_table", lambda: fake_table)
    monkeypatch.setattr(youros_ctl, "listening_pids", lambda _port: [])

    killed: list[int] = []
    monkeypatch.setattr(youros_ctl, "kill_process_tree_sync", lambda pid: killed.append(pid) or True)

    assert youros_ctl._recorded_backend_pid(8000, fake_table) is None

    still, foreign = youros_ctl.end_youros_on_ports([8000])
    assert still == []
    assert foreign == {}
    assert killed == []

    wd = youros_ctl.Watchdog(
        probe=lambda: False,
        kill=lambda pid: killed.append(pid) or True,
        start=lambda: True,
        sleep=lambda _s: None,
        log_path=win_ctl / "logs" / "watchdog.log",
    )
    for _ in range(youros_ctl.Watchdog.FROZEN_THRESHOLD + 1):
        wd.check_once()
    assert killed == []


def test_recorded_worker_requires_installation_executable_and_launch_instance(
    win_ctl: Path, monkeypatch: pytest.MonkeyPatch
):
    """Step 254: Recorded worker must match installation, executable, and launch instance."""
    pid = 7777
    good_exe = _fake_repo_python()
    good_cmd = _fake_server_command(exe=good_exe)
    fake_table = {
        pid: youros_ctl.Proc(
            pid=pid,
            ppid=1,
            command=good_cmd,
        )
    }
    monkeypatch.setattr(youros_ctl, "process_table", lambda: fake_table)

    # 1. Wrong installation path in record
    _write_pid_record(
        win_ctl,
        8000,
        {
            "pid": pid,
            "port": 8000,
            "installation": r"C:\other-install\youros",
            "executable_path": good_exe,
            "instance_id": "inst-1",
        },
    )
    assert youros_ctl._recorded_backend_pid(8000, fake_table) is None

    # 2. Wrong executable path in record
    _write_pid_record(
        win_ctl,
        8000,
        {
            "pid": pid,
            "port": 8000,
            "installation": str(youros_ctl.REPO_DIR),
            "executable_path": r"C:\Python311\python.exe",
            "instance_id": "inst-1",
        },
    )
    assert youros_ctl._recorded_backend_pid(8000, fake_table) is None

    # 3. Missing launch instance ID
    _write_pid_record(
        win_ctl,
        8000,
        {
            "pid": pid,
            "port": 8000,
            "installation": str(youros_ctl.REPO_DIR),
            "executable_path": good_exe,
            "instance_id": "",
        },
    )
    assert youros_ctl._recorded_backend_pid(8000, fake_table) is None

    # 4. Matching installation, executable, and launch instance succeeds
    _write_pid_record(
        win_ctl,
        8000,
        {
            "pid": pid,
            "port": 8000,
            "installation": str(youros_ctl.REPO_DIR),
            "executable_path": good_exe,
            "instance_id": "inst-1",
        },
    )
    assert youros_ctl._recorded_backend_pid(8000, fake_table) == pid

    # 5. If process command actually comes from another installation, still rejected
    other_table = {
        pid: youros_ctl.Proc(
            pid=pid,
            ppid=1,
            command=_fake_server_command(repo=Path("/tmp/another-youros-copy")),
        )
    }
    assert youros_ctl._recorded_backend_pid(8000, other_table) is None


def test_watchdog_resets_failure_count_when_worker_identity_changes(
    win_ctl: Path, monkeypatch: pytest.MonkeyPatch
):
    """Step 256: Watchdog resets frozen_checks and failed_starts when worker identity changes."""
    good_exe = _fake_repo_python()
    good_cmd = _fake_server_command(exe=good_exe)
    pid = 8888
    state = {"instance_id": "launch-A", "pid": pid}

    def fake_table():
        return {
            state["pid"]: youros_ctl.Proc(
                pid=state["pid"],
                ppid=1,
                command=good_cmd,
            )
        }

    def sync_record():
        _write_pid_record(
            win_ctl,
            8000,
            {
                "pid": state["pid"],
                "port": 8000,
                "installation": str(youros_ctl.REPO_DIR),
                "executable_path": good_exe,
                "instance_id": state["instance_id"],
            },
        )

    sync_record()
    monkeypatch.setattr(youros_ctl, "process_table", fake_table)
    killed: list[int] = []

    wd = youros_ctl.Watchdog(
        probe=lambda: False,
        kill=lambda p: killed.append(p) or True,
        start=lambda: True,
        sleep=lambda _s: None,
        log_path=win_ctl / "logs" / "watchdog.log",
    )
    wd.failed_starts = 3

    for _ in range(youros_ctl.Watchdog.FROZEN_THRESHOLD - 1):
        assert wd.check_once() == "waiting"
    assert wd.frozen_checks == youros_ctl.Watchdog.FROZEN_THRESHOLD - 1

    # Server restarts with the SAME PID (Windows PID reuse) but a new launch instance.
    state["instance_id"] = "launch-B"
    sync_record()

    assert wd.check_once() == "waiting"
    assert wd.frozen_checks == 1
    assert wd.failed_starts == 0
    assert killed == []


def test_watchdog_rechecks_ownership_immediately_before_killing(
    win_ctl: Path, monkeypatch: pytest.MonkeyPatch
):
    """Step 255: Watchdog rechecks ownership right before stopping the process tree."""
    good_exe = _fake_repo_python()
    good_cmd = _fake_server_command(exe=good_exe)
    pid = 9999
    _write_pid_record(
        win_ctl,
        8000,
        {
            "pid": pid,
            "port": 8000,
            "installation": str(youros_ctl.REPO_DIR),
            "executable_path": good_exe,
            "instance_id": "launch-old",
        },
    )
    current_table = {
        pid: youros_ctl.Proc(pid=pid, ppid=1, command=good_cmd)
    }
    monkeypatch.setattr(youros_ctl, "process_table", lambda: current_table)

    killed: list[int] = []
    wd = youros_ctl.Watchdog(
        probe=lambda: False,
        kill=lambda p: killed.append(p) or True,
        start=lambda: True,
        sleep=lambda _s: None,
        log_path=win_ctl / "logs" / "watchdog.log",
    )

    def swap_during_dump(_pid: int) -> None:
        # Simulate the old server dying and an unrelated web server taking PID 9999
        # during stack dump right before kill().
        current_table[pid] = youros_ctl.Proc(
            pid=pid,
            ppid=1,
            command=r'"C:\other\python.exe" -m uvicorn main:app --port 8000',
        )

    monkeypatch.setattr(wd, "_dump_stack", swap_during_dump)

    for _ in range(youros_ctl.Watchdog.FROZEN_THRESHOLD - 1):
        assert wd.check_once() == "waiting"
    assert wd.frozen_checks == youros_ctl.Watchdog.FROZEN_THRESHOLD - 1

    assert wd.check_once() == "waiting"
    assert killed == []


def test_foreign_listener_and_newly_restarted_server_survive_simulated_stop(
    win_ctl: Path, monkeypatch: pytest.MonkeyPatch
):
    """Steps 255 & 257: Both a foreign listener and a newly restarted server survive stop."""
    good_exe = _fake_repo_python()
    good_cmd = _fake_server_command(exe=good_exe)
    foreign_pid = 2222
    old_pid = 3333
    restarted_pid = 3333  # Even when Windows reuses the exact same PID!

    _write_pid_record(
        win_ctl,
        8000,
        {
            "pid": old_pid,
            "port": 8000,
            "installation": str(youros_ctl.REPO_DIR),
            "executable_path": good_exe,
            "instance_id": "launch-old",
        },
    )

    state = {
        "listeners": {8000: [foreign_pid, old_pid]},
        "table": {
            foreign_pid: youros_ctl.Proc(
                pid=foreign_pid,
                ppid=1,
                command=r'"C:\other-app\python.exe" -m uvicorn main:app --port 8000',
            ),
            old_pid: youros_ctl.Proc(
                pid=old_pid,
                ppid=1,
                command=good_cmd,
            ),
        },
    }

    monkeypatch.setattr(youros_ctl, "process_table", lambda: dict(state["table"]))
    monkeypatch.setattr(youros_ctl, "listening_pids", lambda port: list(state["listeners"].get(port, [])))

    killed: list[int] = []
    monkeypatch.setattr(youros_ctl, "kill_process_tree_sync", lambda pid: killed.append(pid) or True)

    def simulate_restart_during_before_kill() -> None:
        # Before kill runs (e.g. during schtasks /End), the old server exits and a
        # fresh server starts on a new launch instance (even reusing the same PID).
        _write_pid_record(
            win_ctl,
            8000,
            {
                "pid": restarted_pid,
                "port": 8000,
                "installation": str(youros_ctl.REPO_DIR),
                "executable_path": good_exe,
                "instance_id": "launch-new",
            },
        )
        state["table"][restarted_pid] = youros_ctl.Proc(
            pid=restarted_pid,
            ppid=1,
            command=good_cmd,
            started_at="2026-12-25T20:15:00Z",
        )
        state["listeners"][8000] = [foreign_pid, restarted_pid]

    still, foreign = youros_ctl.end_youros_on_ports(
        [8000], before_kill=simulate_restart_during_before_kill
    )

    assert foreign == {8000: [foreign_pid]}
    assert killed == []
    assert foreign_pid in state["listeners"][8000]
    assert restarted_pid in state["listeners"][8000]
    assert isinstance(still, list)


# ---------------------------------------------------------------------------
# Steps 109, 110, 116, 121, 122, 287-288: Lifecycle, hooks, junctions, SQLite, CI
# ---------------------------------------------------------------------------


def test_run_server_pid_record_roundtrip_with_controller(
    win_ctl: Path, monkeypatch: pytest.MonkeyPatch
):
    """run_server.write_pid_file writes structured metadata verified by youros_ctl."""
    monkeypatch.delenv("YOUROS_LAUNCH_INSTANCE_ID", raising=False)
    monkeypatch.setattr(run_server, "API_DIR", youros_ctl.REPO_DIR / "api")
    pid_path = run_server.write_pid_file(win_ctl, 8000)
    assert pid_path is not None and pid_path.is_file()

    data = json.loads(pid_path.read_text(encoding="utf-8"))
    assert data["pid"] == run_server.os.getpid()
    assert data["port"] == 8000
    assert data["installation"] == str(youros_ctl.REPO_DIR)
    assert data["executable_path"]
    assert data["instance_id"]

    server_py = youros_ctl.REPO_DIR / "api" / "run_server.py"
    fake_table = {
        data["pid"]: youros_ctl.Proc(
            pid=data["pid"],
            ppid=1,
            command=f'"{data["executable_path"]}" -X utf8 "{server_py}" --port 8000',
            executable=data["executable_path"],
        )
    }
    monkeypatch.setattr(youros_ctl, "process_table", lambda: fake_table)
    worker = youros_ctl._recorded_backend_worker(8000, fake_table)
    assert worker is not None
    assert worker.pid == data["pid"]
    assert worker.instance_id == data["instance_id"]

    run_server.remove_pid_file(pid_path)
    assert not pid_path.exists()


def test_controller_preserves_and_backs_up_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Step 109: seed-config preserves existing settings; tracking backs up settings before edit."""
    data_dir = tmp_path / "youros_data"
    data_dir.mkdir()
    settings = data_dir / "settings.json"
    settings.write_text('{"custom_theme": "ocean"}\n', encoding="utf-8")

    monkeypatch.setenv("YOUROS_HOME", str(data_dir))
    monkeypatch.setattr(youros_ctl, "REPO_DIR", REPO_ROOT)
    # Run seed-config inside a temp repo copy of .mcp.json.example so repo root is untouched.
    fake_repo = tmp_path / "repo"
    (fake_repo / ".claude" / "hooks").mkdir(parents=True)
    (fake_repo / "settings.default.json").write_text('{"custom_theme": "default"}\n', encoding="utf-8")
    (fake_repo / ".claude" / "hooks" / "register_agent.py").write_text("# hook\n", encoding="utf-8")
    monkeypatch.setattr(youros_ctl, "REPO_DIR", fake_repo)

    rc = youros_ctl.cmd_seed_config(youros_ctl.argparse.Namespace())
    assert rc == 0
    assert settings.read_text(encoding="utf-8") == '{"custom_theme": "ocean"}\n'

    claude_settings = tmp_path / ".claude" / "settings.json"
    claude_settings.parent.mkdir(parents=True)
    original_claude = '{"permissions": {"allow": ["Read"]}}\n'
    claude_settings.write_text(original_claude, encoding="utf-8")
    hook_file = data_dir / "hooks" / "register_agent.py"

    assert youros_ctl.enable_tracking(claude_settings, hook_file) == "enabled"
    backup = claude_settings.with_name("settings.json.bak")
    assert backup.is_file()
    assert backup.read_text(encoding="utf-8") == original_claude
    assert youros_ctl.tracking_enabled(claude_settings) is True

    assert youros_ctl.disable_tracking(claude_settings, delete_if_empty=False) is True
    assert youros_ctl.tracking_enabled(claude_settings) is False


def test_register_agent_hook_queues_offline_and_sends_heartbeat(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Step 110: Windows Python hook registers, queues offline when down, drains, and heartbeats."""
    hook_dir = REPO_ROOT / ".claude" / "hooks"
    if str(hook_dir) not in sys.path:
        sys.path.insert(0, str(hook_dir))
    import register_agent  # noqa: E402

    data_dir = tmp_path / "youros_home"
    monkeypatch.setenv("YOUROS_HOME", str(data_dir))
    monkeypatch.setattr(register_agent, "RETRY_DELAYS", (0,))
    monkeypatch.setattr(register_agent, "start_heartbeat", lambda _name: None)

    payload = json.dumps({
        "tool_use_id": "toolu_123",
        "tool_input": {
            "description": "Verify Windows scripts",
            "prompt": "Check all PowerShell files",
            "model": "sonnet",
            "run_in_background": True,
        },
    })

    # 1. Backend down -> queues registration locally and records name.
    monkeypatch.setattr(register_agent, "call", lambda *_a, **_kw: None)
    register_agent.run_hook(payload)
    pending = data_dir / "subagents" / "pending-register.jsonl"
    assert pending.is_file() and "Verify Windows scripts" in pending.read_text(encoding="utf-8")
    assert (data_dir / "subagents" / "last.name").read_text(encoding="utf-8") == "verify-windows-scripts"

    # 2. Backend returns -> drains queued entry and sends heartbeat/complete.
    calls: list[tuple[str, str | None]] = []

    def fake_call(path: str, body: str | None = None, timeout: float = 5.0) -> bytes:
        calls.append((path, body))
        if path == "/api/agents":
            return json.dumps({"agents": [{"name": "verify-windows-scripts", "status": "running"}]}).encode()
        return b"{}"

    monkeypatch.setattr(register_agent, "call", fake_call)
    register_agent.run_hook(payload)
    assert any(p == "/api/agents/register" for p, _ in calls)
    assert not pending.exists() or pending.read_text(encoding="utf-8").strip() == ""

    calls.clear()
    monkeypatch.setattr(register_agent, "HEARTBEAT_INTERVAL", 1)
    monkeypatch.setattr(register_agent, "HEARTBEAT_TTL", 2)
    monkeypatch.setattr(register_agent.time, "sleep", lambda _s: None)
    monkeypatch.setattr(register_agent, "_looks_finished", lambda *_a: True)
    register_agent.heartbeat_worker("verify-windows-scripts", "2026-12-25T00:00:00Z")
    assert any(p.endswith("/heartbeat") for p, _ in calls)
    assert any(p.endswith("/complete") for p, _ in calls)


def test_task_scheduler_lifecycle_respects_active_work_and_stop_order(
    monkeypatch: pytest.MonkeyPatch,
):
    """Step 116: Windows Scheduled Task stop ends Watchdog before Backend and blocks active work."""
    from services import engine_lifecycle

    monkeypatch.setattr(engine_lifecycle, "_is_windows", lambda: True)

    # Refuses stop while agents are active unless forced.
    blocked = engine_lifecycle.execute_stop_engine(running_agents=1, pending_approvals=0)
    assert blocked["status"] == "confirmation_required"
    assert blocked["ok"] is False

    # Reports not_managed when Scheduled Tasks are not registered.
    def unregistered_runner(cmd: list[str]):
        return {"returncode": 1, "stdout": "", "stderr": "ERROR: cannot find the file"}

    not_managed = engine_lifecycle.execute_stop_engine(force=True, runner=unregistered_runner)
    assert not_managed["status"] == "not_managed"
    assert not_managed["ok"] is False

    # When registered, stops Watchdog FIRST and Backend SECOND.
    ran: list[list[str]] = []

    def ok_runner(cmd: list[str]):
        ran.append(cmd)
        return {"returncode": 0, "stdout": "", "stderr": ""}

    stopped = engine_lifecycle.execute_stop_engine(force=True, runner=ok_runner)
    assert stopped["ok"] is True
    assert stopped["status"] == "stopped"
    assert ran[0] == ["schtasks", "/Query", "/TN", engine_lifecycle.BACKEND_TASK_NAME]
    assert ran[1] == ["schtasks", "/End", "/TN", engine_lifecycle.WATCHDOG_TASK_NAME]
    assert ran[2] == ["schtasks", "/End", "/TN", engine_lifecycle.BACKEND_TASK_NAME]

    ran.clear()
    restarted = engine_lifecycle.execute_restart_engine(force=True, runner=ok_runner)
    assert restarted["ok"] is True
    assert ran[1] == ["schtasks", "/Run", "/TN", engine_lifecycle.RESTART_TASK_NAME]


def test_remove_tree_unlinks_junction_without_deleting_target_files(tmp_path: Path):
    """Step 121: Removing a directory link never deletes files inside the real target."""
    from services.platform_helpers import create_dir_link, is_dir_link

    target = tmp_path / "safe_needles"
    target.mkdir()
    important = target / "issues.jsonl"
    important.write_text('{"id":"1"}\n', encoding="utf-8")

    link = tmp_path / "repo_needles"
    assert create_dir_link(target, link) is True
    assert is_dir_link(link) is True

    assert youros_ctl.remove_tree(link) is True
    assert not link.exists()
    assert important.is_file()
    assert important.read_text(encoding="utf-8") == '{"id":"1"}\n'


def test_sqlite_primitives_db_closes_before_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Step 122: SQLite connections close cleanly so temp DB files can be deleted immediately."""
    from services import primitives_db

    db_one = tmp_path / "one" / "primitives.db"
    db_two = tmp_path / "two" / "primitives.db"
    primitives_db.close_db()

    monkeypatch.setattr(primitives_db, "PRIMITIVES_DB_PATH", db_one)
    conn_one = primitives_db.get_db()
    assert conn_one.execute("SELECT 1").fetchone()[0] == 1

    # Switching PRIMITIVES_DB_PATH closes the prior handle cleanly.
    monkeypatch.setattr(primitives_db, "PRIMITIVES_DB_PATH", db_two)
    conn_two = primitives_db.get_db()
    assert conn_two is not conn_one
    with pytest.raises(Exception):
        conn_one.execute("SELECT 1")

    primitives_db.close_db()
    with pytest.raises(Exception):
        conn_two.execute("SELECT 1")
    db_two.unlink()
    assert not db_two.exists()


def test_windows_ci_workflow_references_exist_and_have_no_em_dashes():
    """Steps 287-288: All PowerShell and helper files referenced by windows.yml exist cleanly."""
    workflow = (REPO_ROOT / ".github" / "workflows" / "windows.yml").read_text(encoding="utf-8")
    expected_scripts = [
        "install.ps1",
        "start.ps1",
        "stop.ps1",
        "update.ps1",
        "uninstall.ps1",
        "tests/test_install_windows.ps1",
        "scripts/ci_chat_smoke.py",
        "scripts/youros_ctl.py",
    ]
    for rel in expected_scripts:
        path = REPO_ROOT / rel
        assert path.is_file(), f"Missing Windows lifecycle file: {rel}"
        if path.suffix == ".ps1":
            text = path.read_text(encoding="utf-8")
            assert "\u2014" not in text, f"Unexpected em-dash in {rel}"
            assert "os-tack/ostk.ai" in text or rel != "tests/test_install_windows.ps1"

    assert "tests/test_install_windows.ps1" in workflow
    assert "install.ps1" in workflow
    assert "stop.ps1" in workflow
    assert "uninstall.ps1" in workflow

    import re
    for test_rel in re.findall(r"tests/test_[a-zA-Z0-9_]+\.py", workflow):
        assert (REPO_ROOT / "api" / test_rel).is_file(), f"Missing CI backend test: {test_rel}"

