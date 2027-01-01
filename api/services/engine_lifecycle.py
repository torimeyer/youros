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
DEV_BACKEND_TASK_NAME = "\\yourOS-Dev\\Backend"
DEV_WATCHDOG_TASK_NAME = "\\yourOS-Dev\\Watchdog"
DEV_RESTART_TASK_NAME = "\\yourOS-Dev\\Restart"
PRODUCTION_WINDOWS_TASK_NAMES = frozenset(
    {BACKEND_TASK_NAME, WATCHDOG_TASK_NAME, RESTART_TASK_NAME}
)
_PRODUCTION_WINDOWS_TASK_PREFIX = "\\youros\\"

LINUX_BACKEND_UNIT = "youros-engine.service"

_DEFAULT_COMMAND_TIMEOUT_S = 10.0

# launchctl (3, 113) and systemctl (4, 5) exit codes / messages indicating a
# service or unit is simply not loaded or not found.
_NOT_LOADED_CODES = frozenset({3, 4, 5, 113})
_NOT_LOADED_MARKERS = (
    "could not find service",
    "no such process",
    "service cannot be found",
    "not loaded",
    "not found",
    "could not be found",
    "does not exist",
)

_WINDOWS_NOT_MANAGED_MESSAGE = (
    "yourOS was started from a terminal window, so it has to be stopped or "
    "restarted there. Close that window, then run youros again."
)


def _is_windows() -> bool:
    return platform_helpers.is_windows()


def _is_linux() -> bool:
    return platform_helpers.is_linux()


def _is_linux_unit_installed(backend_unit: str = LINUX_BACKEND_UNIT) -> bool:
    """Return True when the systemd --user unit file exists on disk.

    Checks the unit file itself rather than whether the unit is enabled or
    running, so stopping or disabling never locks the user out of restarting.
    """
    unit_name = (backend_unit or "").strip()
    if not unit_name or "/" in unit_name or "\\" in unit_name or ".." in unit_name:
        return False
    xdg_config = os.environ.get("XDG_CONFIG_HOME", "").strip()
    user_base = Path(xdg_config).expanduser() if xdg_config else (Path.home() / ".config")
    search_dirs = [
        user_base / "systemd" / "user",
        Path("/etc/systemd/user"),
        Path("/usr/lib/systemd/user"),
    ]
    return any((directory / unit_name).is_file() for directory in search_dirs)


def _resolve_uid(uid: Optional[int]) -> int:
    if uid is not None:
        return int(uid)
    getuid = getattr(os, "getuid", None)
    return int(getuid()) if callable(getuid) else 0


def _domain_target(uid: int) -> str:
    return f"gui/{uid}"


def _service_target(uid: int, label: str) -> str:
    return f"gui/{uid}/{label}"


def _is_production_windows_task(task_name: str) -> bool:
    cleaned = (task_name or "").strip().replace("/", "\\").lower()
    if not cleaned:
        return False
    if cleaned in {"youros-backend", "youros-watchdog"}:
        return True
    normalized = "\\" + cleaned.lstrip("\\")
    return normalized == "\\youros" or normalized.startswith(_PRODUCTION_WINDOWS_TASK_PREFIX)


def _is_production_linux_unit(unit_name: str) -> bool:
    cleaned = (unit_name or "").strip().lower()
    return cleaned in {LINUX_BACKEND_UNIT.lower(), "youros-backend", "youros-watchdog"}


def validate_windows_task_names(
    *,
    is_dev_profile: bool = False,
    profile: Optional[str] = None,
    backend_task_name: str = BACKEND_TASK_NAME,
    watchdog_task_name: str = WATCHDOG_TASK_NAME,
    restart_task_name: str = RESTART_TASK_NAME,
) -> None:
    """Reject empty or duplicate Windows task names and block dev profiles from \\yourOS\\*."""
    effective_dev = is_dev_profile or (profile or "").strip().lower() == "dev"
    clean_backend = (backend_task_name or "").strip()
    clean_watchdog = (watchdog_task_name or "").strip()
    clean_restart = (restart_task_name or "").strip()
    if not clean_backend or not clean_watchdog or not clean_restart:
        raise ValueError(
            "backend_task_name, watchdog_task_name, and restart_task_name must be non-empty strings."
        )
    if len({clean_backend.lower(), clean_watchdog.lower(), clean_restart.lower()}) < 3:
        raise ValueError(
            "backend_task_name, watchdog_task_name, and restart_task_name must be distinct task names."
        )
    if effective_dev:
        for candidate in (clean_backend, clean_watchdog, clean_restart):
            if _is_production_windows_task(candidate):
                raise ValueError(
                    f"Development profile refuses to target production Windows task '{candidate}'."
                )


