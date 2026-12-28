"""Unit tests for cross-platform keep-awake-on-AC service."""

from __future__ import annotations

import os
import subprocess
from unittest.mock import MagicMock, patch

import pytest


def _make_fake_proc(poll_value=None):
    proc = MagicMock()
    proc.poll.return_value = poll_value
    proc.wait.return_value = 0
    return proc


def test_macos_start_idempotent_and_stop(monkeypatch):
    from services.keep_awake import KeepAwakeManager

    spawned: list[list[str]] = []
    proc = _make_fake_proc(poll_value=None)

    def fake_popen(cmd, **kwargs):
        spawned.append(list(cmd))
        return proc

    mgr = KeepAwakeManager(
        system_fn=lambda: "Darwin",
        which_fn=lambda name: "/usr/bin/caffeinate" if name == "caffeinate" else None,
        popen_fn=fake_popen,
    )

    assert mgr.status() == {
        "enabled": False,
        "active": False,
        "supported": True,
        "platform": "Darwin",
    }

    # Enable once -> spawns caffeinate -s -w <pid>
    mgr.sync(True)
    assert len(spawned) == 1
    assert spawned[0] == ["/usr/bin/caffeinate", "-s", "-w", str(os.getpid())]
    st = mgr.status()
    assert st["enabled"] is True
    assert st["active"] is True
    assert st["supported"] is True

    # Calling sync(True) again is idempotent (no second process)
    mgr.sync(True)
    assert len(spawned) == 1

    # Disable -> terminates and reaps
    mgr.sync(False)
    proc.terminate.assert_called_once()
    proc.wait.assert_called_once()
    st_after = mgr.status()
    assert st_after["enabled"] is False
    assert st_after["active"] is False

    # Calling sync(False) when already stopped is a no-op
    mgr.sync(False)
    assert proc.terminate.call_count == 1


def test_macos_stop_falls_back_to_kill_on_timeout():
    from services.keep_awake import KeepAwakeManager

    proc = _make_fake_proc(poll_value=None)
    proc.wait.side_effect = [subprocess.TimeoutExpired(cmd="caffeinate", timeout=2.0), 0]

    mgr = KeepAwakeManager(
        system_fn=lambda: "Darwin",
        which_fn=lambda name: "/usr/bin/caffeinate" if name == "caffeinate" else None,
        popen_fn=lambda cmd, **kwargs: proc,
    )

    mgr.sync(True)
    mgr.stop()
    proc.terminate.assert_called_once()
    proc.kill.assert_called_once()
    assert mgr.status()["active"] is False


def test_macos_unsupported_when_caffeinate_missing():
    from services.keep_awake import KeepAwakeManager

    spawned = []
    mgr = KeepAwakeManager(
        system_fn=lambda: "Darwin",
        which_fn=lambda name: None,
        popen_fn=lambda cmd, **kwargs: spawned.append(cmd),
        path_exists_fn=lambda p: False,
    )

    assert mgr.status()["supported"] is False
    mgr.sync(True)
    assert spawned == []
    st = mgr.status()
    assert st["enabled"] is True
    assert st["active"] is False
    assert st["supported"] is False


def test_windows_ac_power_and_battery_and_stop():
    from services.keep_awake import (
        ES_CONTINUOUS,
        ES_SYSTEM_REQUIRED,
        KeepAwakeManager,
    )

    calls: list[int] = []
    ac_online = {"val": True}

    def fake_set_state(flags: int) -> int:
        calls.append(flags)
        return 1

    mgr = KeepAwakeManager(
        system_fn=lambda: "Windows",
        win_set_state_fn=fake_set_state,
        win_ac_power_fn=lambda: ac_online["val"],
    )

    assert mgr.status() == {
        "enabled": False,
        "active": False,
        "supported": True,
        "platform": "Windows",
    }

    # On AC power -> sets ES_CONTINUOUS | ES_SYSTEM_REQUIRED
    mgr.sync(True)
    assert calls == [ES_CONTINUOUS | ES_SYSTEM_REQUIRED]
    assert mgr.status()["active"] is True

    # Idempotent when still on AC
    mgr.sync(True)
    assert calls == [ES_CONTINUOUS | ES_SYSTEM_REQUIRED]

    # Switching to battery releases assertion (ES_CONTINUOUS)
    ac_online["val"] = False
    mgr.sync(True)
    assert calls == [ES_CONTINUOUS | ES_SYSTEM_REQUIRED, ES_CONTINUOUS]
    assert mgr.status()["enabled"] is True
    assert mgr.status()["active"] is False

    # Back on AC -> re-acquires
    ac_online["val"] = True
    mgr.sync(True)
    assert calls[-1] == (ES_CONTINUOUS | ES_SYSTEM_REQUIRED)
    assert mgr.status()["active"] is True

    # Stop -> releases
    mgr.stop()
    assert calls[-1] == ES_CONTINUOUS
    assert mgr.status()["enabled"] is False
    assert mgr.status()["active"] is False


