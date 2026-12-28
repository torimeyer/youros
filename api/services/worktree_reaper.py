"""Periodic reaper: remove absorbed agent worktrees + sweep dead agent rows (R5).

Runs scripts/worktree-reaper.sh --apply every 15 minutes so post-merge
worktrees stop accumulating. Calls ghost_reaper._do_sweep alongside each
worktree pass so orphaned agent registry rows are cleaned up in the same
cadence.

Public surface:
  REAPER_INTERVAL_SECONDS  int (900 = 15 min) -- importable for tests
  run_once(repo_root, transcripts_dir=None)  coroutine -- one full sweep
  run_forever()                              coroutine -- boot + 15-min loop

Wiring (requires api/main.py edit, outside current lock scope):

    async def schedule_worktree_reaper():
        from services.worktree_reaper import run_forever
        asyncio.create_task(run_forever())

Add that call inside the @app.on_event("startup") handler and the loop
will start automatically on every backend restart.

Script path override: set MYOS_REAPER_SCRIPT to a full path to substitute
a different executable. The test suite uses this to avoid hitting real git.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import subprocess
from pathlib import Path
from typing import Optional, Set

from services.app_paths import get_app_assets_dir

logger = logging.getLogger(__name__)

REAPER_INTERVAL_SECONDS = 900  # 15 minutes

WORKTREE_SCAN_SUBDIRS: tuple[str, ...] = (
    ".claude/worktrees",
    ".youros/worktrees",
)


def worktree_scan_roots(repo_root: Path) -> list[Path]:
    """Return workspace root directories scanned for agent-* worktrees (->3091).

    Honors YOUROS_WORKTREES_DIR when explicitly set; otherwise returns both
    the legacy .claude/worktrees and runtime-neutral .youros/worktrees roots.
    """
    root = Path(repo_root)
    raw = os.environ.get("YOUROS_WORKTREES_DIR", "").strip()
    if raw:
        override = Path(raw).expanduser()
        return [override if override.is_absolute() else root / override]
    return [root / sub for sub in WORKTREE_SCAN_SUBDIRS]


def discover_agent_worktrees(repo_root: Path) -> list[Path]:
    """Discover existing agent-* worktree directories across all scan roots."""
    found: list[Path] = []
    seen: set[Path] = set()
    for wt_root in worktree_scan_roots(repo_root):
        if not wt_root.is_dir():
            continue
        for entry in sorted(wt_root.glob("agent-*")):
            if entry.is_dir() and entry not in seen:
                seen.add(entry)
                found.append(entry)
    return found

# Statuses that mean "the agent is still doing work and must not be reaped".
# Unknown statuses are treated as active by _active_agent_names (fail-safe)
# so a future status value never causes an accidental removal.
ACTIVE_STATUSES = frozenset(
    {"running", "pending", "spawned", "queued", "in_progress"}
)

# Statuses that are safe to treat as done.
_TERMINAL_STATUSES = frozenset(
    {
        "stopped",
        "completed",
        "completed_timeout",
        "failed",
        "cancelled",
        "abandoned",
        "terminated_stale",
        "killed",
    }
)


def _active_agent_names(repo_root: Path) -> Optional[Set[str]]:
    """Return agent names whose status is non-terminal, or None on read failure.

    Reads ``.ostk/agent_state.json``. Unknown statuses are treated as
    active (fail-safe): a new status string must never cause the reaper
    to accidentally remove a live worktree.

    Returns None (not an empty set) when the state file is missing or
    cannot be parsed.  The caller must not set YOUROS_ACTIVE_AGENTS in that
    case, so the shell script falls through to its own agent_state.json
    fallback and triggers its own fail-safe (exit 1) rather than silently
    treating every worktree as unprotected.

    Background: returning set() on read failure caused YOUROS_ACTIVE_AGENTS=""
    to be passed to the shell script.  The guard checks
    ``[ -n "$ACTIVE_AGENT_NAMES" ]`` which is false for an empty string, so
    no worktree was ever protected -- a silent bypass.  (→1665, →1678)
    """
    state_file = repo_root / ".ostk" / "agent_state.json"
    if not state_file.exists():
        return None
    try:
        records = json.loads(state_file.read_text())
        return {
            name
            for name, info in records.items()
            if isinstance(info, dict)
            and info.get("status") not in _TERMINAL_STATUSES
        }
    except Exception:
        return None


def _active_agent_names_from_memory() -> Optional[Set[str]]:
    """Return non-terminal agent names from the in-memory registry.

    The in-memory ``agent_metadata`` dict in ``routers.agents`` is the
    authoritative source of truth for agent state.  The on-disk
    ``agent_state.json`` is a durable copy that may lag behind by up to
    one async-save cycle (coalesced, non-blocking).  During that window a
    running agent can be absent from the file, causing the reaper to
    treat it as unprotected and delete its worktree.

    This function supplements ``_active_agent_names`` so ``run_once``
    can take the union of both sources before calling the shell script.

    Returns None when the router module is not importable (test contexts
    that load the service without the full app, or import errors).  None
    means "could not read" and is treated the same as a missing file by
    the merge logic in ``run_once``.
    """
    try:
        from routers.agents import agent_metadata  # lazy: avoids circular import at module level
        return {
            name
            for name, info in agent_metadata.items()
            if isinstance(info, dict)
            and info.get("status") not in _TERMINAL_STATUSES
        }
    except Exception:
        return None


def _reaper_script(repo_root: Path) -> str:
    override = os.environ.get("MYOS_REAPER_SCRIPT")
    if override:
        return override
    in_repo = repo_root / "scripts" / "worktree-reaper.sh"
    if in_repo.is_file():
        return str(in_repo)
    # The Mac app keeps scripts with its other read-only files.
    return str(get_app_assets_dir() / "scripts" / "worktree-reaper.sh")


async def _call_reaper_script(
    script: str,
    repo_root: Path,
    active_names: Optional[Set[str]] = None,
) -> subprocess.CompletedProcess:
    """Run worktree-reaper.sh --apply in a thread. Thin wrapper so tests can patch.

    Passes YOUROS_ACTIVE_AGENTS env var to the script so it can skip
    worktrees whose agent is still alive (→947).
    (→2466: was MYOS_ACTIVE_AGENTS — mismatch with what the shell script reads)
    """
    env = os.environ.copy()
    if active_names is not None:
        env["YOUROS_ACTIVE_AGENTS"] = ",".join(sorted(active_names))
    loop = asyncio.get_event_loop()
    return await loop.run_in_executor(
        None,
        lambda: subprocess.run(
            [script, "--apply"],
            capture_output=True,
            text=True,
            cwd=str(repo_root),
            env=env,
        ),
    )


async def run_once(
    repo_root: Path,
    transcripts_dir: Optional[Path] = None,
) -> dict:
    """Run one sweep: remove absorbed worktrees then sweep ghost agent rows.

    Returns dict with keys: worktrees_ok, worktrees_removed, agents_reaped.
    Never raises -- caller gets a result dict even on partial failure.
    """
    if transcripts_dir is None:
        transcripts_dir = repo_root / "transcripts"

    # ------------------------------------------------------------------
    # Step 1: worktree sweep
    # ------------------------------------------------------------------
    script = _reaper_script(repo_root)

    # Merge file-based and in-memory active agent names so agents that
    # exist in either source are protected.  The file may lag the
    # in-memory dict by up to one async-save cycle, creating a window
    # where a running agent is absent from the file and its worktree
    # would be deleted if the diff happened to be empty at that moment.
    #
    # Semantics:
    #   None    = "could not read" from this source (fail-safe)
    #   set()   = "read successfully, no active agents"
    #   {names} = "read successfully, these agents are active"
    #
    # If both sources are None, pass None to the script so its own
    # fail-safe (exit 1) fires rather than treating everything as
    # unprotected.  If either source is readable, take the union.
    file_names = _active_agent_names(repo_root)
    mem_names = _active_agent_names_from_memory()
    if file_names is None and mem_names is None:
        active_names: Optional[Set[str]] = None
    else:
        active_names = (file_names or set()) | (mem_names or set())

    wt_ok = False
    wt_removed = 0
    try:
        result = await _call_reaper_script(script, repo_root, active_names=active_names)
        wt_ok = result.returncode == 0
        for line in result.stdout.splitlines():
            if line.startswith("done. removed="):
                try:
                    wt_removed = int(line.split("removed=")[1].split()[0])
                except (IndexError, ValueError):
                    pass
        if not wt_ok:
            logger.warning(
                "worktree_reaper: script exited %d: %s",
                result.returncode,
                result.stderr[:200],
            )
    except Exception as exc:
        logger.warning("worktree_reaper: script invocation failed: %s", exc)

    # ------------------------------------------------------------------
    # Step 2: agent row sweep (reuse ghost_reaper logic)
    # ------------------------------------------------------------------
    agents_reaped = 0
    try:
        from services.ghost_reaper import _do_sweep
        agents_reaped = await _do_sweep(transcripts_dir)
    except Exception as exc:
        logger.warning("worktree_reaper: agent sweep failed: %s", exc)

    if wt_removed or agents_reaped:
        logger.info(
            "worktree_reaper: removed %d worktree(s), reaped %d agent row(s)",
            wt_removed,
            agents_reaped,
        )
    return {
        "worktrees_ok": wt_ok,
        "worktrees_removed": wt_removed,
        "agents_reaped": agents_reaped,
    }


async def run_forever() -> None:
    """Boot sweep + 15-min loop. Wire into api/main.py startup to activate."""
    from config import PROJECT_ROOT

    repo_root = PROJECT_ROOT
    transcripts_dir = repo_root / "transcripts"

    await asyncio.sleep(5)  # let other startup tasks settle
    try:
        result = await run_once(repo_root, transcripts_dir)
        logger.info("worktree_reaper: boot sweep done: %s", result)
    except Exception as exc:
        logger.warning("worktree_reaper: boot sweep failed: %s", exc)

    while True:
        await asyncio.sleep(REAPER_INTERVAL_SECONDS)
        try:
            await run_once(repo_root, transcripts_dir)
        except Exception as exc:
            logger.warning("worktree_reaper: periodic sweep failed: %s", exc)
