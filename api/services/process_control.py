"""Cross-platform process liveness, parent inspection, and tree termination.

Eliminates POSIX-only ``os.kill(pid, 0)`` (which sends ``CTRL_C_EVENT`` on
Windows), ``signal.SIGKILL``, ``os.getpgid`` / ``os.killpg``, and ``ps`` /
``pgrep`` shell calls.
"""

from __future__ import annotations

import ctypes
import errno
import os
import signal
import subprocess
import sys
import time
from typing import Optional

_STILL_ACTIVE = 259
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_ERROR_ACCESS_DENIED = 5


def is_windows() -> bool:
    """One switch for every caller, so tests can patch a single function."""
    return sys.platform == "win32"


def _kernel32():
    """kernel32 with 64-bit-safe handle types and a reliable last-error value."""
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
    k32.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
    k32.OpenProcess.restype = ctypes.c_void_p
    k32.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
    k32.GetExitCodeProcess.restype = ctypes.c_int
    k32.CloseHandle.argtypes = [ctypes.c_void_p]
    return k32


def _windows_pid_state(pid: int) -> str:
    """``alive``, ``gone``, or ``denied`` (exists but belongs to someone else)."""
    if pid <= 0:
        return "gone"
    kernel32 = _kernel32()
    handle = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        denied = ctypes.get_last_error() == _ERROR_ACCESS_DENIED
        return "denied" if denied else "gone"
    try:
        exit_code = ctypes.c_ulong(0)
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
            return "gone"
        return "alive" if exit_code.value == _STILL_ACTIVE else "gone"
    finally:
        kernel32.CloseHandle(handle)