def test_linux_systemd_inhibit_on_ac_and_battery():
    from services.keep_awake import KeepAwakeManager

    spawned: list[list[str]] = []
    proc = _make_fake_proc(poll_value=None)
    ac_online = {"val": True}

    def fake_popen(cmd, **kwargs):
        spawned.append(list(cmd))
        return proc

    mgr = KeepAwakeManager(
        system_fn=lambda: "Linux",
        which_fn=lambda name: "/usr/bin/systemd-inhibit" if name == "systemd-inhibit" else None,
        popen_fn=fake_popen,
        linux_ac_power_fn=lambda: ac_online["val"],
    )

    assert mgr.status()["supported"] is True

    # On AC -> spawns systemd-inhibit
    mgr.sync(True)
    assert len(spawned) == 1
    assert spawned[0] == [
        "/usr/bin/systemd-inhibit",
        "--what=sleep",
        "--who=yourOS",
        "--why=Keep yourOS reachable from paired phone while plugged in",
        "--mode=block",
        "sleep",
        "infinity",
    ]
    assert mgr.status()["active"] is True

    # Idempotent while running on AC
    mgr.sync(True)
    assert len(spawned) == 1

    # On battery -> terminates systemd-inhibit
    ac_online["val"] = False
    mgr.sync(True)
    proc.terminate.assert_called_once()
    assert mgr.status()["enabled"] is True
    assert mgr.status()["active"] is False

    mgr.stop()


def test_windows_ac_power_polling_thread_tracks_plug_unplug():
    import time
    from services.keep_awake import (
        ES_CONTINUOUS,
        ES_SYSTEM_REQUIRED,
        KeepAwakeManager,
    )

    calls: list[int] = []
    ac_online = {"val": True}

    mgr = KeepAwakeManager(
        system_fn=lambda: "Windows",
        win_set_state_fn=lambda flags: (calls.append(flags), 1)[1],
        win_ac_power_fn=lambda: ac_online["val"],
        poll_interval_s=0.02,
    )

    try:
        mgr.sync(True)
        assert mgr.status()["active"] is True
        assert mgr._monitor_thread is not None and mgr._monitor_thread.is_alive()

        # Unplug without calling sync() again -> polling thread releases assertion.
        ac_online["val"] = False
        deadline = time.monotonic() + 1.0
        while mgr.status()["active"] and time.monotonic() < deadline:
            time.sleep(0.01)
        assert mgr.status()["active"] is False
        assert calls[-1] == ES_CONTINUOUS

        # Plug back in without calling sync() again -> polling thread re-acquires.
        ac_online["val"] = True
        deadline = time.monotonic() + 1.0
        while not mgr.status()["active"] and time.monotonic() < deadline:
            time.sleep(0.01)
        assert mgr.status()["active"] is True
        assert calls[-1] == (ES_CONTINUOUS | ES_SYSTEM_REQUIRED)
    finally:
        thread = mgr._monitor_thread
        mgr.stop()
        if thread is not None:
            assert not thread.is_alive()