def validate_profile_labels(
    *,
    is_dev_profile: bool = False,
    profile: Optional[str] = None,
    backend_label: Optional[str] = None,
    watchdog_label: Optional[str] = None,
    backend_task_name: Optional[str] = None,
    watchdog_task_name: Optional[str] = None,
    restart_task_name: Optional[str] = None,
    backend_unit: Optional[str] = None,
) -> None:
    """Reject empty labels/task names/units and block dev profiles from production targets."""
    effective_dev = is_dev_profile or (profile or "").strip().lower() == "dev"
    has_windows_tasks = any(
        val is not None for val in (backend_task_name, watchdog_task_name, restart_task_name)
    )
    has_linux_unit = backend_unit is not None
    has_launchd_labels = backend_label is not None or watchdog_label is not None

    if has_launchd_labels or (not has_windows_tasks and not has_linux_unit):
        clean_backend = (backend_label or "").strip()
        clean_watchdog = (watchdog_label or "").strip()
        if not clean_backend or not clean_watchdog:
            raise ValueError("Both backend_label and watchdog_label must be non-empty strings.")
        if clean_backend == clean_watchdog:
            raise ValueError("backend_label and watchdog_label must be distinct launchd labels.")
        if effective_dev:
            for candidate in (clean_backend, clean_watchdog):
                if candidate in PRODUCTION_LAUNCHD_LABELS:
                    raise ValueError(
                        f"Development profile refuses to target production launchd label '{candidate}'."
                    )
                if _is_production_windows_task(candidate):
                    raise ValueError(
                        f"Development profile refuses to target production Windows task '{candidate}'."
                    )
                if _is_production_linux_unit(candidate):
                    raise ValueError(
                        f"Development profile refuses to target production Linux unit '{candidate}'."
                    )

    if has_windows_tasks:
        validate_windows_task_names(
            is_dev_profile=effective_dev,
            backend_task_name=backend_task_name if backend_task_name is not None else BACKEND_TASK_NAME,
            watchdog_task_name=watchdog_task_name if watchdog_task_name is not None else WATCHDOG_TASK_NAME,
            restart_task_name=restart_task_name if restart_task_name is not None else RESTART_TASK_NAME,
        )

    if has_linux_unit:
        clean_unit = (backend_unit or "").strip()
        if not clean_unit or "/" in clean_unit or "\\" in clean_unit or ".." in clean_unit:
            raise ValueError("backend_unit must be a non-empty systemd unit name without path separators.")
        if effective_dev and _is_production_linux_unit(clean_unit):
            raise ValueError(
                f"Development profile refuses to target production Linux unit '{clean_unit}'."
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
    backend_task_name: str = BACKEND_TASK_NAME,
    watchdog_task_name: str = WATCHDOG_TASK_NAME,
    restart_task_name: str = RESTART_TASK_NAME,
    backend_unit: str = LINUX_BACKEND_UNIT,
) -> list[list[str]]:
    """Build persistent stop sequence (watchdog FIRST, backend SECOND)."""
    del restart_task_name  # accepted for parameter symmetry across command builders
    if _is_windows():
        return [
            ["schtasks", "/End", "/TN", watchdog_task_name],
            ["schtasks", "/End", "/TN", backend_task_name],
        ]
    if _is_linux():
        return [
            ["systemctl", "--user", "disable", "--now", backend_unit],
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
    backend_task_name: str = BACKEND_TASK_NAME,
    watchdog_task_name: str = WATCHDOG_TASK_NAME,
    restart_task_name: str = RESTART_TASK_NAME,
    backend_unit: str = LINUX_BACKEND_UNIT,
) -> list[list[str]]:
    """Build non-destructive start commands (enable + bootstrap or kickstart without -k)."""
    del restart_task_name  # accepted for parameter symmetry across command builders
    if _is_windows():
        win_commands: list[list[str]] = [
            ["schtasks", "/Change", "/TN", backend_task_name, "/Enable"],
            ["schtasks", "/Run", "/TN", backend_task_name],
        ]
        if include_watchdog:
            win_commands.extend(
                [
                    ["schtasks", "/Change", "/TN", watchdog_task_name, "/Enable"],
                    ["schtasks", "/Run", "/TN", watchdog_task_name],
                ]
            )
        return win_commands

    if _is_linux():
        return [
            ["systemctl", "--user", "enable", "--now", backend_unit],
        ]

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
    backend_task_name: str = BACKEND_TASK_NAME,
    watchdog_task_name: str = WATCHDOG_TASK_NAME,
    restart_task_name: str = RESTART_TASK_NAME,
    backend_unit: str = LINUX_BACKEND_UNIT,
) -> list[list[str]]:
    """Build the commands restarting backend (and watchdog when present)."""
    del backend_task_name, watchdog_task_name  # accepted for parameter symmetry
    if _is_windows():
        # The Restart task always handles both, whatever include_watchdog says.
        return [["schtasks", "/Run", "/TN", restart_task_name]]
    if _is_linux():
        # --no-block ensures restarting from inside the engine does not kill the
        # caller before the HTTP response is sent.
        return [["systemctl", "--user", "restart", "--no-block", backend_unit]]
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


