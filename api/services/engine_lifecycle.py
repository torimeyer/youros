"""Durable lifecycle command builders and profile isolation guards for yourOS.

macOS uses launchd (where Swift's ``LaunchdController`` is the sole runtime
executor of ``launchctl`` in the native Mac app, and Python's ``build_*``
functions define the canonical command sequences locked to Swift in parity unit
tests). Windows uses the per-user Scheduled Tasks that
``scripts/youros_ctl.py register-tasks`` creates.

Stopping the engine persistently runs ``launchctl disable`` + ``launchctl bootout``
on ``com.youros.watchdog`` FIRST and ``com.youros.backend`` SECOND so the
watchdog cannot kill or respawn the backend mid-stop and ``RunAtLoad`` stays
disabled across login restarts until ``Start Engine`` runs ``launchctl enable``
plus ``bootstrap`` (or non-destructive ``kickstart`` without ``-k``). Both stop
and restart refuse to run while agents are active or approvals are waiting
unless ``force=True``.

On Windows a restart runs the separate ``Restart`` task instead of ending and
starting ``Backend`` from here. This code runs inside ``Backend``, so ending
that task would also end whatever was about to start it again.
"""

from __future__ import annotations

import contextlib
import os
import subprocess
from pathlib import Path
from typing import Any, Callable, Iterator, Optional

try:
    import fcntl as _fcntl
except ImportError:  # pragma: no cover - Windows has msvcrt instead of fcntl
    _fcntl = None  # type: ignore[assignment]

try:
    import msvcrt as _msvcrt
except ImportError:  # pragma: no cover - POSIX
    _msvcrt = None  # type: ignore[assignment]

from services import platform_helpers

BACKEND_LAUNCHD_LABEL = "com.youros.backend"
WATCHDOG_LAUNCHD_LABEL = "com.youros.watchdog"
DEV_BACKEND_LAUNCHD_LABEL = "com.youros.dev.backend"
DEV_WATCHDOG_LAUNCHD_LABEL = "com.youros.dev.watchdog"
PRODUCTION_LAUNCHD_LABELS = frozenset({BACKEND_LAUNCHD_LABEL, WATCHDOG_LAUNCHD_LABEL})
LIFECYCLE_LOCK_FILENAME = "lifecycle.lock"
LIFECYCLE_LOCK_MODE = 0o600

# Must match the names in scripts/youros_ctl.py, which creates these tasks.
BACKEND_TASK_NAME = "\\yourOS\\Backend"
WATCHDOG_TASK_NAME = "\\yourOS\\Watchdog"
RESTART_TASK_NAME = "\\yourOS\\Restart"

_DEFAULT_COMMAND_TIMEOUT_S = 10.0

# launchctl exit codes / messages indicating a service is simply not loaded.
_NOT_LOADED_CODES = frozenset({3, 113})
_NOT_LOADED_MARKERS = (
    "could not find service",
    "no such process",
    "service cannot be found",
)

_WINDOWS_NOT_MANAGED_MESSAGE = (
    "yourOS was started from a terminal window, so it has to be stopped or "
    "restarted there. Close that window, then run youros again."
)


def _is_windows() -> bool:
    return platform_helpers.is_windows()


def _resolve_uid(uid: Optional[int]) -> int:
    if uid is not None:
        return int(uid)
    getuid = getattr(os, "getuid", None)
    return int(getuid()) if callable(getuid) else 0


def _domain_target(uid: int) -> str:
    return f"gui/{uid}"


def _service_target(uid: int, label: str) -> str:
    return f"gui/{uid}/{label}"


def validate_profile_labels(
    *,
    is_dev_profile: bool,
    backend_label: str,
    watchdog_label: str,
) -> None:
    """Reject empty launchd labels and block dev profiles from production labels."""
    clean_backend = (backend_label or "").strip()
    clean_watchdog = (watchdog_label or "").strip()
    if not clean_backend or not clean_watchdog:
        raise ValueError("Both backend_label and watchdog_label must be non-empty strings.")
    if clean_backend == clean_watchdog:
        raise ValueError("backend_label and watchdog_label must be distinct launchd labels.")
    if is_dev_profile:
        for candidate in (clean_backend, clean_watchdog):
            if candidate in PRODUCTION_LAUNCHD_LABELS:
                raise ValueError(
                    f"Development profile refuses to target production launchd label '{candidate}'."
                )


@contextlib.contextmanager
def lifecycle_operation_lock(lock_dir: Path) -> Iterator[Path]:
    """Acquire an exclusive flock on ``lock_dir / 'lifecycle.lock'`` (mode 0600)."""
    resolved_dir = Path(lock_dir).expanduser()
    resolved_dir.mkdir(parents=True, exist_ok=True)
    lock_path = resolved_dir / LIFECYCLE_LOCK_FILENAME
    fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, LIFECYCLE_LOCK_MODE)
    try:
        if hasattr(os, "fchmod"):
            try:
                os.fchmod(fd, LIFECYCLE_LOCK_MODE)
            except OSError:
                pass
        if _fcntl is not None:
            _fcntl.flock(fd, _fcntl.LOCK_EX)
        elif _msvcrt is not None:
            os.lseek(fd, 0, os.SEEK_SET)
            _msvcrt.locking(fd, _msvcrt.LK_LOCK, 1)
        try:
            yield lock_path
        finally:
            try:
                if _fcntl is not None:
                    _fcntl.flock(fd, _fcntl.LOCK_UN)
                elif _msvcrt is not None:
                    os.lseek(fd, 0, os.SEEK_SET)
                    _msvcrt.locking(fd, _msvcrt.LK_UNLCK, 1)
            except OSError:
                pass
    finally:
        os.close(fd)


