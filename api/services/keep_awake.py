"""Cross-platform keep-awake-while-plugged-in manager.

Keeps the host computer reachable from paired phones while plugged into AC
power without preventing the display from sleeping/locking or stopping a
laptop from sleeping on battery.

- macOS: ``caffeinate -s -w <pid>`` (system sleep prevented only on AC power;
  exits automatically if the backend process dies).
- Windows: ``SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)``
  when ``GetSystemPowerStatus().ACLineStatus == 1``, released otherwise.
- Linux: ``systemd-inhibit --what=sleep ... sleep infinity`` while AC power is
  online (checked via ``/sys/class/power_supply/*/online``).
"""

from __future__ import annotations

import logging
import os
import platform
import shutil
import signal
import subprocess
import threading
from pathlib import Path
from typing import Callable, Optional

logger = logging.getLogger(__name__)

ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001

_MAC_CAFFEINATE_FALLBACK = "/usr/bin/caffeinate"
_LINUX_POWER_SUPPLY_DIR = Path("/sys/class/power_supply")
_LINUX_INHIBIT_WHY = "Keep yourOS reachable from paired phone while plugged in"
_DEFAULT_AC_POLL_INTERVAL_S = 30.0


def _linux_on_ac_power(power_supply_dir: Path = _LINUX_POWER_SUPPLY_DIR) -> bool:
    """Return True if Linux reports AC power online, or True on desktops without supplies."""
    try:
        if not power_supply_dir.exists() or not power_supply_dir.is_dir():
            return True
        online_files = list(power_supply_dir.glob("*/online"))
        if not online_files:
            return True
        for online_file in online_files:
            try:
                if online_file.read_text(encoding="utf-8").strip() == "1":
                    return True
            except OSError:
                continue
        return False
    except OSError:
        return True


def _windows_on_ac_power() -> bool:
    """Return True if Windows reports AC power online (ACLineStatus == 1)."""
    try:
        import ctypes

        class _SystemPowerStatus(ctypes.Structure):
            _fields_ = [
                ("ACLineStatus", ctypes.c_byte),
                ("BatteryFlag", ctypes.c_byte),
                ("BatteryLifePercent", ctypes.c_byte),
                ("SystemStatusFlag", ctypes.c_byte),
                ("BatteryLifeTime", ctypes.c_ulong),
                ("BatteryFullLifeTime", ctypes.c_ulong),
            ]

        status = _SystemPowerStatus()
        ok = ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(status))
        return bool(ok and status.ACLineStatus == 1)
    except Exception:
        return False


def _windows_set_execution_state(flags: int) -> int:
    """Call Win32 SetThreadExecutionState."""
    import ctypes

    return int(ctypes.windll.kernel32.SetThreadExecutionState(flags))


