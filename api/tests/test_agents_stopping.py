"""Deterministic unit tests for process-group termination in routers.agents_stopping."""

from __future__ import annotations

import asyncio
import signal
import threading
from typing import Any

import pytest

from routers import agents
from routers import agents_stopping


async def _drain_stopping_tasks() -> None:
    """Await any background _ensure_dead / _ensure_dead_pid tasks spawned in this loop."""
    pending = [
        task
        for task in asyncio.all_tasks()
        if task is not asyncio.current_task()
        and getattr(task.get_coro(), "__qualname__", "").endswith(
            ("_ensure_dead", "_ensure_dead_pid")
        )
    ]
    if pending:
        await asyncio.gather(*pending)


class _ExitingAsyncProc:
    """Fake process whose wait() resolves cleanly right after terminate()."""

    def __init__(self, pid: int = 42424, *, fail_terminate: bool = False) -> None:
        self.pid = pid
        self.returncode: int | None = None
        self.fail_terminate = fail_terminate
        self.terminated = False
        self.killed = False

    def terminate(self) -> None:
        if self.fail_terminate:
            raise ProcessLookupError("No such process")
        self.terminated = True
        self.returncode = -15

    def kill(self) -> None:
        self.killed = True
        self.returncode = -9

    async def wait(self) -> int:
        if self.returncode is None:
            self.returncode = 0
        return self.returncode


class _StubbornAsyncProc:
    """Fake process that traps SIGTERM and only exits once kill() is called."""

    def __init__(self, pid: int = 42424) -> None:
        self.pid = pid
        self.returncode: int | None = None
        self.terminated = False
        self.killed = False
        self._exit_event = asyncio.Event()

    def terminate(self) -> None:
        self.terminated = True

    def kill(self) -> None:
        self.killed = True
        self.returncode = -9
        self._exit_event.set()

    async def wait(self) -> int:
        await self._exit_event.wait()
        return self.returncode if self.returncode is not None else -9


class _StubbornSyncProcWithoutKill:
    """Fake sync-wait handle without .kill(), exercising executor wait + force_kill_pid."""

    def __init__(self, pid: int = 42424) -> None:
        self.pid = pid
        self.returncode: int | None = None
        self.terminated = False
        self.exit_gate = threading.Event()

    def terminate(self) -> None:
        self.terminated = True

    def wait(self) -> int:
        self.exit_gate.wait(timeout=2.0)
        return -9


def test_reexport_parity_on_routers_agents() -> None:
    """routers.agents must re-export the stopping helpers identically."""
    assert agents.agents_stopping is agents_stopping
    assert (
        agents._terminate_with_sigkill_fallback
        is agents_stopping._terminate_with_sigkill_fallback
    )
    assert (
        agents._terminate_pid_with_sigkill_fallback
        is agents_stopping._terminate_pid_with_sigkill_fallback
    )


