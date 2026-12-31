"""Process-group termination helpers for stopping running agents cleanly.

Part of ``routers.agents``, which re-exports these helpers so existing
imports and test monkeypatches keep working identically.
"""
from __future__ import annotations

import asyncio
import inspect
import signal

from routers import agents as core


async def _terminate_with_sigkill_fallback(proc) -> bool:
    """Send SIGTERM to ``proc`` and its child process group, then SIGKILL after grace.

    Returns True if the process (or its process group) was actually signalled.
    Claude Code subprocesses are resilient to SIGTERM (they trap it and keep
    going), and agents may spawn child tools (pytest, npm, shells) inside their
    process group, so we signal the entire process group on both SIGTERM and
    SIGKILL escalation. Runs escalation in the background so the caller is not
    blocked.
    """
    proc_pid = getattr(proc, "pid", None)
    int_pid = proc_pid if isinstance(proc_pid, int) and proc_pid > 0 else None

    if core.process_control.is_windows() and int_pid is not None:
        # Ending only the agent process would leave its children running, and
        # Windows has no polite signal to try first, so end the whole tree.
        if getattr(proc, "returncode", None) is not None:
            return False
        return await core._terminate_pid_with_sigkill_fallback(int_pid)

    # Capture pgid BEFORE terminating the leader; once the leader exits,
    # os.getpgid(pid) raises ProcessLookupError even if children remain alive.
    child_pgid = core._get_child_pgid(int_pid) if int_pid is not None else None
    pg_signalled = core._signal_pgid(child_pgid, signal.SIGTERM)

    proc_signalled = False
    try:
        proc.terminate()  # SIGTERM
        proc_signalled = True
    except (ProcessLookupError, OSError):
        pass

    if not pg_signalled and not proc_signalled:
        return False

    async def _wait_for_proc():
        wait_fn = getattr(proc, "wait", None)
        if not callable(wait_fn):
            return None
        if inspect.iscoroutinefunction(wait_fn):
            return await wait_fn()
        res = await asyncio.get_running_loop().run_in_executor(None, wait_fn)
        if inspect.isawaitable(res):
            return await res
        return res

    async def _ensure_dead():
        """Wait for the process to exit, escalate to SIGKILL (and killpg) if needed."""
        try:
            await asyncio.wait_for(
                asyncio.shield(asyncio.ensure_future(_wait_for_proc())),
                timeout=core.CANCEL_SIGKILL_GRACE_SECONDS,
            )
        except (asyncio.TimeoutError, Exception):
            # Still alive after grace period. Escalate to SIGKILL.
            try:
                if hasattr(proc, "kill"):
                    proc.kill()  # SIGKILL to the process
                elif int_pid is not None:
                    core.process_control.force_kill_pid(int_pid)
            except (ProcessLookupError, OSError):
                pass
            # Kill the entire process group so children (e.g. a pytest run
            # spawned directly by the agent subprocess) are not left as
            # ppid=1 orphans.
            if int_pid is not None and core.process_control.is_windows():
                await core.process_control.kill_process_tree_async(int_pid)
            else:
                pgid = child_pgid or (core._get_child_pgid(int_pid) if int_pid is not None else None)
                core._signal_pgid(pgid, signal.SIGKILL)
        else:
            # Leader exited within grace, but ensure no child processes linger
            # in its process group.
            if child_pgid is not None:
                core._signal_pgid(child_pgid, signal.SIGKILL)

    asyncio.create_task(_ensure_dead())
    return True


async def _terminate_pid_with_sigkill_fallback(pid: int) -> bool:
    """Signal a raw PID and its process group: SIGTERM, then SIGKILL.

    Used by ``cancel_agent`` and ``cancel_all_agents`` when ``active_agents``
    no longer holds a handle for this agent (backend restarted between spawn
    and cancel, autocomplete watcher removed the entry, etc.).

    Returns True if SIGTERM was successfully sent (process existed at the
    time of the call). Escalates to SIGKILL in the background after
    ``CANCEL_SIGKILL_GRACE_SECONDS``.
    """
    if not pid or pid <= 0 or not core._is_pid_alive(pid):
        return False

    child_pgid = core._get_child_pgid(pid)
    pg_signalled = core._signal_pgid(child_pgid, signal.SIGTERM)

    pid_signalled = False
    try:
        await asyncio.to_thread(core.process_control.terminate_pid, pid)
        pid_signalled = True
    except (ProcessLookupError, PermissionError, OSError):
        pass

    if not pg_signalled and not pid_signalled:
        return False

    async def _ensure_dead_pid():
        deadline = asyncio.get_running_loop().time() + core.CANCEL_SIGKILL_GRACE_SECONDS
        while asyncio.get_running_loop().time() < deadline:
            if not core._is_pid_alive(pid):
                if child_pgid is not None:
                    core._signal_pgid(child_pgid, signal.SIGKILL)
                return
            await asyncio.sleep(0.1)
        try:
            await asyncio.to_thread(core.process_control.force_kill_pid, pid)
        except (ProcessLookupError, PermissionError, OSError):
            pass
        if child_pgid is not None:
            core._signal_pgid(child_pgid, signal.SIGKILL)

    asyncio.create_task(_ensure_dead_pid())
    return True