def build_stop_engine_commands(
    uid: Optional[int] = None,
    *,
    backend_label: str = BACKEND_LAUNCHD_LABEL,
    watchdog_label: str = WATCHDOG_LAUNCHD_LABEL,
) -> list[list[str]]:
    """Build persistent stop sequence (watchdog FIRST, backend SECOND)."""
    if _is_windows():
        return [
            ["schtasks", "/End", "/TN", WATCHDOG_TASK_NAME],
            ["schtasks", "/End", "/TN", BACKEND_TASK_NAME],
        ]
    effective_uid = _resolve_uid(uid)
    watchdog_target = _service_target(effective_uid, watchdog_label)
    backend_target = _service_target(effective_uid, backend_label)
    return [
        ["launchctl", "disable", watchdog_target],
        ["launchctl", "bootout", watchdog_target],
        ["launchctl", "disable", backend_target],
        ["launchctl", "bootout", backend_target],
    ]


def build_start_engine_commands(
    uid: Optional[int] = None,
    *,
    backend_plist_path: Optional[str] = None,
    watchdog_plist_path: Optional[str] = None,
    backend_label: str = BACKEND_LAUNCHD_LABEL,
    watchdog_label: str = WATCHDOG_LAUNCHD_LABEL,
    include_watchdog: bool = True,
) -> list[list[str]]:
    """Build non-destructive start commands (enable + bootstrap or kickstart without -k)."""
    effective_uid = _resolve_uid(uid)
    domain = _domain_target(effective_uid)
    backend_target = _service_target(effective_uid, backend_label)

    commands: list[list[str]] = [
        ["launchctl", "enable", backend_target],
    ]
    if backend_plist_path:
        commands.append(["launchctl", "bootstrap", domain, str(backend_plist_path)])
    else:
        commands.append(["launchctl", "kickstart", backend_target])

    if include_watchdog:
        watchdog_target = _service_target(effective_uid, watchdog_label)
        commands.append(["launchctl", "enable", watchdog_target])
        if watchdog_plist_path:
            commands.append(["launchctl", "bootstrap", domain, str(watchdog_plist_path)])
        else:
            commands.append(["launchctl", "kickstart", watchdog_target])

    return commands


def build_restart_engine_commands(
    uid: Optional[int] = None,
    *,
    include_watchdog: bool = True,
    backend_label: str = BACKEND_LAUNCHD_LABEL,
    watchdog_label: str = WATCHDOG_LAUNCHD_LABEL,
) -> list[list[str]]:
    """Build the commands restarting backend (and watchdog when present)."""
    if _is_windows():
        # The Restart task always handles both, whatever include_watchdog says.
        return [["schtasks", "/Run", "/TN", RESTART_TASK_NAME]]
    effective_uid = _resolve_uid(uid)
    commands: list[list[str]] = [
        ["launchctl", "kickstart", "-k", _service_target(effective_uid, backend_label)],
    ]
    if include_watchdog:
        commands.append(
            ["launchctl", "kickstart", "-k", _service_target(effective_uid, watchdog_label)]
        )
    return commands


def check_safe_to_restart_or_stop(
    running_agents: int,
    pending_approvals: int,
) -> dict[str, Any]:
    """Return safety state and a plain-English warning when work is in flight."""
    agents = max(0, int(running_agents or 0))
    approvals = max(0, int(pending_approvals or 0))
    safe = agents == 0 and approvals == 0

    warning: Optional[str] = None
    if not safe:
        parts: list[str] = []
        if agents > 0:
            noun = "agent is" if agents == 1 else "agents are"
            parts.append(f"{agents} {noun} still running")
        if approvals > 0:
            noun = "approval is" if approvals == 1 else "approvals are"
            parts.append(f"{approvals} {noun} waiting")
        warning = (
            f"{' and '.join(parts).capitalize()}. "
            "Stopping or restarting now may interrupt active work."
        )

    return {
        "safe": safe,
        "requires_confirmation": not safe,
        "running_agents": agents,
        "pending_approvals": approvals,
        "warning": warning,
    }


def _default_runner(cmd: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=_DEFAULT_COMMAND_TIMEOUT_S,
        check=False,
    )


def _windows_tasks_registered(runner: Optional[Callable[[list[str]], Any]]) -> bool:
    # schtasks reports every problem as exit code 1 with text in the user's own
    # language, so ask a yes/no question instead of reading the message.
    query = _run_commands([["schtasks", "/Query", "/TN", BACKEND_TASK_NAME]], runner)
    return query[0]["returncode"] == 0