@pytest.mark.asyncio
async def test_terminate_with_sigkill_fallback_returns_false_when_both_fail(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pg_signals: list[tuple[int | None, int]] = []
    monkeypatch.setattr(agents.process_control, "is_windows", lambda: False)
    monkeypatch.setattr(agents, "_get_child_pgid", lambda pid: 55001)

    def _fake_signal_pgid(pgid: int | None, sig: int) -> bool:
        pg_signals.append((pgid, sig))
        return False

    monkeypatch.setattr(agents, "_signal_pgid", _fake_signal_pgid)

    proc = _ExitingAsyncProc(pid=42424, fail_terminate=True)
    signalled = await agents_stopping._terminate_with_sigkill_fallback(proc)

    assert signalled is False
    assert proc.terminated is False
    assert proc.killed is False
    assert pg_signals == [(55001, signal.SIGTERM)]


@pytest.mark.asyncio
async def test_terminate_with_sigkill_fallback_sends_sigterm_and_sweeps_pgid_after_exit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pg_signals: list[tuple[int | None, int]] = []
    monkeypatch.setattr(agents.process_control, "is_windows", lambda: False)
    monkeypatch.setattr(agents, "CANCEL_SIGKILL_GRACE_SECONDS", 0.5)
    monkeypatch.setattr(agents, "_get_child_pgid", lambda pid: 55002 if pid == 42424 else None)

    def _fake_signal_pgid(pgid: int | None, sig: int) -> bool:
        pg_signals.append((pgid, sig))
        return True

    monkeypatch.setattr(agents, "_signal_pgid", _fake_signal_pgid)

    proc = _ExitingAsyncProc(pid=42424)
    signalled = await agents_stopping._terminate_with_sigkill_fallback(proc)
    assert signalled is True
    assert proc.terminated is True

    await _drain_stopping_tasks()

    assert proc.killed is False
    assert pg_signals == [
        (55002, signal.SIGTERM),
        (55002, signal.SIGKILL),
    ]


@pytest.mark.asyncio
async def test_terminate_with_sigkill_fallback_escalates_to_proc_kill_and_pgid_sigkill_on_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pg_signals: list[tuple[int | None, int]] = []
    monkeypatch.setattr(agents.process_control, "is_windows", lambda: False)
    monkeypatch.setattr(agents, "CANCEL_SIGKILL_GRACE_SECONDS", 0.02)
    monkeypatch.setattr(agents, "_get_child_pgid", lambda pid: 55003)

    def _fake_signal_pgid(pgid: int | None, sig: int) -> bool:
        pg_signals.append((pgid, sig))
        return True

    monkeypatch.setattr(agents, "_signal_pgid", _fake_signal_pgid)

    proc = _StubbornAsyncProc(pid=42424)
    signalled = await agents_stopping._terminate_with_sigkill_fallback(proc)
    assert signalled is True
    assert proc.terminated is True

    await _drain_stopping_tasks()

    assert proc.killed is True
    assert pg_signals == [
        (55003, signal.SIGTERM),
        (55003, signal.SIGKILL),
    ]


@pytest.mark.asyncio
async def test_terminate_with_sigkill_fallback_falls_back_to_force_kill_pid_when_no_kill_method(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pg_signals: list[tuple[int | None, int]] = []
    force_killed: list[int] = []
    monkeypatch.setattr(agents.process_control, "is_windows", lambda: False)
    monkeypatch.setattr(agents, "CANCEL_SIGKILL_GRACE_SECONDS", 0.02)
    monkeypatch.setattr(agents, "_get_child_pgid", lambda pid: 55004)

    proc = _StubbornSyncProcWithoutKill(pid=42424)

    def _fake_signal_pgid(pgid: int | None, sig: int) -> bool:
        pg_signals.append((pgid, sig))
        return True

    def _fake_force_kill(pid: int) -> None:
        force_killed.append(pid)
        proc.exit_gate.set()

    monkeypatch.setattr(agents, "_signal_pgid", _fake_signal_pgid)
    monkeypatch.setattr(agents.process_control, "force_kill_pid", _fake_force_kill)

    signalled = await agents_stopping._terminate_with_sigkill_fallback(proc)
    assert signalled is True
    assert proc.terminated is True

    await _drain_stopping_tasks()

    assert force_killed == [42424]
    assert pg_signals == [
        (55004, signal.SIGTERM),
        (55004, signal.SIGKILL),
    ]


@pytest.mark.asyncio
async def test_terminate_with_sigkill_fallback_windows_delegation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    delegated_pids: list[int] = []

    async def _fake_terminate_pid(pid: int) -> bool:
        delegated_pids.append(pid)
        return True

    monkeypatch.setattr(agents.process_control, "is_windows", lambda: True)
    monkeypatch.setattr(agents, "_terminate_pid_with_sigkill_fallback", _fake_terminate_pid)

    exited_proc = _ExitingAsyncProc(pid=42424)
    exited_proc.returncode = 0
    assert await agents_stopping._terminate_with_sigkill_fallback(exited_proc) is False
    assert delegated_pids == []

    live_proc = _ExitingAsyncProc(pid=42424)
    assert await agents_stopping._terminate_with_sigkill_fallback(live_proc) is True
    assert delegated_pids == [42424]
    assert live_proc.terminated is False


@pytest.mark.asyncio
async def test_terminate_pid_with_sigkill_fallback_guards_invalid_or_dead_pids(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    alive_checks: list[int] = []

    def _fake_alive(pid: int) -> bool:
        alive_checks.append(pid)
        return False

    monkeypatch.setattr(agents, "_is_pid_alive", _fake_alive)

    assert await agents_stopping._terminate_pid_with_sigkill_fallback(0) is False
    assert await agents_stopping._terminate_pid_with_sigkill_fallback(-7) is False
    assert alive_checks == []

    assert await agents_stopping._terminate_pid_with_sigkill_fallback(42424) is False
    assert alive_checks == [42424]

    # Alive at probe time, but vanishes before either pgid or pid signal lands.
    monkeypatch.setattr(agents, "_is_pid_alive", lambda pid: True)
    monkeypatch.setattr(agents, "_get_child_pgid", lambda pid: 66001)
    monkeypatch.setattr(agents, "_signal_pgid", lambda pgid, sig: False)

    def _missing_terminate(pid: int) -> None:
        raise ProcessLookupError("already exited")

    monkeypatch.setattr(agents.process_control, "terminate_pid", _missing_terminate)
    assert await agents_stopping._terminate_pid_with_sigkill_fallback(42424) is False


@pytest.mark.asyncio
async def test_terminate_pid_with_sigkill_fallback_sweeps_pgid_when_pid_exits_within_grace(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state: dict[str, Any] = {"alive": True}
    pg_signals: list[tuple[int | None, int]] = []
    terminated_pids: list[int] = []
    force_killed_pids: list[int] = []

    monkeypatch.setattr(agents, "CANCEL_SIGKILL_GRACE_SECONDS", 0.5)
    monkeypatch.setattr(agents, "_is_pid_alive", lambda pid: bool(state["alive"]))
    monkeypatch.setattr(agents, "_get_child_pgid", lambda pid: 66002)

    def _fake_signal_pgid(pgid: int | None, sig: int) -> bool:
        pg_signals.append((pgid, sig))
        return True

    def _fake_terminate_pid(pid: int) -> None:
        terminated_pids.append(pid)
        state["alive"] = False

    monkeypatch.setattr(agents, "_signal_pgid", _fake_signal_pgid)
    monkeypatch.setattr(agents.process_control, "terminate_pid", _fake_terminate_pid)
    monkeypatch.setattr(
        agents.process_control,
        "force_kill_pid",
        lambda pid: force_killed_pids.append(pid),
    )

    signalled = await agents_stopping._terminate_pid_with_sigkill_fallback(42424)
    assert signalled is True

    await _drain_stopping_tasks()

    assert terminated_pids == [42424]
    assert force_killed_pids == []
    assert pg_signals == [
        (66002, signal.SIGTERM),
        (66002, signal.SIGKILL),
    ]


@pytest.mark.asyncio
async def test_terminate_pid_with_sigkill_fallback_escalates_to_force_kill_and_sigkill_on_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pg_signals: list[tuple[int | None, int]] = []
    terminated_pids: list[int] = []
    force_killed_pids: list[int] = []

    monkeypatch.setattr(agents, "CANCEL_SIGKILL_GRACE_SECONDS", 0.02)
    monkeypatch.setattr(agents, "_is_pid_alive", lambda pid: True)
    monkeypatch.setattr(agents, "_get_child_pgid", lambda pid: 66003)

    def _fake_signal_pgid(pgid: int | None, sig: int) -> bool:
        pg_signals.append((pgid, sig))
        return True

    monkeypatch.setattr(agents, "_signal_pgid", _fake_signal_pgid)
    monkeypatch.setattr(
        agents.process_control,
        "terminate_pid",
        lambda pid: terminated_pids.append(pid),
    )
    monkeypatch.setattr(
        agents.process_control,
        "force_kill_pid",
        lambda pid: force_killed_pids.append(pid),
    )

    signalled = await agents_stopping._terminate_pid_with_sigkill_fallback(42424)
    assert signalled is True

    await _drain_stopping_tasks()

    assert terminated_pids == [42424]
    assert force_killed_pids == [42424]
    assert pg_signals == [
        (66003, signal.SIGTERM),
        (66003, signal.SIGKILL),
    ]