class KeepAwakeManager:
    """Thread-safe, idempotent cross-platform keep-awake controller."""

    def __init__(
        self,
        *,
        system_fn: Callable[[], str] = platform.system,
        which_fn: Callable[[str], Optional[str]] = shutil.which,
        popen_fn: Callable[..., subprocess.Popen] = subprocess.Popen,
        path_exists_fn: Callable[[str], bool] = os.path.exists,
        linux_ac_power_fn: Callable[[], bool] = _linux_on_ac_power,
        win_ac_power_fn: Callable[[], bool] = _windows_on_ac_power,
        win_set_state_fn: Callable[[int], int] = _windows_set_execution_state,
        poll_interval_s: float = _DEFAULT_AC_POLL_INTERVAL_S,
    ) -> None:
        self._lock = threading.Lock()
        self._system_fn = system_fn
        self._which_fn = which_fn
        self._popen_fn = popen_fn
        self._path_exists_fn = path_exists_fn
        self._linux_ac_power_fn = linux_ac_power_fn
        self._win_ac_power_fn = win_ac_power_fn
        self._win_set_state_fn = win_set_state_fn
        self._poll_interval_s = max(0.01, float(poll_interval_s))

        self._enabled: bool = False
        self._proc: Optional[subprocess.Popen] = None
        self._win_active: bool = False
        self._monitor_stop: Optional[threading.Event] = None
        self._monitor_thread: Optional[threading.Thread] = None

    def _resolve_binary(self) -> Optional[str]:
        sys_name = self._system_fn()
        if sys_name == "Darwin":
            found = self._which_fn("caffeinate")
            if found:
                return found
            if self._path_exists_fn(_MAC_CAFFEINATE_FALLBACK):
                return _MAC_CAFFEINATE_FALLBACK
            return None
        if sys_name == "Linux":
            return self._which_fn("systemd-inhibit")
        return None

    def _is_supported(self) -> bool:
        sys_name = self._system_fn()
        if sys_name == "Windows":
            return True
        if sys_name in ("Darwin", "Linux"):
            return self._resolve_binary() is not None
        return False

    def _proc_running(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def _terminate_proc_locked(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is None:
            return
        if proc.poll() is not None:
            return
        use_pgid = False
        pgid: Optional[int] = None
        if self._system_fn() == "Linux" and hasattr(os, "killpg"):
            raw_pid = getattr(proc, "pid", None)
            if isinstance(raw_pid, int) and not isinstance(raw_pid, bool) and raw_pid > 0:
                try:
                    resolved_pgid = os.getpgid(raw_pid) if hasattr(os, "getpgid") else raw_pid
                except OSError:
                    resolved_pgid = raw_pid
                own_pgrp = os.getpgrp() if hasattr(os, "getpgrp") else None
                if resolved_pgid > 0 and resolved_pgid != own_pgrp:
                    pgid = resolved_pgid
                    use_pgid = True

        try:
            if use_pgid and pgid is not None:
                try:
                    os.killpg(pgid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
                except OSError:
                    proc.terminate()
                try:
                    proc.wait(timeout=2.0)
                except subprocess.TimeoutExpired:
                    try:
                        os.killpg(pgid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    except OSError:
                        proc.kill()
                    try:
                        proc.wait(timeout=2.0)
                    except Exception:
                        pass
            else:
                proc.terminate()
                try:
                    proc.wait(timeout=2.0)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    try:
                        proc.wait(timeout=2.0)
                    except Exception:
                        pass
        except Exception as exc:
            logger.debug("KeepAwakeManager failed to stop child process cleanly: %s", exc)

    def _release_windows_locked(self) -> None:
        if not self._win_active:
            return
        try:
            self._win_set_state_fn(ES_CONTINUOUS)
        except Exception as exc:
            logger.debug("KeepAwakeManager failed to clear Windows execution state: %s", exc)
        self._win_active = False

    def _apply_locked(self, sys_name: str) -> None:
        if sys_name == "Darwin":
            binary = self._resolve_binary()
            if not binary or self._proc_running():
                return
            self._proc = self._popen_fn(
                [binary, "-s", "-w", str(os.getpid())],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return

        if sys_name == "Windows":
            on_ac = bool(self._win_ac_power_fn())
            if on_ac:
                if not self._win_active:
                    self._win_set_state_fn(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)
                    self._win_active = True
            else:
                self._release_windows_locked()
            return

        if sys_name == "Linux":
            binary = self._resolve_binary()
            if not binary:
                return
            on_ac = bool(self._linux_ac_power_fn())
            if on_ac:
                if not self._proc_running():
                    self._proc = self._popen_fn(
                        [
                            binary,
                            "--what=sleep",
                            "--who=yourOS",
                            f"--why={_LINUX_INHIBIT_WHY}",
                            "--mode=block",
                            "sleep",
                            "infinity",
                        ],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        start_new_session=True,
                    )
            else:
                self._terminate_proc_locked()

    def _start_monitor_locked(self) -> None:
        if self._monitor_thread is not None and self._monitor_thread.is_alive():
            return
        stop_event = threading.Event()
        self._monitor_stop = stop_event
        thread = threading.Thread(
            target=self._monitor_loop,
            args=(stop_event,),
            name="keep-awake-ac-monitor",
            daemon=True,
        )
        self._monitor_thread = thread
        thread.start()

    def _monitor_loop(self, stop_event: threading.Event) -> None:
        while not stop_event.wait(self._poll_interval_s):
            with self._lock:
                if not self._enabled or stop_event.is_set():
                    return
                try:
                    self._apply_locked(self._system_fn())
                except Exception as exc:
                    logger.debug("KeepAwakeManager AC power poll failed: %s", exc)

    def sync(self, enabled: bool) -> dict:
        """Synchronize the OS keep-awake assertion with the desired enabled state."""
        desired = bool(enabled)
        monitor_to_join: Optional[threading.Thread] = None
        with self._lock:
            self._enabled = desired
            sys_name = self._system_fn()

            if not desired:
                if self._monitor_stop is not None:
                    self._monitor_stop.set()
                    self._monitor_stop = None
                monitor_to_join = self._monitor_thread
                self._monitor_thread = None
                self._terminate_proc_locked()
                self._release_windows_locked()
                result = self._status_locked()
            else:
                self._apply_locked(sys_name)
                if sys_name in ("Windows", "Linux") and self._is_supported():
                    self._start_monitor_locked()
                result = self._status_locked()

        if (
            monitor_to_join is not None
            and monitor_to_join is not threading.current_thread()
            and monitor_to_join.is_alive()
        ):
            monitor_to_join.join(timeout=2.0)

        return result

    def stop(self) -> None:
        """Release any active assertion and mark disabled."""
        self.sync(False)

    def _status_locked(self) -> dict:
        sys_name = self._system_fn()
        if sys_name == "Windows":
            active = self._win_active
        else:
            active = self._proc_running()
        return {
            "enabled": self._enabled,
            "active": active,
            "supported": self._is_supported(),
            "platform": sys_name,
        }

    def status(self) -> dict:
        """Return current keep-awake status dictionary."""
        with self._lock:
            return self._status_locked()


keep_awake_manager = KeepAwakeManager()


def sync_keep_awake(enabled: bool) -> dict:
    """Sync the global KeepAwakeManager singleton with enabled."""
    return keep_awake_manager.sync(enabled)


def get_keep_awake_status() -> dict:
    """Return status dict from the global KeepAwakeManager singleton."""
    return keep_awake_manager.status()


def stop_keep_awake() -> None:
    """Stop the global KeepAwakeManager singleton."""
    keep_awake_manager.stop()
