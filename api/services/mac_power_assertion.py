"""In-process macOS idle-sleep assertion controller for active agent runs.

Reads ``youros_home() / "mac_preferences.json"`` dynamically so runtime profile
changes and user preference toggles take effect without restarting the engine.
When policy allows and agents are actively running on macOS, holds an idle-sleep
assertion via ``/usr/bin/caffeinate -i -w <engine_pid>`` and terminates/reaps
the child immediately when work finishes, power source changes, policy switches
to ``allow_normal_sleep``, or FastAPI shuts down.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable, Optional

from services.youros_paths import youros_home

MAC_PREFERENCES_FILENAME = "mac_preferences.json"

POLICY_ALLOW_NORMAL_SLEEP = "allow_normal_sleep"
POLICY_KEEP_AWAKE_ON_POWER = "keep_awake_on_power"
POLICY_KEEP_AWAKE_WHILE_AGENTS_RUN = "keep_awake_while_agents_run"

VALID_SLEEP_POLICIES = frozenset(
    {
        POLICY_ALLOW_NORMAL_SLEEP,
        POLICY_KEEP_AWAKE_ON_POWER,
        POLICY_KEEP_AWAKE_WHILE_AGENTS_RUN,
    }
)

CAFFEINATE_BINARY = "/usr/bin/caffeinate"
PMSET_BINARY = "/usr/bin/pmset"
DEFAULT_POLL_INTERVAL_SECONDS = 10.0


def get_mac_preferences_path() -> Path:
    """Return ``mac_preferences.json`` inside the active ``youros_home()``."""
    return youros_home() / MAC_PREFERENCES_FILENAME


def read_sleep_policy(prefs_path: Optional[Path] = None) -> str:
    """Read the user's configured sleep policy, defaulting to allow_normal_sleep."""
    target = Path(prefs_path) if prefs_path is not None else get_mac_preferences_path()
    if not target.is_file():
        return POLICY_ALLOW_NORMAL_SLEEP
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return POLICY_ALLOW_NORMAL_SLEEP
    if not isinstance(data, dict):
        return POLICY_ALLOW_NORMAL_SLEEP

    raw = data.get("sleepPolicy")
    if raw is None:
        raw = data.get("sleep_policy")
    if not isinstance(raw, str):
        return POLICY_ALLOW_NORMAL_SLEEP
    cleaned = raw.strip().lower()
    if cleaned in VALID_SLEEP_POLICIES:
        return cleaned
    return POLICY_ALLOW_NORMAL_SLEEP


def should_hold_sleep_assertion(
    policy: str,
    running_agents: int,
    on_ac_power: bool,
) -> bool:
    """Return True when the engine should hold a macOS idle-sleep assertion."""
    agents = max(0, int(running_agents or 0))
    if agents <= 0:
        return False
    normalized = (policy or "").strip().lower()
    if normalized == POLICY_KEEP_AWAKE_WHILE_AGENTS_RUN:
        return True
    if normalized == POLICY_KEEP_AWAKE_ON_POWER:
        return bool(on_ac_power)
    return False


def parse_pmset_power_source(output: str) -> bool:
    """Return True when ``pmset -g ps`` output reports AC power."""
    return "ac power" in (output or "").lower()


def detect_on_ac_power(
    *,
    platform_name: Optional[str] = None,
    runner: Optional[Callable[[list[str]], Any]] = None,
) -> bool:
    """Check whether this Mac is currently running on AC wall power."""
    plat = platform_name if platform_name is not None else sys.platform
    if plat != "darwin":
        return False
    cmd = [PMSET_BINARY, "-g", "ps"]
    try:
        if runner is not None:
            result = runner(cmd)
        else:
            result = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=3.0,
                check=False,
            )
        if getattr(result, "returncode", 1) != 0:
            return False
        stdout = str(getattr(result, "stdout", "") or "")
        return parse_pmset_power_source(stdout)
    except Exception:
        return False


def _default_count_running_agents() -> int:
    try:
        from routers.menubar import _count_running_agents

        return int(_count_running_agents() or 0)
    except Exception:
        return 0


