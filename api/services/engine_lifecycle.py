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
import json
import os
import subprocess
import threading
import time
from datetime import datetime, timezone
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
from services.atomic_io import SECRET_FILE_MODE, atomic_write_json
from services.process_control import is_pid_alive as _is_pid_alive
from services.youros_paths import youros_home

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


# ---------------------------------------------------------------------------
# Atomic, profile-scoped, crash-recoverable maintenance mode
# ---------------------------------------------------------------------------

MAINTENANCE_MODE_FILENAME = "maintenance_mode.json"
MAINTENANCE_TTL_SECONDS = 15 * 60
MAINTENANCE_MODE_HTTP_DETAIL = (
    "yourOS is in maintenance mode for a safe stop or upgrade. Try again in a moment."
)

_maintenance_lock = threading.RLock()
_maintenance_state_by_path: dict[str, dict[str, Any]] = {}


def _get_maintenance_data_dir() -> Path:
    """Resolve the active profile data directory (never hardcoded ~/.youros)."""
    override = os.environ.get("YOUROS_DATA_DIR", "").strip()
    if override:
        return Path(override).expanduser()
    return youros_home()


def get_maintenance_mode_path(data_dir: Optional[Path] = None) -> Path:
    """Return the profile-scoped path to ``maintenance_mode.json``."""
    base = Path(data_dir).expanduser() if data_dir is not None else _get_maintenance_data_dir()
    return base / MAINTENANCE_MODE_FILENAME


def _parse_iso_epoch(raw: Any) -> Optional[float]:
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        return float(raw)
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        dt = datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except (ValueError, TypeError):
        return None


def _is_maintenance_record_stale(record: dict[str, Any], now: Optional[float] = None) -> bool:
    current = time.time() if now is None else float(now)
    expires_epoch = _parse_iso_epoch(record.get("expires_at"))
    if expires_epoch is None or current >= expires_epoch:
        return True
    owner_pid = record.get("owner_pid")
    if owner_pid is None or isinstance(owner_pid, bool):
        return True
    try:
        pid_int = int(owner_pid)
    except (TypeError, ValueError):
        return True
    if pid_int <= 0 or not _is_pid_alive(pid_int):
        return True
    return False


def _clear_maintenance_locked(path: Path) -> None:
    key = str(path.resolve())
    _maintenance_state_by_path.pop(key, None)
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


def _load_active_maintenance_locked(
    path: Path, now: Optional[float] = None
) -> Optional[dict[str, Any]]:
    key = str(path.resolve())
    if not path.is_file():
        _maintenance_state_by_path.pop(key, None)
        return None
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        _clear_maintenance_locked(path)
        return None
    if not isinstance(loaded, dict):
        _clear_maintenance_locked(path)
        return None
    if _is_maintenance_record_stale(loaded, now=now):
        _clear_maintenance_locked(path)
        return None
    _maintenance_state_by_path[key] = loaded
    return dict(loaded)


def _count_live_active_work() -> tuple[int, int]:
    """Query active agents and pending approvals without hiding unexpected failures."""
    from routers.menubar import _count_pending_approvals, _count_running_agents

    return _count_running_agents(), _count_pending_approvals()


