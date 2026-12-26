"""Durable lifecycle helpers for stopping and restarting yourOS.

macOS uses launchd. Windows uses the per-user Scheduled Tasks that
``scripts/youros_ctl.py register-tasks`` creates.

Stopping the engine must unload ``com.youros.watchdog`` BEFORE
``com.youros.backend`` so the watchdog does not immediately respawn the
backend while shutting down. Both stop and restart refuse to run while
agents are active or approvals are waiting unless ``force=True``.

On Windows a restart runs the separate ``Restart`` task instead of ending and
starting ``Backend`` from here. This code runs inside ``Backend``, so ending
that task would also end whatever was about to start it again.
"""

from __future__ import annotations

import os
import subprocess
from typing import Any, Callable, Optional

from services import platform_helpers

BACKEND_LAUNCHD_LABEL = "com.youros.backend"
WATCHDOG_LAUNCHD_LABEL = "com.youros.watchdog"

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
    return os.getuid() if uid is None else int(uid)


def _service_target(uid: int, label: str) -> str:
    return f"gui/{uid}/{label}"


def build_stop_engine_commands(uid: Optional[int] = None) -> list[list[str]]:
    """Build the commands stopping watchdog FIRST, then backend."""
    if _is_windows():
        return [
            ["schtasks", "/End", "/TN", WATCHDOG_TASK_NAME],
            ["schtasks", "/End", "/TN", BACKEND_TASK_NAME],
        ]
    effective_uid = _resolve_uid(uid)
    return [
        ["launchctl", "bootout", _service_target(effective_uid, WATCHDOG_LAUNCHD_LABEL)],
        ["launchctl", "bootout", _service_target(effective_uid, BACKEND_LAUNCHD_LABEL)],
    ]


def build_restart_engine_commands(
    uid: Optional[int] = None,
    *,
    include_watchdog: bool = True,
) -> list[list[str]]:
    """Build the commands restarting backend (and watchdog when present)."""
    if _is_windows():
        # The Restart task always handles both, whatever include_watchdog says.
        return [["schtasks", "/Run", "/TN", RESTART_TASK_NAME]]
    effective_uid = _resolve_uid(uid)
    commands: list[list[str]] = [
        ["launchctl", "kickstart", "-k", _service_target(effective_uid, BACKEND_LAUNCHD_LABEL)],
    ]
    if include_watchdog:
        commands.append(
            ["launchctl", "kickstart", "-k", _service_target(effective_uid, WATCHDOG_LAUNCHD_LABEL)]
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