def _default_spawn_caffeinate(cmd: list[str]) -> subprocess.Popen[bytes]:
    return subprocess.Popen(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


class MacPowerAssertionController:
    """Background monitor managing an in-process caffeinate child for active agents."""

    def __init__(
        self,
        *,
        poll_interval_seconds: float = DEFAULT_POLL_INTERVAL_SECONDS,
        policy_reader: Optional[Callable[[], str]] = None,
        running_agents_counter: Optional[Callable[[], int]] = None,
        ac_power_detector: Optional[Callable[[], bool]] = None,
        process_spawner: Optional[Callable[[list[str]], Any]] = None,
        platform_name: Optional[str] = None,
        owner_pid: Optional[int] = None,
    ) -> None:
        self._poll_interval = max(0.01, float(poll_interval_seconds))
        self._policy_reader = policy_reader or read_sleep_policy
        self._agents_counter = running_agents_counter or _default_count_running_agents
        self._ac_detector = ac_power_detector or detect_on_ac_power
        self._spawner = process_spawner or _default_spawn_caffeinate
        self._platform_name = platform_name
        self._owner_pid = int(owner_pid) if owner_pid is not None else os.getpid()
        self._proc: Any = None
        self._task: Optional[asyncio.Task[None]] = None
        self._stop_event: Optional[asyncio.Event] = None

    @staticmethod
    def _is_proc_alive(proc: Any) -> bool:
        if proc is None:
            return False
        poll_fn = getattr(proc, "poll", None)
        if callable(poll_fn):
            try:
                return poll_fn() is None
            except Exception:
                return False
        return getattr(proc, "returncode", None) is None

    @property
    def is_holding_assertion(self) -> bool:
        return self._is_proc_alive(self._proc)

    @property
    def is_running(self) -> bool:
        return self._task is not None and not self._task.done()

    async def _release_assertion(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is None:
            return

        if self._is_proc_alive(proc):
            try:
                proc.terminate()
            except Exception:
                pass

        wait_fn = getattr(proc, "wait", None)
        if wait_fn is None:
            return
        if asyncio.iscoroutinefunction(wait_fn):
            try:
                await asyncio.wait_for(wait_fn(), timeout=2.0)
            except asyncio.TimeoutError:
                try:
                    proc.kill()
                except Exception:
                    pass
                try:
                    await asyncio.wait_for(wait_fn(), timeout=2.0)
                except Exception:
                    pass
            except Exception:
                pass
            return

        def _wait_sync() -> None:
            try:
                wait_fn(timeout=2.0)
            except subprocess.TimeoutExpired:
                try:
                    proc.kill()
                except Exception:
                    pass
                try:
                    wait_fn(timeout=2.0)
                except Exception:
                    pass
            except TypeError:
                try:
                    wait_fn()
                except Exception:
                    pass
            except Exception:
                pass

        await asyncio.to_thread(_wait_sync)

    async def evaluate_once(self) -> bool:
        """Run one sleep-assertion reconciliation tick and return True if held."""
        plat = self._platform_name if self._platform_name is not None else sys.platform
        if plat != "darwin":
            await self._release_assertion()
            return False

        try:
            policy = self._policy_reader()
        except Exception:
            policy = POLICY_ALLOW_NORMAL_SLEEP

        try:
            running_agents = int(self._agents_counter() or 0)
        except Exception:
            running_agents = 0

        on_ac = False
        if policy == POLICY_KEEP_AWAKE_ON_POWER and running_agents > 0:
            try:
                on_ac = bool(await asyncio.to_thread(self._ac_detector))
            except Exception:
                on_ac = False

        want_assertion = should_hold_sleep_assertion(policy, running_agents, on_ac)

        if self._proc is not None and not self._is_proc_alive(self._proc):
            self._proc = None

        if want_assertion:
            if self._proc is None:
                cmd = [CAFFEINATE_BINARY, "-i", "-w", str(self._owner_pid)]
                try:
                    self._proc = self._spawner(cmd)
                except Exception:
                    self._proc = None
                    return False
            return self.is_holding_assertion

        if self._proc is not None:
            await self._release_assertion()
        return False

    async def _run_loop(self) -> None:
        stop_event = self._stop_event
        try:
            while stop_event is not None and not stop_event.is_set():
                await self.evaluate_once()
                try:
                    await asyncio.wait_for(stop_event.wait(), timeout=self._poll_interval)
                except asyncio.TimeoutError:
                    continue
        except asyncio.CancelledError:
            raise
        finally:
            await self._release_assertion()

    def start(self) -> asyncio.Task[None]:
        """Start the background monitor task on the active asyncio loop."""
        if self._task is not None and not self._task.done():
            return self._task
        self._stop_event = asyncio.Event()
        self._task = asyncio.create_task(self._run_loop())
        return self._task

    async def stop(self) -> None:
        """Stop the background monitor task and reap any active caffeinate child."""
        if self._stop_event is not None:
            self._stop_event.set()
        task = self._task
        self._task = None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            except Exception:
                pass
        await self._release_assertion()


_active_controller: Optional[MacPowerAssertionController] = None


def get_mac_power_assertion_controller() -> Optional[MacPowerAssertionController]:
    """Return the active module-level power assertion controller if started."""
    return _active_controller


def start_mac_power_assertion_monitor(
    *,
    poll_interval_seconds: float = DEFAULT_POLL_INTERVAL_SECONDS,
) -> MacPowerAssertionController:
    """Create and start the singleton MacPowerAssertionController."""
    global _active_controller
    if _active_controller is not None and _active_controller.is_running:
        return _active_controller
    controller = MacPowerAssertionController(
        poll_interval_seconds=poll_interval_seconds,
    )
    controller.start()
    _active_controller = controller
    return controller


async def stop_mac_power_assertion_monitor() -> None:
    """Stop and clear the singleton MacPowerAssertionController."""
    global _active_controller
    controller = _active_controller
    _active_controller = None
    if controller is not None:
        await controller.stop()