def _not_managed_response(
    action: str, commands: list[list[str]], safety: dict[str, Any]
) -> dict[str, Any]:
    return {
        "action": action,
        "status": "not_managed",
        "ok": False,
        "executed": False,
        "dry_run": False,
        "commands": commands,
        "results": [],
        "message": _WINDOWS_NOT_MANAGED_MESSAGE,
        **safety,
    }


def _is_not_loaded_result(returncode: int, stderr: str) -> bool:
    if returncode in _NOT_LOADED_CODES:
        return True
    low = (stderr or "").lower()
    return any(marker in low for marker in _NOT_LOADED_MARKERS)


def _run_commands(
    commands: list[list[str]],
    runner: Optional[Callable[[list[str]], Any]],
) -> list[dict[str, Any]]:
    exec_fn = runner or _default_runner
    results: list[dict[str, Any]] = []
    for cmd in commands:
        try:
            raw = exec_fn(cmd)
            if raw is None:
                rc, stdout, stderr = 0, "", ""
            elif isinstance(raw, dict):
                rc = int(raw.get("returncode", 0))
                stdout = str(raw.get("stdout", "") or "")
                stderr = str(raw.get("stderr", "") or "")
            else:
                rc = int(getattr(raw, "returncode", 0))
                stdout = str(getattr(raw, "stdout", "") or "")
                stderr = str(getattr(raw, "stderr", "") or "")
        except Exception as exc:
            rc = -1
            stdout = ""
            stderr = str(exc)
        results.append(
            {
                "command": cmd,
                "returncode": rc,
                "stdout": stdout,
                "stderr": stderr,
            }
        )
    return results


def execute_stop_engine(
    *,
    dry_run: bool = False,
    force: bool = False,
    running_agents: int = 0,
    pending_approvals: int = 0,
    uid: Optional[int] = None,
    runner: Optional[Callable[[list[str]], Any]] = None,
) -> dict[str, Any]:
    """Stop both watchdog (first) and backend (second)."""
    safety = check_safe_to_restart_or_stop(running_agents, pending_approvals)
    commands = build_stop_engine_commands(uid=uid)

    if safety["requires_confirmation"] and not force:
        return {
            "action": "stop",
            "status": "confirmation_required",
            "ok": False,
            "executed": False,
            "dry_run": dry_run,
            "commands": commands,
            "results": [],
            **safety,
        }

    if dry_run:
        return {
            "action": "stop",
            "status": "dry_run",
            "ok": True,
            "executed": False,
            "dry_run": True,
            "commands": commands,
            "results": [],
            **safety,
        }

    if _is_windows() and not _windows_tasks_registered(runner):
        return _not_managed_response("stop", commands, safety)

    results = _run_commands(commands, runner)
    hard_failure = any(
        r["returncode"] != 0
        and not _is_not_loaded_result(r["returncode"], r["stderr"])
        # schtasks also fails when a task is registered but idle, which is what
        # we want for the watchdog. The backend is this very process.
        and r["command"][-1] != WATCHDOG_TASK_NAME
        for r in results
    )
    return {
        "action": "stop",
        "status": "error" if hard_failure else "stopped",
        "ok": not hard_failure,
        "executed": True,
        "dry_run": False,
        "commands": commands,
        "results": results,
        **safety,
    }


def execute_restart_engine(
    *,
    dry_run: bool = False,
    force: bool = False,
    running_agents: int = 0,
    pending_approvals: int = 0,
    uid: Optional[int] = None,
    runner: Optional[Callable[[list[str]], Any]] = None,
) -> dict[str, Any]:
    """Restart backend (and watchdog if present)."""
    safety = check_safe_to_restart_or_stop(running_agents, pending_approvals)
    commands = build_restart_engine_commands(uid=uid)

    if safety["requires_confirmation"] and not force:
        return {
            "action": "restart",
            "status": "confirmation_required",
            "ok": False,
            "executed": False,
            "dry_run": dry_run,
            "commands": commands,
            "results": [],
            **safety,
        }

    if dry_run:
        return {
            "action": "restart",
            "status": "dry_run",
            "ok": True,
            "executed": False,
            "dry_run": True,
            "commands": commands,
            "results": [],
            **safety,
        }

    if _is_windows() and not _windows_tasks_registered(runner):
        return _not_managed_response("restart", commands, safety)

    results = _run_commands(commands, runner)
    backend_failed = False
    watchdog_hard_failed = False
    for r in results:
        if r["returncode"] == 0:
            continue
        target = r["command"][-1] if r["command"] else ""
        if target.endswith(WATCHDOG_LAUNCHD_LABEL):
            if not _is_not_loaded_result(r["returncode"], r["stderr"]):
                watchdog_hard_failed = True
        else:
            backend_failed = True

    ok = not backend_failed and not watchdog_hard_failed
    return {
        "action": "restart",
        "status": "restarted" if ok else "error",
        "ok": ok,
        "executed": True,
        "dry_run": False,
        "commands": commands,
        "results": results,
        **safety,
    }