def enter_maintenance_mode(
    operation_id: str,
    owner_pid: Optional[int] = None,
    reason: str = "",
    *,
    running_agents: Optional[int] = None,
    pending_approvals: Optional[int] = None,
    busy_check: Optional[Callable[[], tuple[int, int]]] = None,
    check_busy_fn: Optional[Callable[[], tuple[int, int]]] = None,
    ttl_seconds: int = MAINTENANCE_TTL_SECONDS,
    data_dir: Optional[Path] = None,
) -> dict[str, Any]:
    """Atomically enter profile-scoped maintenance mode with crash-recovery TTL.

    Idempotent when called again with the same ``operation_id``. Validates that
    ``owner_pid`` is alive before writing, then atomically marks maintenance
    active before invoking ``busy_check`` inside the lock so no new work can
    slip in during the check. If work is active or the busy check fails,
    releases maintenance mode and returns ``{"ok": False, "busy": True, ...}``.
    """
    clean_op = (operation_id or "").strip() if isinstance(operation_id, str) else ""
    if not clean_op:
        raise ValueError("operation_id must be a non-empty string.")

    effective_pid = os.getpid() if owner_pid is None else int(owner_pid)
    if effective_pid <= 0:
        raise ValueError("owner_pid must be a positive integer.")

    if not _is_pid_alive(effective_pid):
        return {
            "ok": False,
            "active": False,
            "busy": False,
            "error": "owner_pid_not_running",
            "operation_id": clean_op,
            "owner_pid": effective_pid,
            "detail": f"Owner process {effective_pid} is not running.",
        }

    ttl = max(1, int(ttl_seconds))
    path = get_maintenance_mode_path(data_dir)
    key = str(path.resolve())
    effective_busy_check = busy_check or check_busy_fn

    with _maintenance_lock:
        existing = _load_active_maintenance_locked(path)
        if existing is not None:
            if existing.get("operation_id") == clean_op:
                return {
                    "ok": True,
                    "active": True,
                    "busy": False,
                    "already_active": True,
                    **existing,
                }
            return {
                "ok": False,
                "active": True,
                "busy": True,
                "conflict": True,
                "operation_id": clean_op,
                "existing_operation_id": existing.get("operation_id"),
                "running_agents": 0,
                "pending_approvals": 0,
                "detail": "Another maintenance operation is already active.",
            }

        now = time.time()
        entered_at = datetime.fromtimestamp(now, tz=timezone.utc).isoformat()
        expires_at = datetime.fromtimestamp(now + ttl, tz=timezone.utc).isoformat()
        record: dict[str, Any] = {
            "operation_id": clean_op,
            "owner_pid": effective_pid,
            "reason": str(reason or "").strip(),
            "entered_at": entered_at,
            "expires_at": expires_at,
        }
        atomic_write_json(path, record, mode=SECRET_FILE_MODE)
        _maintenance_state_by_path[key] = record

        if effective_busy_check is not None:
            try:
                raw_agents, raw_approvals = effective_busy_check()
            except Exception as exc:
                _clear_maintenance_locked(path)
                return {
                    "ok": False,
                    "active": False,
                    "busy": True,
                    "error": "busy_check_failed",
                    "operation_id": clean_op,
                    "running_agents": 0,
                    "pending_approvals": 0,
                    "warning": (
                        "Could not verify whether agents or approvals are active. "
                        "Refusing to enter maintenance mode for safety."
                    ),
                    "detail": str(exc),
                }
            agents = max(0, int(raw_agents or 0))
            approvals = max(0, int(raw_approvals or 0))
        elif running_agents is not None or pending_approvals is not None:
            agents = max(0, int(running_agents or 0))
            approvals = max(0, int(pending_approvals or 0))
        else:
            try:
                agents, approvals = _count_live_active_work()
            except Exception as exc:
                _clear_maintenance_locked(path)
                return {
                    "ok": False,
                    "active": False,
                    "busy": True,
                    "error": "busy_check_failed",
                    "operation_id": clean_op,
                    "running_agents": 0,
                    "pending_approvals": 0,
                    "warning": (
                        "Could not verify whether agents or approvals are active. "
                        "Refusing to enter maintenance mode for safety."
                    ),
                    "detail": str(exc),
                }

        if agents > 0 or approvals > 0:
            _clear_maintenance_locked(path)
            safety = check_safe_to_restart_or_stop(agents, approvals)
            return {
                "ok": False,
                "active": False,
                "busy": True,
                "operation_id": clean_op,
                "running_agents": agents,
                "pending_approvals": approvals,
                "warning": safety["warning"],
            }

        return {
            "ok": True,
            "active": True,
            "busy": False,
            "already_active": False,
            **record,
        }


def leave_maintenance_mode(
    operation_id: Optional[str] = None,
    *,
    data_dir: Optional[Path] = None,
) -> dict[str, Any]:
    """Leave maintenance mode only when ``operation_id`` matches the active owner."""
    path = get_maintenance_mode_path(data_dir)
    clean_op = (operation_id or "").strip() if isinstance(operation_id, str) else ""

    with _maintenance_lock:
        existing = _load_active_maintenance_locked(path)
        if existing is None:
            _clear_maintenance_locked(path)
            return {
                "ok": True,
                "active": False,
                "cleared": False,
                "operation_id": clean_op or None,
            }
        if not clean_op or existing.get("operation_id") != clean_op:
            return {
                "ok": False,
                "active": True,
                "cleared": False,
                "error": "operation_id_mismatch",
                "operation_id": existing.get("operation_id"),
                "detail": (
                    "A matching non-empty operation_id is required to leave maintenance mode."
                    if not clean_op
                    else "Maintenance mode is held by a different operation."
                ),
            }
        prev_op = existing.get("operation_id")
        _clear_maintenance_locked(path)
        return {
            "ok": True,
            "active": False,
            "cleared": True,
            "operation_id": prev_op,
        }


def clear_maintenance_mode_for_tests(*, data_dir: Optional[Path] = None) -> None:
    """Unconditionally clear maintenance mode state (test cleanup helper only)."""
    path = get_maintenance_mode_path(data_dir)
    with _maintenance_lock:
        _clear_maintenance_locked(path)


def get_maintenance_mode_status(*, data_dir: Optional[Path] = None) -> dict[str, Any]:
    """Return current maintenance mode status, auto-clearing expired or dead-PID state."""
    path = get_maintenance_mode_path(data_dir)
    with _maintenance_lock:
        existing = _load_active_maintenance_locked(path)
        if existing is None:
            return {
                "active": False,
                "operation_id": None,
                "owner_pid": None,
                "reason": "",
                "entered_at": None,
                "expires_at": None,
            }
        return {
            "active": True,
            **existing,
        }


def is_maintenance_mode_active(*, data_dir: Optional[Path] = None) -> bool:
    """Return True when maintenance mode is active and healthy for the active profile."""
    path = get_maintenance_mode_path(data_dir)
    with _maintenance_lock:
        return _load_active_maintenance_locked(path) is not None


def assert_not_in_maintenance_mode(*, data_dir: Optional[Path] = None) -> None:
    """Raise HTTP 503 when profile-scoped maintenance mode is active."""
    if is_maintenance_mode_active(data_dir=data_dir):
        from fastapi import HTTPException

        raise HTTPException(status_code=503, detail=MAINTENANCE_MODE_HTTP_DETAIL)
