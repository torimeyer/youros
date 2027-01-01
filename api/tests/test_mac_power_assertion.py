"""Tests for in-process macOS sleep assertion controller and main.py wiring."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest


def test_read_sleep_policy_honors_dynamic_youros_home_and_key_variants(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from services.mac_power_assertion import (
        POLICY_ALLOW_NORMAL_SLEEP,
        POLICY_KEEP_AWAKE_ON_POWER,
        POLICY_KEEP_AWAKE_WHILE_AGENTS_RUN,
        get_mac_preferences_path,
        read_sleep_policy,
    )

    home_one = tmp_path / "profile_one"
    home_two = tmp_path / "profile_two"
    home_one.mkdir()
    home_two.mkdir()

    monkeypatch.setenv("YOUROS_HOME", str(home_one))
    assert get_mac_preferences_path() == home_one / "mac_preferences.json"
    assert read_sleep_policy() == POLICY_ALLOW_NORMAL_SLEEP

    # Swift camelCase key
    (home_one / "mac_preferences.json").write_text(
        json.dumps({"sleepPolicy": "keep_awake_on_power"}),
        encoding="utf-8",
    )
    assert read_sleep_policy() == POLICY_KEEP_AWAKE_ON_POWER

    # Switching YOUROS_HOME dynamically reads the new profile immediately
    monkeypatch.setenv("YOUROS_HOME", str(home_two))
    (home_two / "mac_preferences.json").write_text(
        json.dumps({"sleep_policy": "keep_awake_while_agents_run"}),
        encoding="utf-8",
    )
    assert read_sleep_policy() == POLICY_KEEP_AWAKE_WHILE_AGENTS_RUN

    # Invalid or corrupt JSON falls back safely to allow_normal_sleep
    (home_two / "mac_preferences.json").write_text("{corrupt", encoding="utf-8")
    assert read_sleep_policy() == POLICY_ALLOW_NORMAL_SLEEP

    (home_two / "mac_preferences.json").write_text(
        json.dumps({"sleepPolicy": "unknown_policy"}),
        encoding="utf-8",
    )
    assert read_sleep_policy() == POLICY_ALLOW_NORMAL_SLEEP


def test_should_hold_sleep_assertion_truth_table() -> None:
    from services.mac_power_assertion import should_hold_sleep_assertion

    # allow_normal_sleep never holds assertion
    assert should_hold_sleep_assertion("allow_normal_sleep", 0, True) is False
    assert should_hold_sleep_assertion("allow_normal_sleep", 3, True) is False
    assert should_hold_sleep_assertion("allow_normal_sleep", 3, False) is False

    # keep_awake_on_power holds only while agents > 0 AND on AC power
    assert should_hold_sleep_assertion("keep_awake_on_power", 0, True) is False
    assert should_hold_sleep_assertion("keep_awake_on_power", 2, True) is True
    assert should_hold_sleep_assertion("keep_awake_on_power", 2, False) is False

    # keep_awake_while_agents_run holds while agents > 0 regardless of power source
    assert should_hold_sleep_assertion("keep_awake_while_agents_run", 0, True) is False
    assert should_hold_sleep_assertion("keep_awake_while_agents_run", 0, False) is False
    assert should_hold_sleep_assertion("keep_awake_while_agents_run", 1, True) is True
    assert should_hold_sleep_assertion("keep_awake_while_agents_run", 1, False) is True

    # Unknown policy fails closed to False
    assert should_hold_sleep_assertion("invalid", 4, True) is False


def test_parse_pmset_and_detect_on_ac_power() -> None:
    import subprocess

    from services.mac_power_assertion import (
        detect_on_ac_power,
        parse_pmset_power_source,
    )

    assert parse_pmset_power_source("Now drawing from 'AC Power'\n -InternalBattery-0 98%") is True
    assert parse_pmset_power_source("Now drawing from 'Battery Power'\n -InternalBattery-0 74%") is False
    assert parse_pmset_power_source("") is False

    # Non-macOS skips pmset
    assert detect_on_ac_power(platform_name="linux") is False

    ac_proc = subprocess.CompletedProcess(
        ["/usr/bin/pmset", "-g", "ps"],
        0,
        stdout="Now drawing from 'AC Power'\n",
        stderr="",
    )
    assert detect_on_ac_power(platform_name="darwin", runner=lambda cmd: ac_proc) is True

    bat_proc = subprocess.CompletedProcess(
        ["/usr/bin/pmset", "-g", "ps"],
        0,
        stdout="Now drawing from 'Battery Power'\n",
        stderr="",
    )
    assert detect_on_ac_power(platform_name="darwin", runner=lambda cmd: bat_proc) is False


class _FakeCaffeinateProcess:
    def __init__(self, cmd: list[str]) -> None:
        self.cmd = cmd
        self.returncode: int | None = None
        self.terminated = False
        self.killed = False
        self.waited = False

    def poll(self) -> int | None:
        return self.returncode

    def terminate(self) -> None:
        self.terminated = True
        self.returncode = -15

    def kill(self) -> None:
        self.killed = True
        self.returncode = -9

    def wait(self, timeout: float | None = None) -> int:
        self.waited = True
        if self.returncode is None:
            self.returncode = 0
        return self.returncode


@pytest.mark.asyncio
async def test_controller_spawns_and_releases_caffeinate_across_transitions() -> None:
    from services.mac_power_assertion import MacPowerAssertionController

    state = {
        "policy": "keep_awake_on_power",
        "agents": 2,
        "ac": True,
    }
    spawned: list[_FakeCaffeinateProcess] = []

    def _spawn(cmd: list[str]) -> _FakeCaffeinateProcess:
        proc = _FakeCaffeinateProcess(cmd)
        spawned.append(proc)
        return proc

    controller = MacPowerAssertionController(
        poll_interval_seconds=0.02,
        policy_reader=lambda: str(state["policy"]),
        running_agents_counter=lambda: int(state["agents"]),
        ac_power_detector=lambda: bool(state["ac"]),
        process_spawner=_spawn,
        platform_name="darwin",
        owner_pid=42424,
    )

    # 1. Agents running on AC power -> spawns caffeinate -i -w <pid>
    held = await controller.evaluate_once()
    assert held is True
    assert controller.is_holding_assertion is True
    assert len(spawned) == 1
    assert spawned[0].cmd == ["/usr/bin/caffeinate", "-i", "-w", "42424"]

    # Repeated tick while still active reuses existing process
    assert await controller.evaluate_once() is True
    assert len(spawned) == 1

    # 2. Switch to battery under keep_awake_on_power -> terminates & reaps immediately
    state["ac"] = False
    assert await controller.evaluate_once() is False
    assert controller.is_holding_assertion is False
    assert spawned[0].terminated is True
    assert spawned[0].waited is True

    # 3. Switch policy to keep_awake_while_agents_run on battery -> spawns again
    state["policy"] = "keep_awake_while_agents_run"
    assert await controller.evaluate_once() is True
    assert len(spawned) == 2

    # 4. Agents finish -> releases immediately
    state["agents"] = 0
    assert await controller.evaluate_once() is False
    assert spawned[1].terminated is True
    assert spawned[1].waited is True

    # 5. Agents start again, then policy changes to allow_normal_sleep -> releases
    state["agents"] = 1
    assert await controller.evaluate_once() is True
    assert len(spawned) == 3
    state["policy"] = "allow_normal_sleep"
    assert await controller.evaluate_once() is False
    assert spawned[2].terminated is True
    assert spawned[2].waited is True

    # 6. Background loop + stop() on shutdown terminates active caffeinate
    state["policy"] = "keep_awake_while_agents_run"
    state["agents"] = 1
    controller.start()
    import asyncio
    await asyncio.sleep(0.05)
    assert controller.is_holding_assertion is True
    assert len(spawned) == 4

    await controller.stop()
    assert controller.is_holding_assertion is False
    assert spawned[3].terminated is True
    assert spawned[3].waited is True


@pytest.mark.asyncio
async def test_controller_never_spawns_on_non_macos() -> None:
    from services.mac_power_assertion import MacPowerAssertionController

    spawned: list[list[str]] = []
    controller = MacPowerAssertionController(
        policy_reader=lambda: "keep_awake_while_agents_run",
        running_agents_counter=lambda: 3,
        ac_power_detector=lambda: True,
        process_spawner=lambda cmd: spawned.append(cmd),
        platform_name="linux",
    )
    assert await controller.evaluate_once() is False
    assert spawned == []


@pytest.mark.asyncio
async def test_fix_audit_watermark_uses_config_ostk_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import config
    import main as main_mod

    custom_ostk = tmp_path / "engine-state" / ".ostk"
    custom_ostk.mkdir(parents=True)
    audit_file = custom_ostk / "audit.jsonl"
    size_file = custom_ostk / "audit.size"
    audit_file.write_bytes(b'{"event":"ok"}\n')
    size_file.write_text("0", encoding="utf-8")

    monkeypatch.setattr(config, "OSTK_DIR", custom_ostk)
    await main_mod.fix_audit_watermark()

    assert int(size_file.read_text(encoding="utf-8").strip()) == audit_file.stat().st_size


@pytest.mark.asyncio
async def test_main_lifespan_starts_and_stops_power_controller_only_outside_pytest_and_standby(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import main as main_mod

    events: list[str] = []

    class _DummyController:
        async def stop(self) -> None:
            events.append("stopped")

    def _fake_start():
        events.append("started")
        return _DummyController()

    async def _bg_started_true(*args, **kwargs) -> bool:
        return True

    async def _bg_started_false(*args, **kwargs) -> bool:
        return False

    # Under pytest (_running_under_pytest() == True): never starts
    monkeypatch.setattr(main_mod, "_running_under_pytest", lambda: True)
    monkeypatch.setattr(main_mod, "is_standby_mode", lambda: True)
    async with main_mod.lifespan(main_mod.app):
        pass
    assert events == []

    # Outside pytest in standby mode: never starts
    monkeypatch.setattr(main_mod, "_running_under_pytest", lambda: False)
    monkeypatch.setattr(main_mod, "is_standby_mode", lambda: True)
    with (
        patch("services.engine_ownership.write_engine_owner_record", return_value={}),
        patch("services.mac_power_assertion.start_mac_power_assertion_monitor", side_effect=_fake_start),
    ):
        async with main_mod.lifespan(main_mod.app):
            pass
    assert events == []

    # Outside pytest and not standby, when another engine holds background_work.lock: never starts
    monkeypatch.setattr(main_mod, "_running_under_pytest", lambda: False)
    monkeypatch.setattr(main_mod, "is_standby_mode", lambda: False)
    monkeypatch.setattr(main_mod, "_start_autonomous_background_work", _bg_started_false)
    with (
        patch("services.engine_ownership.write_engine_owner_record", return_value={}),
        patch("services.mac_power_assertion.start_mac_power_assertion_monitor", side_effect=_fake_start),
    ):
        async with main_mod.lifespan(main_mod.app):
            pass
    assert events == []

    # Outside pytest and not standby with background work started: starts on boot and stops on shutdown
    monkeypatch.setattr(main_mod, "_running_under_pytest", lambda: False)
    monkeypatch.setattr(main_mod, "is_standby_mode", lambda: False)
    monkeypatch.setattr(main_mod, "_start_autonomous_background_work", _bg_started_true)
    with (
        patch("services.engine_ownership.write_engine_owner_record", return_value={}),
        patch("services.mac_power_assertion.start_mac_power_assertion_monitor", side_effect=_fake_start),
    ):
        async with main_mod.lifespan(main_mod.app):
            assert events == ["started"]
    assert events == ["started", "stopped"]