def _windows_tasks_registered(
    runner: Optional[Callable[[list[str]], Any]],
    backend_task_name: str = BACKEND_TASK_NAME,
) -> bool:
    # schtasks reports every problem as exit code 1 with text in the user's own
    # language, so ask a yes/no question instead of reading the message.
    query = _run_commands([["schtasks", "/Query", "/TN", backend_task_name]], runner)
    return query[0]["returncode"] == 0


_is_windows_task_registered = _windows_tasks_registered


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
    backend_label: str = BACKEND_LAUNCHD_LABEL,
    watchdog_label: str = WATCHDOG_LAUNCHD_LABEL,
    backend_task_name: str = BACKEND_TASK_NAME,
    watchdog_task_name: str = WATCHDOG_TASK_NAME,
    restart_task_name: str = RESTART_TASK_NAME,
    backend_unit: str = LINUX_BACKEND_UNIT,
) -> dict[str, Any]:
    """Stop both watchdog (first) and backend (second)."""
    safety = check_safe_to_restart_or_stop(running_agents, pending_approvals)
    commands = build_stop_engine_commands(
        uid=uid,
        backend_label=backend_label,
        watchdog_label=watchdog_label,
        backend_task_name=backend_task_name,
        watchdog_task_name=watchdog_task_name,
        restart_task_name=restart_task_name,
        backend_unit=backend_unit,
    )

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

    if _is_windows() and not _windows_tasks_registered(
        runner, backend_task_name=backend_task_name
    ):
        return _not_managed_response("stop", commands, safety)

    if _is_linux() and not _is_linux_unit_installed(backend_unit):
        resp = _not_managed_response("stop", commands, safety)
        resp["message"] = (
            "yourOS was started directly in a terminal, not as a Linux user service. "
            "Stop it from that terminal or run stop.sh."
        )
        return resp

    results = _run_commands(commands, runner)
    hard_failure = any(
        r["returncode"] != 0
        and not _is_not_loaded_result(r["returncode"], r["stderr"])
        # schtasks also fails when a task is registered but idle, which is what
        # we want for the watchdog. The backend is this very process.
        and r["command"][-1] != watchdog_task_name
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
    include_watchdog: bool = True,
    backend_label: str = BACKEND_LAUNCHD_LABEL,
    watchdog_label: str = WATCHDOG_LAUNCHD_LABEL,
    backend_task_name: str = BACKEND_TASK_NAME,
    watchdog_task_name: str = WATCHDOG_TASK_NAME,
    restart_task_name: str = RESTART_TASK_NAME,
    backend_unit: str = LINUX_BACKEND_UNIT,
) -> dict[str, Any]:
    """Restart backend (and watchdog if present)."""
    safety = check_safe_to_restart_or_stop(running_agents, pending_approvals)
    commands = build_restart_engine_commands(
        uid=uid,
        include_watchdog=include_watchdog,
        backend_label=backend_label,
        watchdog_label=watchdog_label,
        backend_task_name=backend_task_name,
        watchdog_task_name=watchdog_task_name,
        restart_task_name=restart_task_name,
        backend_unit=backend_unit,
    )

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

    if _is_windows() and not _windows_tasks_registered(
        runner, backend_task_name=backend_task_name
    ):
        return _not_managed_response("restart", commands, safety)

    if _is_linux() and not _is_linux_unit_installed(backend_unit):
        resp = _not_managed_response("restart", commands, safety)
        resp["message"] = (
            "yourOS was started directly in a terminal, not as a Linux user service. "
            "Restart it from that terminal or run stop.sh and start.sh."
        )
        return resp

    results = _run_commands(commands, runner)
    backend_failed = False
    watchdog_hard_failed = False
    for r in results:
        if r["returncode"] == 0:
            continue
        target = r["command"][-1] if r["command"] else ""
        if target.endswith(watchdog_label) or target == watchdog_task_name:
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
