"""Liveness supervisor for running agent rows.

Catches subagents that registered, heartbeated briefly, then went silent
without marking themselves complete. The ghost_reaper (services/ghost_reaper.py)
eventually DELETES these rows after 5 min of stale heartbeat. This supervisor
acts EARLIER (180 s) and marks rows status=failed with a clear last_error, so
the Agents page shows a useful failure message instead of a stuck "running" row.

Stuck criteria (ALL must be true):
  1. status == "running"
  2. source == "claude-code"
  3. subprocess PID is known AND not alive (skip if PID unknown)
  4. now - max(last_heartbeat_at, spawned_at) > STUCK_THRESHOLD_SECONDS (180 s)
  5. transcript_bytes < TRANSCRIPT_STUCK_BYTES (1024)

Stalled criteria (live-PID variant, 2026-05-02):
  1. status == "running"
  2. source == "claude-code"
  3. PID alive or unknown (NOT handled by the stuck/dead-PID path above)
  4. transcript_bytes has not grown AND current_step has not changed for
     STALL_THRESHOLD_SECONDS (default 120 s, env-configurable)
  5. transcript_bytes < TRANSCRIPT_STUCK_BYTES

The ghost_reaper's subsequent delete pass will not touch rows in status=failed
or status=stalled (it only targets "running" and "completed_timeout"), so the
row stays visible in the Agents page for diagnosis until manually dismissed.
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
import subprocess
from datetime import datetime, timedelta, timezone
from typing import Callable, Dict, List, Optional, Tuple

from services import process_control

logger = logging.getLogger(__name__)

STUCK_THRESHOLD_SECONDS = 180    # 3 min without progress → declare stuck
TRANSCRIPT_STUCK_BYTES = 1024    # < 1 KB means essentially nothing written
SWEEP_INTERVAL_SECONDS = 30      # check every 30 s
STALL_THRESHOLD_SECONDS = int(os.environ.get("STALL_THRESHOLD_SECONDS", "120"))

# Session-bridge rows self-register under names like "claude-code-NNNN" or
# "myos-api-NNNN" (where NNNN is a numeric PID or port). They have
# source="claude-code", pid=None (no spawned subprocess), and produce no
# transcript. The main sweeper skips them because pid=None. We sweep them
# independently at a tighter 5-minute threshold. (→1551)
SESSION_BRIDGE_TIMEOUT_SECONDS = 300  # 5 min

# Matches "claude-code-<digits>", "myos-api-<digits>", and "youros-api-<digits>".
_SESSION_BRIDGE_PATTERN = re.compile(r"^(claude-code|myos-api|youros-api)-\d+$")

_ACTIVE_STALL_STATUSES = ("running", "spawned", "starting")

# Module-level progress snapshots for stall detection.
# {agent_name: (last_seen_transcript_bytes, last_progress_iso, worktree_head_hash)}
# worktree_head_hash is None for non-worktree agents.
_stall_snapshots: Dict[str, Tuple[int, str, Optional[str]]] = {}


def _parse_iso(value: object) -> Optional[datetime]:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return None


def _pid_alive(pid: object) -> Optional[bool]:
    """Return True if pid is alive, False if dead, None if unknown/invalid.

    None means "we cannot determine status"; callers treat it as skip.
    """
    if pid is None:
        return None
    try:
        pid_int = int(pid)
    except (ValueError, TypeError):
        return None
    try:
        process_control.probe_pid(pid_int)
        return True
    except ProcessLookupError:
        return False
    except (PermissionError, OSError):
        return True  # process exists but we can't signal it; keep safe


def find_stuck_agents(
    registry: Dict[str, dict],
    now: datetime,
    *,
    get_transcript_bytes: Callable[[str], int],
    stuck_threshold_seconds: int = STUCK_THRESHOLD_SECONDS,
    transcript_stuck_bytes: int = TRANSCRIPT_STUCK_BYTES,
) -> List[Tuple[str, str]]:
    """Return (name, last_error) pairs for agents that should be marked failed.

    Pure function: reads registry and calls get_transcript_bytes(name),
    mutates nothing. Callers are responsible for updating registry rows.

    Args:
        registry: snapshot of agent_metadata dict (name -> meta).
        now: current UTC datetime (injectable for tests).
        get_transcript_bytes: callable(name) -> int byte count.
        stuck_threshold_seconds: seconds without progress before declaring stuck.
        transcript_stuck_bytes: threshold below which transcript is "empty".

    Returns:
        List of (name, last_error_message) for agents that qualify.
    """
    cutoff = now - timedelta(seconds=stuck_threshold_seconds)
    victims: List[Tuple[str, str]] = []

    for name, meta in registry.items():
        if not isinstance(meta, dict):
            continue

        if meta.get("status") != "running":
            continue

        if meta.get("source") != "claude-code":
            continue

        # PID guard: only reap if PID is known and dead.
        # Unknown PID means we cannot verify subprocess state; skip.
        pid = meta.get("pid")
        alive = _pid_alive(pid)
        if alive is None:
            continue  # PID unknown or invalid; do not reap
        if alive is True:
            continue  # process is running; definitely not stuck

        # Progress time: use the most recent of last_heartbeat_at,
        # current_step_updated_at, and spawned_at so that an agent blocked
        # inside a long subprocess (no new HTTP heartbeats) is not reaped as
        # long as its step was updated recently.
        candidates = [
            _parse_iso(meta.get("last_heartbeat_at")),
            _parse_iso(meta.get("current_step_updated_at")),
            _parse_iso(meta.get("spawned_at")),
        ]
        valid = [t for t in candidates if t is not None]
        if not valid:
            continue
        last_progress = max(valid)
        if last_progress >= cutoff:
            continue  # still within threshold (not yet > threshold)

        # Transcript check
        try:
            t_bytes = get_transcript_bytes(name)
        except Exception:
            t_bytes = 0
        if t_bytes >= transcript_stuck_bytes:
            continue  # has real content; not stuck

        age_seconds = int((now - last_progress).total_seconds())
        pid_desc = f", PID {pid} dead" if pid is not None else ""
        error_msg = (
            f"stuck: registered {age_seconds}s ago, transcript empty "
            f"({t_bytes} bytes), no heartbeat progress{pid_desc}"
        )
        victims.append((name, error_msg))
        logger.info(
            "agent_reaper: stuck agent name=%s age=%ds transcript_bytes=%d pid=%s",
            name,
            age_seconds,
            t_bytes,
            pid,
        )

    return victims


def detect_stalled_agents(
    registry: Dict[str, dict],
    now: datetime,
    *,
    get_transcript_bytes: Callable[[str], int],
    stall_threshold_seconds: int = STALL_THRESHOLD_SECONDS,
    get_worktree_head: Optional[Callable[[str, str], Optional[str]]] = None,
) -> List[str]:
    """Return names of alive-PID agents with no transcript or step progress.

    Complements find_stuck_agents(), which requires a dead PID. This catches
    the incident pattern: PID alive, transcript_bytes=0 for > stall_threshold,
    no current_step change: agent is running but completely flatlined.

    First time an agent is observed it is seeded into _stall_snapshots and
    skipped (grace cycle). Subsequent sweeps compare against the snapshot.

    Args:
        registry: snapshot of agent_metadata dict.
        now: current UTC datetime (injectable for tests).
        get_transcript_bytes: callable(name) -> int byte count.
        stall_threshold_seconds: seconds of no progress before declaring stalled.
        get_worktree_head: optional callable(name, worktree_path) -> HEAD hash.
            When provided, worktree agents with a new commit since last snapshot
            are treated as making progress and skipped. Injected for testability;
            _do_sweep uses a subprocess-based implementation.

    Returns:
        List of agent names to flip to status="stalled".
    """
    for snap_name in list(_stall_snapshots.keys()):
        snap_meta = registry.get(snap_name)
        if (
            not isinstance(snap_meta, dict)
            or snap_meta.get("status") not in _ACTIVE_STALL_STATUSES
        ):
            _stall_snapshots.pop(snap_name, None)

    cutoff = now - timedelta(seconds=stall_threshold_seconds)
    stalled: List[str] = []

    for name, meta in registry.items():
        if not isinstance(meta, dict):
            continue
        if meta.get("status") != "running":
            continue
        if meta.get("source") != "claude-code":
            continue

        # Only fire when PID is alive or unknown; dead PIDs are find_stuck_agents territory.
        alive = _pid_alive(meta.get("pid"))
        if alive is False:
            continue

        try:
            t_bytes = get_transcript_bytes(name)
        except Exception:
            t_bytes = 0

        # Resolve worktree path (only for worktree-isolated agents).
        is_worktree = meta.get("isolation") == "worktree"
        wt_path: Optional[str] = meta.get("worktree_path") if is_worktree else None

        prev = _stall_snapshots.get(name)
        if prev is None:
            # First observation: seed from NOW (not spawned_at) so every agent
            # gets a clean STALL_THRESHOLD_SECONDS grace window from first-seen,
            # regardless of how long the backend took to start the sweep.
            wt_hash: Optional[str] = None
            if wt_path and get_worktree_head is not None:
                try:
                    wt_hash = get_worktree_head(name, wt_path)
                except Exception:
                    pass
            _stall_snapshots[name] = (t_bytes, now.isoformat(), wt_hash)
            continue

        prev_bytes, last_progress_iso, prev_wt_hash = prev

        if t_bytes > prev_bytes:
            # Transcript grew: progress.
            _stall_snapshots[name] = (t_bytes, now.isoformat(), prev_wt_hash)
            continue

        # Check current_step_updated_at or last_heartbeat_at as secondary progress signals.
        step_ts = _parse_iso(meta.get("current_step_updated_at"))
        hb_ts = _parse_iso(meta.get("last_heartbeat_at"))
        latest_ping_ts = max(
            (ts for ts in (step_ts, hb_ts) if ts is not None),
            default=None,
        )
        stored_ts = _parse_iso(last_progress_iso)
        if latest_ping_ts is not None and stored_ts is not None and latest_ping_ts > stored_ts:
            _stall_snapshots[name] = (t_bytes, latest_ping_ts.isoformat(), prev_wt_hash)
            continue

        # Worktree commit check (tertiary progress signal for worktree agents).
        # The claude --print subprocess produces no stdout until it finishes all
        # tool calls, so transcript_bytes stays 0 the entire run. A new commit
        # in the worktree proves the agent is actively working even with an empty
        # transcript. This prevents the stall detector from firing on agents that
        # are doing git operations (build -> test -> commit cycles).
        curr_wt_hash: Optional[str] = None
        if wt_path and get_worktree_head is not None:
            try:
                curr_wt_hash = get_worktree_head(name, wt_path)
            except Exception:
                pass
            if curr_wt_hash and curr_wt_hash != prev_wt_hash:
                # Worktree HEAD advanced: agent committed something.
                _stall_snapshots[name] = (t_bytes, now.isoformat(), curr_wt_hash)
                continue

        # No growth and no step or commit advance: update byte count but keep old time.
        _stall_snapshots[name] = (t_bytes, last_progress_iso, curr_wt_hash or prev_wt_hash)

        last_progress = _parse_iso(last_progress_iso)
        if last_progress is None or last_progress >= cutoff:
            continue

        if t_bytes >= TRANSCRIPT_STUCK_BYTES:
            continue  # meaningful content; not stalled

        # →1462: last-resort veto before declaring stalled.
        # (1) Direct transcript read: the get_transcript_bytes callback may use a
        #     stale cache; read the file size directly from disk if transcript_path
        #     is set (linked by →1475 fix at register/heartbeat time).
        _tp = meta.get("transcript_path")
        if _tp:
            try:
                _fresh_size = os.path.getsize(_tp)
                if _fresh_size >= TRANSCRIPT_STUCK_BYTES:
                    _stall_snapshots[name] = (
                        _fresh_size, now.isoformat(), curr_wt_hash or prev_wt_hash
                    )
                    continue
            except OSError:
                pass
        # (2) Fresh pid check: if the process is confirmed alive right now, veto.
        if _pid_alive(meta.get("pid")) is True:
            _stall_snapshots[name] = (t_bytes, now.isoformat(), curr_wt_hash or prev_wt_hash)
            continue

        stalled.append(name)
        logger.info(
            "agent_reaper: stalled agent name=%s bytes=%d last_progress=%s",
            name, t_bytes, last_progress_iso,
        )

    return stalled


def find_zombie_agents(
    registry: Dict[str, dict],
    *,
    get_transcript_bytes: Callable[[str], int],
    min_transcript_bytes: int = TRANSCRIPT_STUCK_BYTES,
) -> List[Tuple[str, str]]:
    """Return (name, note) for running agents whose PID is dead but transcript is non-trivial.

    These are "quiet completers": the subprocess exited (rc=0) after doing real
    work but without calling /complete. The non-trivial transcript (>= min_transcript_bytes)
    distinguishes them from crashed/stuck agents caught by find_stuck_agents.

    This is the belt-and-suspenders fix for →1516. The PRIMARY fix is a 4-line
    addition inside _drain_stderr in routers/agents.py:

        elif rc == 0:
            _m = agent_metadata.get(name)
            if _m and _m.get("status") == "running":
                _m["status"] = "completed"
                _m["completed_at"] = datetime.now(timezone.utc).isoformat()
                _fire_delta(name, "completed")
                await _save_agent_state_async()

    Until that edit lands (blocked on →1505 fold-in), this function catches the
    same class of zombies within one sweep interval (30 s).

    Complements find_stuck_agents (dead PID + empty transcript → failed).
    """
    zombies: List[Tuple[str, str]] = []
    for name, meta in registry.items():
        if not isinstance(meta, dict):
            continue
        if meta.get("status") != "running":
            continue
        if meta.get("source") != "claude-code":
            continue
        pid = meta.get("pid")
        alive = _pid_alive(pid)
        if alive is not False:
            continue  # alive, unknown pid, or no pid; not a zombie
        try:
            t_bytes = get_transcript_bytes(name)
        except Exception:
            t_bytes = 0
        if t_bytes < min_transcript_bytes:
            continue  # empty transcript; find_stuck_agents territory
        note = (
            f"pid-exit: PID {pid} dead, transcript {t_bytes}B present, "
            f"/complete not received (→1516)"
        )
        zombies.append((name, note))
        logger.info(
            "agent_reaper: zombie agent name=%s pid=%s transcript_bytes=%d",
            name, pid, t_bytes,
        )
    return zombies


def find_stale_session_bridge_rows(
    registry: Dict[str, dict],
    now: datetime,
    *,
    get_transcript_bytes: Callable[[str], int],
    timeout_seconds: int = SESSION_BRIDGE_TIMEOUT_SECONDS,
    transcript_stuck_bytes: int = TRANSCRIPT_STUCK_BYTES,
) -> List[Tuple[str, str]]:
    """Return (name, last_error) for stale session-bridge rows that should be abandoned.

    Session-bridge rows self-register under names matching
    ``^(claude-code|myos-api)-\\d+$`` with ``source='claude-code'`` and
    ``pid=None`` (no subprocess handle). The main ``find_stuck_agents`` sweeper
    skips them because it requires a known, dead PID. This function handles
    them with a simpler rule: if they are still ``running`` after
    ``timeout_seconds`` with no transcript content, mark them abandoned. (→1551)

    PID safety (per feedback_ghost_reaper_live_pid_check.md):
    If a row does carry a PID, we verify it is dead with ``os.kill(pid, 0)``
    before marking it. Only if the PID is absent OR dead do we proceed.

    Args:
        registry: snapshot of agent_metadata dict (name -> meta).
        now: current UTC datetime (injectable for tests).
        get_transcript_bytes: callable(name) -> int byte count.
        timeout_seconds: stale threshold (default SESSION_BRIDGE_TIMEOUT_SECONDS).
        transcript_stuck_bytes: byte ceiling below which transcript is "empty".

    Returns:
        List of (name, last_error_message) tuples.
    """
    cutoff = now - timedelta(seconds=timeout_seconds)
    victims: List[Tuple[str, str]] = []

    for name, meta in registry.items():
        if not isinstance(meta, dict):
            continue
        if not _SESSION_BRIDGE_PATTERN.match(name):
            continue
        if meta.get("status") != "running":
            continue

        # PID safety: if a PID is recorded, verify it is dead before reaping.
        pid = meta.get("pid")
        alive = _pid_alive(pid)
        if alive is True:
            continue  # live process; never reap

        # Heartbeat / spawned-at age check.
        last_seen_raw = meta.get("last_heartbeat_at") or meta.get("spawned_at")
        last_seen = _parse_iso(last_seen_raw)
        if last_seen is None:
            continue
        if last_seen >= cutoff:
            continue  # still within window

        # Transcript check: must be empty for this to qualify.
        try:
            t_bytes = get_transcript_bytes(name)
        except Exception:
            t_bytes = 0
        if t_bytes >= transcript_stuck_bytes:
            continue  # has real content; something is running

        age_seconds = int((now - last_seen).total_seconds())
        pid_desc = f", PID {pid} dead" if pid is not None else ", no PID"
        error_msg = (
            f"abandoned: session-bridge row stale for {age_seconds}s "
            f"with empty transcript ({t_bytes} bytes){pid_desc}"
        )
        victims.append((name, error_msg))
        logger.info(
            "agent_reaper: stale session-bridge name=%s age=%ds transcript_bytes=%d",
            name, age_seconds, t_bytes,
        )

    return victims


def _worktree_head_hash(name: str, worktree_path: str) -> Optional[str]:
    """Return the current HEAD commit hash in a worktree, or None on failure."""
    try:
        result = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=worktree_path,
            capture_output=True,
            text=True,
            timeout=2,
        )
        return result.stdout.strip() if result.returncode == 0 else None
    except Exception:
        return None


# Progress stamps the event loop writes on /heartbeat and /register. A reaper
# decision is only valid while these still match the snapshot it was made
# from (→3201).
_PROGRESS_FIELDS = ("last_heartbeat_at", "current_step_updated_at")


def _detect_sync(snapshot: Dict[str, dict], now: datetime) -> Dict[str, list]:
    """Blocking detection, run via asyncio.to_thread, never on the event loop.

    _worktree_head_hash calls subprocess.run which blocks, so all detection
    runs in a thread. →3201 / plan D3: it reads a PRIVATE snapshot of the
    agent table and never touches the live table. The live table has one
    owner, the event loop, and only ``_apply_decisions`` writes to it.
    """
    from routers.agents import _get_transcript_metrics

    def _get_bytes(name: str) -> int:
        return _get_transcript_metrics(name).get("transcript_bytes", 0)

    return {
        "stuck": find_stuck_agents(snapshot, now, get_transcript_bytes=_get_bytes),
        "stalled": detect_stalled_agents(
            snapshot,
            now,
            get_transcript_bytes=_get_bytes,
            get_worktree_head=_worktree_head_hash,
        ),
        "zombies": find_zombie_agents(snapshot, get_transcript_bytes=_get_bytes),
        "bridge": find_stale_session_bridge_rows(
            snapshot, now, get_transcript_bytes=_get_bytes
        ),
    }


def _moved_since_snapshot(live: dict, snap: dict) -> bool:
    """True when the live row changed in a way that voids a decision made on
    ``snap``: a different status (e.g. the agent's own /complete landed), or
    a heartbeat / step newer than the one the reaper saw."""
    if live.get("status") != snap.get("status"):
        return True
    for field in _PROGRESS_FIELDS:
        current = _parse_iso(live.get(field))
        if current is None:
            continue
        seen = _parse_iso(snap.get(field))
        if seen is None or current > seen:
            return True
    return False


def _apply_decisions(
    registry: Dict[str, dict],
    snapshot: Dict[str, dict],
    decisions: Dict[str, list],
    now_iso: str,
) -> int:
    """Write reaper decisions into the live agent table. Returns rows changed.

    Runs on the event loop, the table's single owner, and contains no await,
    so no request handler can land between the re-check and the write. Each
    decision is re-checked against the live row first: a row that is no
    longer running, or whose heartbeat/step is newer than the snapshot the
    decision came from, is left alone (→3201, plan D3: the reaper used to
    overwrite a finished agent, or one that had just heartbeated).
    """

    def _still_eligible(name: str) -> Optional[dict]:
        live = registry.get(name)
        snap = snapshot.get(name)
        if live is None or snap is None:
            return None
        if live.get("status") != "running":
            return None
        if _moved_since_snapshot(live, snap):
            logger.info(
                "agent_reaper: skipped name=%s, row moved since the sweep snapshot",
                name,
            )
            return None
        return live

    from routers.agents import _set_agent_status

    applied = 0
    for name, error_msg in decisions.get("stuck", []):
        meta = _still_eligible(name)
        if meta is None:
            continue
        _set_agent_status(
            name,
            "failed",
            registry=registry,
            last_error=error_msg,
            failed_at=now_iso,
        )
        applied += 1
        logger.warning("agent_reaper: marked failed name=%s error=%s", name, error_msg)

    for name in decisions.get("stalled", []):
        meta = _still_eligible(name)
        if meta is None:
            continue
        pid_desc = f"PID {meta.get('pid')} alive" if meta.get("pid") else "PID unknown"
        _set_agent_status(
            name,
            "stalled",
            registry=registry,
            stalled_at=now_iso,
            last_error=(
                f"stalled: transcript empty for >{STALL_THRESHOLD_SECONDS}s "
                f"with no step progress ({pid_desc})"
            ),
        )
        applied += 1
        logger.warning("agent_reaper: marked stalled name=%s pid=%s", name, meta.get("pid"))

    for name, note in decisions.get("zombies", []):
        meta = _still_eligible(name)
        if meta is None:
            continue
        _set_agent_status(
            name,
            "completed",
            registry=registry,
            completed_at=now_iso,
            completion_note=note,
        )
        applied += 1
        logger.info("agent_reaper: zombie completed name=%s note=%s", name, note)

    for name, error_msg in decisions.get("bridge", []):
        meta = _still_eligible(name)
        if meta is None:
            continue
        _set_agent_status(
            name,
            "abandoned",
            registry=registry,
            abandoned_at=now_iso,
            last_error=error_msg,
        )
        applied += 1
        logger.warning(
            "agent_reaper: abandoned session-bridge name=%s error=%s", name, error_msg
        )

    return applied


async def _do_sweep() -> int:
    """Find stuck/stalled agents and update their status. Returns count updated.

    Snapshot on the loop, detect in a thread (to_thread), apply on the loop.
    """
    from routers.agents import agent_metadata, _save_agent_state_async

    now = datetime.now(timezone.utc)
    # list() of the items view is taken in one step under the GIL, so this
    # copy never trips "dictionary changed size during iteration".
    snapshot = {
        name: dict(meta)
        for name, meta in list(agent_metadata.items())
        if isinstance(meta, dict)
    }
    decisions = await asyncio.to_thread(_detect_sync, snapshot, now)
    applied = _apply_decisions(agent_metadata, snapshot, decisions, now.isoformat())
    if applied:
        await _save_agent_state_async()
    return applied


async def run_forever() -> None:
    """Background loop: sweep every SWEEP_INTERVAL_SECONDS.

    Launched from api/main.py via asyncio.create_task in a startup event.
    Never raises; logs warnings and continues.
    """
    await asyncio.sleep(5)
    logger.info(
        "agent_reaper: liveness supervisor started (threshold=%ds, interval=%ds)",
        STUCK_THRESHOLD_SECONDS,
        SWEEP_INTERVAL_SECONDS,
    )

    while True:
        await asyncio.sleep(SWEEP_INTERVAL_SECONDS)
        try:
            n = await _do_sweep()
            if n:
                logger.info("agent_reaper: marked %d agent(s) failed", n)
        except Exception as exc:
            logger.warning("agent_reaper: sweep failed: %s", exc)