def test_linux_ac_power_polling_thread_and_process_group_cleanup():
    import signal
    import time
    from services.keep_awake import KeepAwakeManager

    popen_kwargs_list: list[dict] = []
    procs: list[MagicMock] = []
    ac_online = {"val": True}

    def fake_popen(cmd, **kwargs):
        popen_kwargs_list.append(dict(kwargs))
        p = _make_fake_proc(poll_value=None)
        p.pid = 42000 + len(procs)
        procs.append(p)
        return p

    killpg_calls: list[tuple[int, int]] = []

    def fake_killpg(pgid: int, sig: int) -> None:
        killpg_calls.append((pgid, sig))

    mgr = KeepAwakeManager(
        system_fn=lambda: "Linux",
        which_fn=lambda name: "/usr/bin/systemd-inhibit" if name == "systemd-inhibit" else None,
        popen_fn=fake_popen,
        linux_ac_power_fn=lambda: ac_online["val"],
        poll_interval_s=0.02,
    )

    with (
        patch("os.killpg", side_effect=fake_killpg),
        patch("os.getpgid", side_effect=lambda pid: pid),
    ):
        try:
            mgr.sync(True)
            assert len(procs) == 1
            assert popen_kwargs_list[0].get("start_new_session") is True
            assert mgr.status()["active"] is True

            # Unplug -> polling thread terminates full process group.
            ac_online["val"] = False
            deadline = time.monotonic() + 1.0
            while mgr.status()["active"] and time.monotonic() < deadline:
                time.sleep(0.01)
            assert mgr.status()["active"] is False
            assert (42000, signal.SIGTERM) in killpg_calls

            # Plug back in -> polling thread re-spawns systemd-inhibit.
            ac_online["val"] = True
            deadline = time.monotonic() + 1.0
            while not mgr.status()["active"] and time.monotonic() < deadline:
                time.sleep(0.01)
            assert len(procs) == 2
            assert mgr.status()["active"] is True
        finally:
            thread = mgr._monitor_thread
            mgr.stop()
            if thread is not None:
                assert not thread.is_alive()
            assert (42001, signal.SIGTERM) in killpg_calls


def test_linux_process_group_sigkill_on_timeout():
    import signal
    from services.keep_awake import KeepAwakeManager

    proc = _make_fake_proc(poll_value=None)
    proc.pid = 43000
    proc.wait.side_effect = [subprocess.TimeoutExpired(cmd="systemd-inhibit", timeout=2.0), 0]

    killpg_calls: list[tuple[int, int]] = []
    mgr = KeepAwakeManager(
        system_fn=lambda: "Linux",
        which_fn=lambda name: "/usr/bin/systemd-inhibit" if name == "systemd-inhibit" else None,
        popen_fn=lambda cmd, **kwargs: proc,
        linux_ac_power_fn=lambda: True,
        poll_interval_s=10.0,
    )

    with (
        patch("os.killpg", side_effect=lambda pgid, sig: killpg_calls.append((pgid, sig))),
        patch("os.getpgid", side_effect=lambda pid: pid),
    ):
        mgr.sync(True)
        mgr.stop()

    assert killpg_calls == [(43000, signal.SIGTERM), (43000, signal.SIGKILL)]


def test_linux_unsupported_when_systemd_inhibit_missing():
    from services.keep_awake import KeepAwakeManager

    mgr = KeepAwakeManager(
        system_fn=lambda: "Linux",
        which_fn=lambda name: None,
        linux_ac_power_fn=lambda: True,
    )
    assert mgr.status()["supported"] is False
    mgr.sync(True)
    assert mgr.status()["active"] is False


def test_linux_on_ac_power_helper(tmp_path):
    from services.keep_awake import _linux_on_ac_power

    # Empty directory (desktop without power_supply entries) -> True
    assert _linux_on_ac_power(power_supply_dir=tmp_path) is True

    # AC adapter offline -> False
    ac_dir = tmp_path / "AC0"
    ac_dir.mkdir()
    (ac_dir / "type").write_text("Mains\n")
    (ac_dir / "online").write_text("0\n")
    assert _linux_on_ac_power(power_supply_dir=tmp_path) is False

    # AC adapter online -> True
    (ac_dir / "online").write_text("1\n")
    assert _linux_on_ac_power(power_supply_dir=tmp_path) is True


def test_module_level_helpers_delegate_to_singleton(monkeypatch):
    import services.keep_awake as ka

    mock_mgr = MagicMock()
    mock_mgr.status.return_value = {
        "enabled": True,
        "active": True,
        "supported": True,
        "platform": "Darwin",
    }
    monkeypatch.setattr(ka, "keep_awake_manager", mock_mgr)

    ka.sync_keep_awake(True)
    mock_mgr.sync.assert_called_once_with(True)

    assert ka.get_keep_awake_status()["active"] is True
    mock_mgr.status.assert_called_once()

    ka.stop_keep_awake()
    mock_mgr.stop.assert_called_once()