def is_pid_alive(pid: Optional[int]) -> bool:
    """Return True if ``pid`` refers to a currently running OS process."""
    if pid is None or isinstance(pid, bool):
        return False
    try:
        pid_int = int(pid)
    except (TypeError, ValueError):
        return False
    if pid_int <= 0:
        return False

    if is_windows():
        return _windows_pid_state(pid_int) != "gone"

    try:
        os.kill(pid_int, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError as exc:
        return exc.errno == errno.EPERM


def probe_pid(pid: int) -> None:
    """``os.kill(pid, 0)`` with the same outcomes on every OS.

    Returns when the process exists, raises ``ProcessLookupError`` when it is
    gone and ``PermissionError`` when it belongs to someone else. Callers that
    treat those cases differently use this; the rest use ``is_pid_alive``.
    """
    if not is_windows():
        os.kill(pid, 0)
        return
    state = _windows_pid_state(pid)
    if state == "gone":
        raise ProcessLookupError(errno.ESRCH, "No such process")
    if state == "denied":
        raise PermissionError(errno.EPERM, "Operation not permitted")


def terminate_pid(pid: int) -> None:
    """``os.kill(pid, SIGTERM)``. On Windows there is no polite signal for a
    background process, and ``os.kill`` would end only the one process, so the
    whole process tree is ended instead. Raises the same errors as ``os.kill``.
    """
    if not is_windows():
        os.kill(pid, signal.SIGTERM)
        return
    _windows_end_tree(pid)


def force_kill_pid(pid: int) -> None:
    """``os.kill(pid, SIGKILL)``, or ending the whole process tree on Windows."""
    if not is_windows():
        os.kill(pid, signal.SIGKILL)
        return
    _windows_end_tree(pid)


def _windows_end_tree(pid: int) -> None:
    if not is_pid_alive(pid):
        raise ProcessLookupError(errno.ESRCH, "No such process")
    if not kill_process_tree_sync(pid):
        raise PermissionError(errno.EPERM, "Could not end process")


def detached_subprocess_kwargs(platform_name: Optional[str] = None) -> dict:
    """Return subprocess kwargs isolating a background child from console signals."""
    effective = platform_name or sys.platform
    if effective == "win32":
        create_group = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
        no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        return {"creationflags": create_group | no_window}
    return {"start_new_session": True}


def get_parent_pid(pid: int) -> Optional[int]:
    """Return the parent PID of ``pid``, or None if unavailable."""
    if is_windows():
        try:
            res = subprocess.run(
                [
                    "powershell.exe",
                    "-NoProfile",
                    "-NonInteractive",
                    "-Command",
                    f"(Get-CimInstance Win32_Process -Filter 'ProcessId = {int(pid)}').ParentProcessId",
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=4,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            val = (res.stdout or "").strip()
            return int(val) if val.isdigit() else None
        except Exception:
            return None

    try:
        res = subprocess.run(
            ["ps", "-p", str(int(pid)), "-o", "ppid="],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=3,
        )
        val = (res.stdout or "").strip()
        return int(val) if res.returncode == 0 and val.isdigit() else None
    except Exception:
        return None


def _scan_command_lines(substring: str) -> Optional[list[int]]:
    """PIDs whose command line contains ``substring``, or None if the probe failed.

    Excludes this process and the probe itself, whose own command line
    necessarily contains the text being searched for.
    """
    my_pid = os.getpid()
    if is_windows():
        escaped = substring.replace("'", "''")
        cmd = [
            "powershell.exe",
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            (
                "Get-CimInstance Win32_Process | "
                f"Where-Object {{ $_.ProcessId -ne $PID -and $_.ProcessId -ne {my_pid} "
                f"-and $_.CommandLine -and $_.CommandLine.Contains('{escaped}') }} | "
                "ForEach-Object { $_.ProcessId }"
            ),
        ]
        extra = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)}
        timeout = 15
    else:
        cmd = ["ps", "-Ao", "pid,command"]
        extra = {}
        timeout = 5
    try:
        res = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            **extra,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if res.returncode != 0:
        return None
    lines = (res.stdout or "").splitlines()
    if is_windows():
        return [int(line.strip()) for line in lines if line.strip().isdigit()]
    pids: list[int] = []
    for line in lines:
        parts = line.strip().split(None, 1)
        if len(parts) == 2 and parts[0].isdigit():
            pid = int(parts[0])
            if pid != my_pid and substring in parts[1]:
                pids.append(pid)
    return pids


def find_pids_matching(substring: str) -> list[int]:
    """Running PIDs whose command line contains ``substring`` (empty on probe failure)."""
    if not substring:
        return []
    return _scan_command_lines(substring) or []


def any_process_matching(substring: str) -> Optional[bool]:
    """True/False if any command line contains ``substring``, or None on probe failure."""
    if not substring:
        return False
    pids = _scan_command_lines(substring)
    return None if pids is None else bool(pids)


def kill_process_tree_sync(pid: int, *, grace_seconds: float = 2.0) -> bool:
    """Terminate ``pid`` and all descendant processes synchronously."""
    if not is_pid_alive(pid):
        return True
    if is_windows():
        # Windows reuses process numbers quickly, so a stale one can be ours.
        if int(pid) == os.getpid():
            return False
        try:
            subprocess.run(
                ["taskkill", "/PID", str(int(pid)), "/T", "/F"],
                capture_output=True,
                timeout=max(5.0, grace_seconds + 3.0),
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except Exception:
            pass
        # Windows can take a moment to finish ending a process.
        deadline = time.monotonic() + max(0.0, grace_seconds)
        while is_pid_alive(pid):
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.05)
        return True

    sigkill = getattr(signal, "SIGKILL", signal.SIGTERM)
    my_pgid = os.getpgid(os.getpid()) if hasattr(os, "getpgid") else -1
    try:
        if hasattr(os, "getpgid") and hasattr(os, "killpg"):
            pgid = os.getpgid(pid)
            if pgid > 0 and pgid != my_pgid:
                os.killpg(pgid, signal.SIGTERM)
            else:
                os.kill(pid, signal.SIGTERM)
        else:
            os.kill(pid, signal.SIGTERM)
    except OSError:
        return not is_pid_alive(pid)

    deadline = time.monotonic() + max(0.0, grace_seconds)
    while time.monotonic() < deadline:
        if not is_pid_alive(pid):
            return True
        time.sleep(0.05)

    try:
        if hasattr(os, "getpgid") and hasattr(os, "killpg"):
            pgid = os.getpgid(pid)
            if pgid > 0 and pgid != my_pgid:
                os.killpg(pgid, sigkill)
            else:
                os.kill(pid, sigkill)
        else:
            os.kill(pid, sigkill)
    except OSError:
        pass
    return not is_pid_alive(pid)


async def kill_process_tree_async(pid: int, *, grace_seconds: float = 3.0) -> bool:
    # Imported here so the heartbeat hook, which runs on every beat, stays quick.
    import asyncio

    return await asyncio.to_thread(
        kill_process_tree_sync, pid, grace_seconds=grace_seconds
    )
