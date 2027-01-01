"""Heuristic for defaulting claude-code subagent spawns to a git worktree.

Parallel "spawn burst" bursts race on ``git add``/``git commit`` in the
main worktree and contaminate each other's diffs (see memory entry
``feedback_spawn_burst_commit_contamination.md``). The Task tool supports
``isolation: "worktree"`` which puts each subagent in its own git
worktree, so those commits stay isolated.

Callers rarely remember to set this. This module picks a sensible
default: if the spawn's description or prompt looks like a code-edit
task (verbs like ``edit``, ``fix``, ``implement``, ``build``, ``add``,
``refactor``, etc.) we default to ``"worktree"``. Research-only verbs
(``explore``, ``read``, ``review``, ``audit``, ``report``, etc.) stay in
the main worktree so their transcript and commits surface where the user
expects them.

The caller can always opt out by setting ``isolation`` to any non-empty
string. ``"none"`` is an explicit sentinel that forces the main
worktree, useful for tests or for agents that intentionally share the
tree with the parent.
"""

from __future__ import annotations

import asyncio
import fnmatch
import functools
import logging
import os
import re
import threading
import time
from pathlib import Path
from typing import Any, Iterable, List, Optional, Tuple

from fastapi import HTTPException

logger = logging.getLogger(__name__)

# Verbs that strongly suggest the subagent will edit, create, or commit
# code. Order is not significant; match is substring-word.
CODE_EDIT_VERBS = frozenset(
    {
        "edit",
        "edits",
        "editing",
        "write",
        "writes",
        "writing",
        "commit",
        "commits",
        "committing",
        "fix",
        "fixes",
        "fixing",
        "refactor",
        "refactors",
        "refactoring",
        "implement",
        "implements",
        "implementing",
        "build",
        "builds",
        "building",
        "add",
        "adds",
        "adding",
        "create",
        "creates",
        "creating",
        "saa",  # torios verb for "spawn agent to do it"
        "diagnose",  # torios verb: find root cause, fix, regression tests
        "patch",
        "patches",
        "patching",
        "update",
        "updates",
        "updating",
        "migrate",
        "migrates",
        "migrating",
        "rename",
        "renames",
        "renaming",
        "delete",
        "deletes",
        "deleting",
        "remove",
        "removes",
        "removing",
    }
)

# Verbs that suggest read-only work. When ONLY these verbs appear we keep
# the subagent in the main worktree. If a code-edit verb also appears,
# the edit verb wins.
RESEARCH_VERBS = frozenset(
    {
        "explore",
        "explores",
        "exploring",
        "read",
        "reads",
        "reading",
        "search",
        "searches",
        "searching",
        "review",
        "reviews",
        "reviewing",
        "audit",
        "audits",
        "auditing",
        "report",
        "reports",
        "reporting",
        "investigate",
        "investigates",
        "investigating",
        "analyze",
        "analyzes",
        "analyzing",
        "inspect",
        "inspects",
        "inspecting",
        "summarize",
        "summarizes",
        "summarizing",
        "describe",
        "describes",
        "describing",
    }
)

# Sentinel for explicit opt-out. Callers who really want the main
# worktree (tests, shared-tree agents) pass this instead of None.
ISOLATION_NONE = "none"
ISOLATION_WORKTREE = "worktree"

_WORD_RE = re.compile(r"[A-Za-z][A-Za-z_-]*")


def _tokenize(text: str) -> set[str]:
    """Return a lowercased set of word tokens for matching."""
    if not text:
        return set()
    return {m.group(0).lower() for m in _WORD_RE.finditer(text)}


def decide_isolation(
    *,
    description: Optional[str] = None,
    prompt: Optional[str] = None,
    explicit: Optional[str] = None,
    agent_name: Optional[str] = None,
    read_only: bool = False,
) -> str:
    """Pick the isolation level for a claude-code subagent spawn.

    Rules:
      1. If ``explicit`` is any non-empty string (including ``"none"``),
         return it unchanged, EXCEPT when Review Gate is enabled and
         ``explicit == "none"`` with ``read_only=False`` and a code-edit verb
         is present (upgraded to ``"worktree"``). Only genuine read-only spawns
         (``read_only=True``) skip the Review Gate worktree upgrade.
      2. If the description or prompt contains any code-edit verb, return
         ``"worktree"``.
      3. Otherwise return ``"none"`` (main worktree).

    The decision is logged at INFO so operators can audit false
    positives and negatives after the fact.
    """
    if explicit:
        explicit_norm = explicit.strip().lower()
        if explicit_norm == ISOLATION_NONE and not read_only:
            try:
                from services.settings_store import is_review_gate_enabled as _is_rg_en
                if _is_rg_en():
                    tokens = _tokenize(description or "") | _tokenize(prompt or "")
                    if tokens & CODE_EDIT_VERBS:
                        logger.info(
                            "spawn.isolation.review_gate_upgrade agent=%s forced=worktree",
                            agent_name or "?",
                        )
                        return ISOLATION_WORKTREE
            except Exception:
                pass
        logger.info(
            "spawn.isolation.explicit agent=%s isolation=%s",
            agent_name or "?",
            explicit_norm,
        )
        return explicit_norm

    if read_only:
        logger.info(
            "spawn.isolation.decided agent=%s isolation=%s reason=read_only",
            agent_name or "?",
            ISOLATION_NONE,
        )
        return ISOLATION_NONE

    tokens = _tokenize(description or "") | _tokenize(prompt or "")
    edit_hits = tokens & CODE_EDIT_VERBS
    research_hits = tokens & RESEARCH_VERBS

    if edit_hits:
        decision = ISOLATION_WORKTREE
        reason = f"edit_verbs={sorted(edit_hits)[:3]}"
    elif research_hits:
        decision = ISOLATION_NONE
        reason = f"research_verbs={sorted(research_hits)[:3]}"
    else:
        # No signal either way. Default to the main worktree so we do
        # not pay the fork-a-worktree cost for pure chat / status pings.
        decision = ISOLATION_NONE
        reason = "no_verb_match"

    logger.info(
        "spawn.isolation.decided agent=%s isolation=%s reason=%s",
        agent_name or "?",
        decision,
        reason,
    )
    return decision


# ---------------------------------------------------------------------------
# Spawn lock registry
# ---------------------------------------------------------------------------
#
# Parallel REST spawns can pick up edit work on the same file paths and
# clobber each other's commits even when worktree isolation succeeds
# (two spawns both set to "worktree" still race when they later merge
# back or when a caller declares two agents that will each touch
# app/src/pages/Files.tsx). The locks registry is a process-wide guard:
# before a spawn subprocess runs, the caller reserves each declared
# glob; a contending spawn is rejected with 409 until the holder
# releases. Release happens in the spawn's completion path (drain_stderr
# callback) and on every error branch via ``release_spawn_locks``.
#
# The in-process map is authoritative. A kernel lock is also taken as a
# best-effort side effect, through ``OstkService.create_lock``, which only
# ever talks to the kernel daemon (→3200), so operators and other agents
# see the reservation in the daemon's lock list (GET /api/agents/locks or
# the MCP lock tool). If the daemon call fails, the in-process
# reservation still holds.

# Sentinel glob that means "I promise not to edit anything". Research
# verbs (explore, read, review, audit, report, ...) may pass this to
# satisfy the required-locks check without actually reserving any path.
LOCKS_WILDCARD = "*"

# How the kernel's copies of spawn locks are named.
_KERNEL_NAME_PREFIX = "spawn-"

# Process-wide registry mapping sanitized glob -> (spawn_id, raw_glob, acquired_epoch).
# ``spawn_id`` is the agent name passed to /api/agents/spawn. The raw
# glob is retained so the 409 error body can surface the exact string
# the contending caller passed (useful for debugging overlapping globs
# that look different on the wire but normalize to the same key).
# ``acquired_epoch`` is time.time() at acquisition, used by the TTL sweep.
_spawn_lock_holders: dict[str, Tuple[str, str, float]] = {}

# Protects ``_spawn_lock_holders`` across threads. The FastAPI test
# client runs the handler on the default loop but the Uvicorn worker
# runs it on a threadpool, so an asyncio.Lock is not enough.
_spawn_lock_mutex = threading.Lock()

# Serializes concurrent git worktree write operations (create, remove, branch
# create/delete). git acquires exclusive locks on .git/config.lock and
# .git/packed-refs.lock; two concurrent ``git worktree add`` or ``git branch``
# calls race on these and one exits non-zero with "unable to create
# .git/config.lock: File exists". The spawn handler converts that to HTTP 500.
# Using asyncio.Lock (not threading.Lock) because all callers are async
# coroutines on the same event loop.
_worktree_git_mutex: asyncio.Lock = asyncio.Lock()


_GLOB_SANITIZE_RE = re.compile(r"[^A-Za-z0-9._*/-]+")


def _sanitize_glob(glob: str) -> str:
    """Normalize a glob for use as a lock key and ostk lock name.

    Strips leading/trailing whitespace and slashes, collapses
    non-alphanumeric runs to ``-``. Empty string after normalization
    is returned as-is so the caller can reject it upstream.
    """
    s = (glob or "").strip().strip("/")
    return _GLOB_SANITIZE_RE.sub("-", s)


def _segments_overlap(a: str, b: str) -> bool:
    """Can one folder or file name match both patterns?"""
    if fnmatch.fnmatchcase(a, b) or fnmatch.fnmatchcase(b, a):
        return True
    if "*" not in a or "*" not in b:
        return False
    # Two wildcards ("File*" and "*.tsx") share a name when the fixed text at
    # each end agrees.
    a_start, b_start = a.split("*", 1)[0], b.split("*", 1)[0]
    a_end, b_end = a.rsplit("*", 1)[1], b.rsplit("*", 1)[1]
    return (a_start.startswith(b_start) or b_start.startswith(a_start)) and (
        a_end.endswith(b_end) or b_end.endswith(a_end)
    )


def _parts_overlap(a: List[str], b: List[str]) -> bool:
    if not a or not b:
        # One is a folder that contains the other.
        return True
    if a[0] == "**":
        return _parts_overlap(a[1:], b) or _parts_overlap(a, b[1:])
    if b[0] == "**":
        return _parts_overlap(b, a)
    return _segments_overlap(a[0], b[0]) and _parts_overlap(a[1:], b[1:])


def paths_overlap(a: str, b: str) -> bool:
    """True when locking ``a`` and locking ``b`` could cover the same file.

    A folder covers everything inside it. ``"*"`` alone is the "I won't edit
    anything" marker, so it never overlaps.
    """
    left, right = _sanitize_glob(a), _sanitize_glob(b)
    if not left or not right or LOCKS_WILDCARD in (left, right):
        return False
    return _parts_overlap(
        [p for p in left.split("/") if p], [p for p in right.split("/") if p]
    )


def validate_locks_for_spawn(
    *,
    isolation: str,
    locks: Optional[List[str]],
) -> Tuple[bool, str]:
    """Return ``(ok, error_message)`` for a spawn's ``locks`` payload.

    Rules:
      * Edit-capable spawns (``isolation == "worktree"``) MUST pass a
        non-empty list. Globs are accepted as-is.
      * Read-only spawns (``isolation == "none"``) may pass ``None``,
        ``[]``, or ``["*"]`` -- all mean "I won't edit anything".

    The error message is plain-language and names the ``locks`` field
    so the caller knows exactly what to add. See the
    ``test_spawn_locks`` suite for the exact assertions.
    """
    is_edit = (isolation or "").lower() == ISOLATION_WORKTREE
    if not is_edit:
        return True, ""
    if not locks:
        return False, (
            "This spawn will edit code so it must declare which paths it "
            "will touch. Pass a non-empty `locks` array in the request body, "
            "e.g. `\"locks\": [\"app/src/pages/Files.tsx\"]`. Read-only "
            "spawns may pass `\"locks\": [\"*\"]` instead."
        )
    # Reject the wildcard for edit spawns: "*" is the read-only opt-out,
    # not a license to edit everything.
    if any((str(g).strip() == LOCKS_WILDCARD) for g in locks):
        return False, (
            "An edit-capable spawn cannot use `locks: [\"*\"]`. The "
            "wildcard is the read-only opt-out. Declare the actual files "
            "or globs this spawn will touch."
        )
    return True, ""


def compute_path_conflicts(
    paths: Iterable[str],
) -> List[Tuple[str, str, str]]:
    """Return conflicts that would occur if ``paths`` were acquired now.

    Read-only: does not modify ``_spawn_lock_holders``.
    Returns a list of ``(requested_path, holder_spawn_id, holder_raw_glob)`` for
    each held path that overlaps a requested one.
    """
    with _spawn_lock_mutex:
        return _overlapping_holders(paths)


def _overlapping_holders(
    paths: Iterable[str], ignore_spawns: Tuple[Optional[str], ...] = ()
) -> List[Tuple[str, str, str]]:
    """Held spawn locks that overlap ``paths``. Caller holds the mutex."""
    return [
        (str(raw).strip(), spawn_id, held)
        for raw in paths
        for spawn_id, held, _ in _spawn_lock_holders.values()
        if spawn_id not in ignore_spawns and paths_overlap(str(raw or ""), held)
    ]


async def manual_lock_conflicts(
    paths: Optional[Iterable[str]],
) -> List[Tuple[str, str, str]]:
    """Live locks people or outside agents took by hand that overlap ``paths``.

    Same shape as ``compute_path_conflicts``. The kernel's copies of spawn
    locks are skipped: the spawn registry already covers those.
    """
    wanted = [str(p) for p in paths or [] if str(p or "").strip() not in ("", LOCKS_WILDCARD)]
    if not wanted:
        return []
    from services.ostk import ostk as _ostk

    try:
        locks = await _ostk.list_locks()
    except Exception as exc:
        # An unreadable lock list must not stop every agent from starting.
        logger.warning("spawn.lock.manual_list_failed err=%s", exc)
        return []
    return [
        (path.strip(), str(lock.get("holder") or "someone"), lock["name"])
        for lock in locks
        if lock.get("name")
        and lock.get("state") == "held"
        and not lock["name"].startswith(_KERNEL_NAME_PREFIX)
        for path in wanted
        if paths_overlap(path, lock["name"])
    ]


def acquire_spawn_locks(
    *,
    spawn_id: str,
    locks: Optional[Iterable[str]],
) -> Tuple[bool, List[str], List[Tuple[str, str, str]]]:
    """Reserve every glob in ``locks`` for ``spawn_id``.

    Returns ``(ok, acquired_keys, contenders)`` where ``contenders`` is
    a list of ``(raw_glob, holder_spawn_id, holder_raw_glob)`` tuples
    describing every clash. On clash, NO keys are reserved.

    The wildcard glob ``"*"`` is a no-op. Callers pass it to signal a
    read-only spawn and we record nothing for it so two research
    spawns never conflict.
    """
    acquired: List[str] = []
    locks = list(locks or [])
    if not locks:
        return True, acquired, []
    with _spawn_lock_mutex:
        contenders = _overlapping_holders(locks, (spawn_id,))
        if contenders:
            return False, [], contenders
        for raw in locks:
            g = str(raw or "").strip()
            if not g or g == LOCKS_WILDCARD:
                continue
            key = _sanitize_glob(g)
            if not key:
                continue
            _spawn_lock_holders[key] = (spawn_id, g, time.time())
            acquired.append(key)
    # Best-effort: also take kernel daemon locks so operators can see
    # them in the daemon's lock list. Failures are ignored; the
    # in-process registry is the source of truth for spawns.
    try:
        asyncio.get_event_loop()
        _schedule_ostk_lock_create(spawn_id, acquired)
    except RuntimeError:
        # Called outside an event loop (e.g. unit test). Skip the
        # side effect; in-process registry is sufficient.
        pass
    return True, acquired, []


def release_spawn_locks(
    *,
    spawn_id: str,
    keys: Optional[Iterable[str]] = None,
) -> List[str]:
    """Release every lock held by ``spawn_id``.

    When ``keys`` is provided, only those keys are released (and only
    when the holder matches ``spawn_id``). When ``keys`` is None, every
    key whose holder is ``spawn_id`` is released. Returns the list of
    keys that were actually released so callers can log.
    """
    released: List[str] = []
    with _spawn_lock_mutex:
        if keys is None:
            victims = [
                k for k, v in _spawn_lock_holders.items() if v[0] == spawn_id
            ]
        else:
            victims = list(keys)
        for key in victims:
            holder = _spawn_lock_holders.get(key)
            if holder is not None and holder[0] == spawn_id:
                _spawn_lock_holders.pop(key, None)
                released.append(key)
    if released:
        try:
            asyncio.get_event_loop()
            _schedule_ostk_lock_release(spawn_id, released)
        except RuntimeError:
            pass
    return released


async def reserve_spawn_locks(
    *,
    spawn_id: str,
    locks: Optional[List[str]],
) -> None:
    """Reserve ``locks`` for ``spawn_id``, or refuse the start with a 409.

    Every runtime goes through here, so they all give the same answer.
    """
    contenders = await manual_lock_conflicts(locks)
    if not contenders:
        _, _, contenders = acquire_spawn_locks(spawn_id=spawn_id, locks=locks)
    if not contenders:
        return
    # Surface each contending spawn so the caller can decide whether to wait,
    # widen their own lock scope, or re-aim at different files.
    raise HTTPException(
        status_code=409,
        detail={
            "error": "lock_conflict",
            "message": (
                "Another agent is already holding one of the paths this "
                "agent asked to edit. Wait for it to finish or retry with "
                "a different path."
            ),
            "conflicts": [
                {
                    "requested": requested,
                    "held_by_spawn": holder_id,
                    "held_path": holder_raw,
                }
                for (requested, holder_id, holder_raw) in contenders
            ],
        },
    )


# Names being started right now: past the checks below, with no process yet.
_starting_agents: set[str] = set()


def is_agent_starting(name: str) -> bool:
    return name in _starting_agents


def _agent_process_is_live(name: str) -> bool:
    """Is a process started under exactly this name still running?"""
    from routers import agents as agents_mod
    from services.process_control import find_pids_matching

    proc = agents_mod.active_agents.get(name)
    if proc is not None and getattr(proc, "returncode", "missing") != "missing":
        return proc.returncode is None
    # No handle after a restart or a cancel, but the row keeps the number.
    row = agents_mod.agent_metadata.get(name) or {}
    try:
        pid = int(row.get("pid") or 0)
    except (TypeError, ValueError):
        return False
    if pid <= 0 or not agents_mod._is_pid_alive(pid):
        return False
    if row.get("status") == "running":
        return True
    # Any other row's number may belong to an unrelated program by now, so
    # only count it when it is provably this agent.
    worktree = str(row.get("worktree_path") or "")
    return agents_mod._is_pid_my_child(pid) or pid in find_pids_matching(worktree)


def already_running_error(name: str) -> HTTPException:
    return HTTPException(
        status_code=409,
        detail={
            "error": "agent_already_running",
            "message": (
                f"An agent named '{name}' is already running. Wait for it to "
                "finish, stop it, or use a different name."
            ),
        },
    )


async def ensure_agent_not_live(name: str) -> None:
    if await asyncio.to_thread(_agent_process_is_live, name):
        if not await asyncio.to_thread(_agent_process_is_live, name):
            release_spawn_locks(spawn_id=name)
        raise already_running_error(name)


def guard_agent_start(spawn):
    """Wrap a provider's ``spawn_subagent`` with the name and file checks.

    Refuses a second live agent of the same name, reserves the files named in
    ``extra["locks"]``, and frees them again when the start fails. Once the
    process runs, the provider calls ``agent_process_ended`` when it exits.
    """

    @functools.wraps(spawn)
    async def guarded(self, request=None, /, **fields):
        req = self._coerce_request(request, fields)
        extra = req.extra if isinstance(req.extra, dict) else {}
        name = req.name
        if name in _starting_agents:
            raise already_running_error(name)
        # Claimed before the first await, so two starts at once cannot both pass.
        _starting_agents.add(name)
        spawn_returned = False
        try:
            # A handoff has its own name, so it is never held up by its builder.
            await ensure_agent_not_live(name)
            read_only_flag = bool(getattr(req, "read_only", False) or extra.get("read_only"))
            reuse_wt_flag = bool(
                getattr(req, "reuse_worktree_path", None) or extra.get("reuse_worktree_path")
            )
            explicit_iso = req.isolation
            if not explicit_iso and reuse_wt_flag and not read_only_flag:
                explicit_iso = ISOLATION_WORKTREE
            req.isolation = decide_isolation(
                description=extra.get("description"),
                prompt=req.prompt,
                explicit=explicit_iso,
                agent_name=req.name,
                read_only=read_only_flag,
            )
            locks_ok, locks_err = validate_locks_for_spawn(
                isolation=req.isolation,
                locks=extra.get("locks"),
            )
            if not locks_ok:
                raise HTTPException(status_code=400, detail=locks_err)
            try:
                # An earlier run may have ended while we looked. Start clean.
                release_spawn_locks(spawn_id=name)
                await reserve_spawn_locks(spawn_id=name, locks=extra.get("locks"))
                result = await spawn(self, req)
                spawn_returned = True
                return result
            except BaseException:
                from routers import agents as agents_mod

                # If the process did start, its files stay reserved.
                if not agents_mod._proc_handle_is_alive(name):
                    release_spawn_locks(spawn_id=name)
                raise
        finally:
            _starting_agents.discard(name)
            if spawn_returned:
                from routers import agents as agents_mod

                if name not in agents_mod.active_agents:
                    release_spawn_locks(spawn_id=name)

    return guarded


def agent_process_ended(name: str, proc: Any) -> None:
    """Drop ``proc``'s handle and free its files, unless a newer run has the name."""
    from routers import agents as agents_mod

    if agents_mod.active_agents.get(name) is proc:
        agents_mod.active_agents.pop(name, None)
    if name not in agents_mod.active_agents and name not in _starting_agents:
        release_spawn_locks(spawn_id=name)


def _ostk_lock_name(spawn_id: str, key: str) -> str:
    """Build the ``ostk lock`` name for a (spawn_id, glob-key) pair."""
    return f"{_KERNEL_NAME_PREFIX}{spawn_id}-path-{key}"


async def renew_kernel_locks() -> None:
    """Retake the kernel's copy of every held spawn lock.

    The kernel drops a lock after 600 seconds, but an agent can work for much
    longer. It has no renew call and refuses a second take, so release first.
    The registry here still holds the path during that gap.
    """
    from services.ostk import ostk as _ostk

    with _spawn_lock_mutex:
        held = [(v[0], k) for k, v in _spawn_lock_holders.items()]
    for spawn_id, key in held:
        name = _ostk_lock_name(spawn_id, key)
        for call in (_ostk.release_lock, _ostk.create_lock):
            try:
                await call(name)
            except Exception as exc:
                logger.debug("spawn.lock.renew_failed name=%s err=%s", name, exc)


def _schedule_ostk_lock_create(spawn_id: str, keys: List[str]) -> None:
    """Best-effort: issue ``ostk lock create`` for each key in a bg task."""

    async def _do() -> None:
        try:
            from services.ostk import ostk as _ostk
        except Exception:
            return
        for key in keys:
            name = _ostk_lock_name(spawn_id, key)
            try:
                await _ostk.create_lock(name)
            except Exception as exc:
                logger.debug(
                    "spawn.lock.ostk_create_failed name=%s err=%s",
                    name, exc,
                )

    try:
        asyncio.ensure_future(_do())
    except Exception:
        pass


def _schedule_ostk_lock_release(spawn_id: str, keys: List[str]) -> None:
    """Best-effort: issue ``ostk lock release`` for each key in a bg task."""

    async def _do() -> None:
        try:
            from services.ostk import ostk as _ostk
        except Exception:
            return
        for key in keys:
            name = _ostk_lock_name(spawn_id, key)
            try:
                await _ostk.release_lock(name)
            except Exception as exc:
                logger.debug(
                    "spawn.lock.ostk_release_failed name=%s err=%s",
                    name, exc,
                )

    try:
        asyncio.ensure_future(_do())
    except Exception:
        pass


def _reset_spawn_lock_registry_for_tests() -> None:
    """Test-only helper: clear the in-process registry between tests."""
    with _spawn_lock_mutex:
        _spawn_lock_holders.clear()


_GIT_SCOPE_STRIP_ENV_KEYS = frozenset(
    {
        "GIT_DIR",
        "GIT_WORK_TREE",
        "GIT_INDEX_FILE",
        "GIT_COMMON_DIR",
        "GIT_OBJECT_DIRECTORY",
        "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    }
)


def _file_parts_match_pattern(file_parts: List[str], pat_parts: List[str]) -> bool:
    """Directional segment matcher: True when ``file_parts`` falls inside ``pat_parts``."""
    if not pat_parts:
        # Pattern was a parent folder containing file_parts.
        return True
    if pat_parts[0] == "**":
        if _file_parts_match_pattern(file_parts, pat_parts[1:]):
            return True
        return bool(file_parts) and _file_parts_match_pattern(file_parts[1:], pat_parts)
    if not file_parts:
        return False
    return fnmatch.fnmatchcase(file_parts[0], pat_parts[0]) and _file_parts_match_pattern(
        file_parts[1:], pat_parts[1:]
    )


def _normalize_allowed_patterns(allowed_files: Iterable[str], wt_resolved: Path) -> List[List[str]]:
    patterns: List[List[str]] = []
    for raw in allowed_files or ():
        s = str(raw or "").strip()
        if not s or s == LOCKS_WILDCARD:
            continue
        cand_path = Path(s)
        if cand_path.is_absolute():
            try:
                rel = cand_path.resolve().relative_to(wt_resolved)
                s = rel.as_posix()
            except Exception:
                continue
        norm = s.replace("\\", "/").strip()
        while norm.startswith("./"):
            norm = norm[2:]
        norm = norm.strip("/")
        if not norm or norm == LOCKS_WILDCARD:
            continue
        parts = [p for p in norm.split("/") if p and p != "."]
        if parts:
            patterns.append(parts)
    return patterns


def _is_rel_path_in_scope(rel_path: str, allowed_patterns: List[List[str]]) -> bool:
    norm = str(rel_path or "").replace("\\", "/").strip()
    while norm.startswith("./"):
        norm = norm[2:]
    norm = norm.strip("/")
    if not norm or not allowed_patterns:
        return False
    fparts = [p for p in norm.split("/") if p and p != "."]
    if not fparts:
        return False
    return any(_file_parts_match_pattern(fparts, pat) for pat in allowed_patterns)


def _is_inside_root(candidate: Path, root: Path) -> bool:
    return candidate == root or root in candidate.parents


def _find_escaping_symlink_target(wt_resolved: Path, rel_path: str) -> Optional[str]:
    """If ``rel_path`` or one of its parent directories inside ``wt_resolved`` is a
    symlink pointing outside ``wt_resolved``, return the raw symlink target."""
    norm = str(rel_path or "").replace("\\", "/").strip("/")
    if not norm:
        return None
    cur = wt_resolved
    for segment in [p for p in norm.split("/") if p and p != "."]:
        cur = cur / segment
        if cur.is_symlink():
            try:
                raw_target = os.readlink(cur)
            except OSError:
                return "<unreadable-symlink>"
            joined = Path(raw_target) if os.path.isabs(raw_target) else (cur.parent / raw_target)
            abs_joined = Path(os.path.abspath(str(joined)))
            real_joined = Path(os.path.realpath(str(cur)))
            if not _is_inside_root(abs_joined, wt_resolved) or not _is_inside_root(
                real_joined, wt_resolved
            ):
                return raw_target
    return None


def _parse_nul_name_status(raw_out: str) -> List[Tuple[str, str, Optional[str]]]:
    """Parse ``git diff --name-status -M -z`` output into ``(code, path, old_path)`` tuples."""
    if not raw_out:
        return []
    tokens = raw_out.split("\0")
    entries: List[Tuple[str, str, Optional[str]]] = []
    idx = 0
    total = len(tokens)
    while idx < total:
        status_tok = tokens[idx]
        idx += 1
        if not status_tok:
            continue
        code = status_tok[0].upper()
        if code in ("R", "C"):
            if idx + 1 >= total:
                break
            old_path = tokens[idx]
            new_path = tokens[idx + 1]
            idx += 2
            if new_path:
                entries.append((code, new_path, old_path or None))
        else:
            if idx >= total:
                break
            path = tokens[idx]
            idx += 1
            if path:
                entries.append((code, path, None))
    return entries


def detect_out_of_scope_changes(
    worktree_path: Path | str,
    base_sha: str,
    allowed_files: list[str],
) -> dict[str, Any]:
    """Inspect a worktree against ``base_sha`` and report any change outside ``allowed_files``.

    Uses ``GIT_OPTIONAL_LOCKS=0`` so read-only checks never contend with git locks.
    Checks modified, added, deleted, untracked, renamed (both old and new paths
    must match ``allowed_files``), and symlinks whose target escapes ``worktree_path``.
    """
    import subprocess as _sp

    wt = Path(worktree_path).expanduser().resolve()
    if not wt.is_dir():
        return {
            "ok": False,
            "out_of_scope_files": [
                {
                    "path": str(worktree_path),
                    "status": "missing_worktree",
                    "reason": "worktree_missing",
                }
            ],
            "touched_files": [],
            "head_sha": "",
            "has_uncommitted": False,
        }

    git_env = {k: v for k, v in os.environ.items() if k not in _GIT_SCOPE_STRIP_ENV_KEYS}
    git_env["GIT_OPTIONAL_LOCKS"] = "0"

    def _git(*args: str) -> _sp.CompletedProcess[str]:
        return _sp.run(
            ["git", "-C", str(wt), *args],
            capture_output=True,
            text=True,
            timeout=15.0,
            check=False,
            env=git_env,
        )

    head_res = _git("rev-parse", "HEAD")
    head_sha = head_res.stdout.strip() if head_res.returncode == 0 else ""

    status_res = _git("-c", "core.quotePath=false", "status", "--porcelain=v1", "-uall")
    has_uncommitted = bool(status_res.stdout.strip()) if status_res.returncode == 0 else True

    ref = (base_sha or "").strip() or "HEAD"
    diff_wt = _git("diff", "--name-status", "-M", "-z", ref)
    diff_idx = _git("diff", "--cached", "--name-status", "-M", "-z", ref)
    untracked_res = _git("ls-files", "--others", "--exclude-standard", "-z")

    if diff_wt.returncode != 0:
        return {
            "ok": False,
            "out_of_scope_files": [
                {
                    "path": ref,
                    "status": "git_diff_error",
                    "reason": (diff_wt.stderr or "git diff failed").strip()[:300],
                }
            ],
            "touched_files": [],
            "head_sha": head_sha,
            "has_uncommitted": has_uncommitted,
        }

    allowed_patterns = _normalize_allowed_patterns(allowed_files, wt)
    status_names = {
        "M": "modified",
        "A": "added",
        "D": "deleted",
        "T": "type_changed",
        "R": "renamed",
        "C": "copied",
        "U": "unmerged",
    }

    combined_entries: List[Tuple[str, str, Optional[str]]] = []
    seen_entry_keys: set[Tuple[str, str, Optional[str]]] = set()
    for code, path, old_path in (
        _parse_nul_name_status(diff_wt.stdout) + _parse_nul_name_status(diff_idx.stdout)
    ):
        key = (code, path, old_path)
        if key not in seen_entry_keys:
            seen_entry_keys.add(key)
            combined_entries.append(key)

    known_paths = {p for _, p, _ in combined_entries}
    if untracked_res.returncode == 0 and untracked_res.stdout:
        for raw_untracked in untracked_res.stdout.split("\0"):
            if raw_untracked and raw_untracked not in known_paths:
                known_paths.add(raw_untracked)
                combined_entries.append(("?", raw_untracked, None))

    touched_files: List[str] = []
    touched_seen: set[str] = set()

    def _record_touched(p: Optional[str]) -> None:
        if p and p not in touched_seen:
            touched_seen.add(p)
            touched_files.append(p)

    out_of_scope_files: List[dict[str, Any]] = []
    flagged_reasons: set[Tuple[str, str]] = set()

    for code, path, old_path in combined_entries:
        if old_path:
            _record_touched(old_path)
        _record_touched(path)

        readable = "untracked" if code == "?" else status_names.get(code, "modified")
        if code == "R":
            old_ok = bool(old_path) and _is_rel_path_in_scope(old_path, allowed_patterns)
            new_ok = _is_rel_path_in_scope(path, allowed_patterns)
            if not (old_ok and new_ok):
                rkey = (path, "rename_outside_allowed_scope")
                if rkey not in flagged_reasons:
                    flagged_reasons.add(rkey)
                    out_of_scope_files.append(
                        {
                            "path": path,
                            "old_path": old_path,
                            "status": "renamed",
                            "reason": "rename_outside_allowed_scope",
                        }
                    )
        else:
            if not _is_rel_path_in_scope(path, allowed_patterns):
                rkey = (path, "outside_allowed_scope")
                if rkey not in flagged_reasons:
                    flagged_reasons.add(rkey)
                    out_of_scope_files.append(
                        {
                            "path": path,
                            "status": readable,
                            "reason": "outside_allowed_scope",
                        }
                    )

        escape_target = _find_escaping_symlink_target(wt, path)
        if escape_target is not None:
            skey = (path, "symlink_escapes_worktree")
            if skey not in flagged_reasons:
                flagged_reasons.add(skey)
                out_of_scope_files.append(
                    {
                        "path": path,
                        "status": "symlink",
                        "target": escape_target,
                        "reason": "symlink_escapes_worktree",
                    }
                )

    return {
        "ok": len(out_of_scope_files) == 0,
        "out_of_scope_files": out_of_scope_files,
        "touched_files": touched_files,
        "head_sha": head_sha,
        "has_uncommitted": has_uncommitted,
    }



async def _has_unmerged_commits(cwd: str, branch: str) -> bool:
    """Return True if branch has commits ahead of main (safe default: True on error).

    Returns False when the branch does not exist (no commits can be ahead of
    main for a non-existent ref).  This allows create_worktree() to proceed
    normally on first spawn without tripping the conservative error path that
    fires when rev-list returns rc=128 (bad revision) for an unknown branch.
    """
    try:
        # If the branch doesn't exist, there are zero unmerged commits.
        rc_exists, _, _ = await _run_git(
            "rev-parse", "--verify", branch,
            cwd=cwd, timeout=5.0,
        )
        if rc_exists != 0:
            return False

        rc, out, _ = await _run_git(
            "rev-list", "--count", f"main..{branch}",
            cwd=cwd, timeout=5.0,
        )
        if rc != 0:
            return True  # conservative: assume unmerged if check fails
        stripped = out.strip()
        if not stripped:
            # rc=0 + empty stdout never occurs with real git; treat as 0.
            return False
        return int(stripped) > 0
    except Exception:
        return True  # conservative: assume unmerged on any error


async def branch_has_unmerged_commits(project_root: str, branch: str) -> bool:
    """Return True if branch has commits not yet on main. Public wrapper for callers
    that need to check before acquiring spawn locks."""
    return await _has_unmerged_commits(project_root, branch)


async def _unmerged_onelines(cwd: str, branch: str, max_commits: int = 3) -> str:
    """Return a short log of commits ahead of main, for human-readable log messages."""
    try:
        rc, out, _ = await _run_git(
            "log", "--oneline", f"main..{branch}", f"-{max_commits}",
            cwd=cwd, timeout=5.0,
        )
        if rc != 0 or not out.strip():
            return "(could not fetch commit list)"
        return out.decode(errors="replace").strip()
    except Exception:
        return "(error fetching commits)"


async def _run_git(
    *args: str,
    cwd: str,
    timeout: float = 15.0,
) -> tuple[int, bytes, bytes]:
    """Run a git command and return (returncode, stdout, stderr)."""
    proc = await asyncio.create_subprocess_exec(
        "git", *args,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        cwd=cwd,
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        try:
            proc.kill()
        except Exception:
            pass
        return -1, b"", b"timeout"
    return proc.returncode or 0, out, err


async def _resolve_base_ref(cwd: str) -> str:
    """Return the repo's current branch to use as the worktree start-point.

    Uses ``git symbolic-ref --short HEAD``. Falls back to ``"main"`` when
    that fails (detached HEAD). Worktrees must start from the branch the
    repo is actually on: a hardcoded "main" base means that on any
    non-main working branch every spawned-agent worktree starts from
    stale main, so agent diffs are based on the wrong tree and clobber
    recent work on merge-back (→2640 fix 1).
    """
    try:
        rc, out, _ = await _run_git(
            "symbolic-ref", "--short", "HEAD", cwd=cwd, timeout=5.0,
        )
        ref = out.decode(errors="replace").strip()
        if rc == 0 and ref:
            return ref
    except Exception:
        pass
    return "main"


async def _check_worktree_reuse_safe(
    wt_path: str,
    branch: str,
) -> tuple[bool, str]:
    """Return (True, "") when an existing worktree is safe to reuse for a retry.

    Safe means:
      - HEAD is on the expected branch (not detached, not a different branch).
      - No unresolved merge conflicts (git ls-files --unmerged is empty).

    The worktree may have uncommitted changes — those are the agent's own
    in-progress work and should be preserved.  Only the two structural
    invariants above are checked.
    """
    rc, out, _ = await _run_git("symbolic-ref", "HEAD", cwd=wt_path, timeout=5.0)
    if rc != 0:
        return False, "detached HEAD (symbolic-ref failed)"
    head_ref = out.decode(errors="replace").strip()
    expected_ref = f"refs/heads/{branch}"
    if head_ref != expected_ref:
        return False, f"HEAD on wrong branch: {head_ref!r} != {expected_ref!r}"

    rc, out, _ = await _run_git("ls-files", "--unmerged", cwd=wt_path, timeout=5.0)
    if rc != 0:
        return False, "ls-files --unmerged failed"
    if out.strip():
        return False, "unresolved merge conflicts"

    return True, ""


async def _has_unsaved_work(wt_path: str) -> bool:
    """True when a worktree holds changes git has not saved in a commit.

    Counts staged, unstaged and brand new files. A git error also counts, so a
    folder we cannot read is never treated as safe to delete.
    """
    rc_unstaged, _, _ = await _run_git("diff", "--quiet", cwd=wt_path, timeout=5.0)
    rc_staged, _, _ = await _run_git("diff", "--cached", "--quiet", cwd=wt_path, timeout=5.0)
    # `git diff` cannot see files that were written but never added (→1342).
    rc_untracked, untracked, _ = await _run_git(
        "ls-files", "--others", "--exclude-standard", cwd=wt_path, timeout=5.0,
    )
    return rc_unstaged != 0 or rc_staged != 0 or rc_untracked != 0 or bool(untracked.strip())


async def _is_own_worktree(wt_path) -> bool:
    """True when git treats this folder itself as a checkout.

    A leftover folder whose git link is gone would otherwise answer for the
    repo around it.
    """
    from pathlib import Path as _P

    rc, out, _ = await _run_git("rev-parse", "--show-toplevel", cwd=str(wt_path), timeout=5.0)
    top = out.decode(errors="replace").strip()
    return rc == 0 and bool(top) and _P(top).resolve() == _P(wt_path).resolve()


def set_aside_leftover_folder(wt_path):
    """Rename a leftover folder git no longer knows, so its files are kept.

    Returns the new path, or None when there was nothing in it worth keeping.
    """
    import time as _time
    from pathlib import Path as _P

    wt = _P(wt_path)
    if not wt.is_dir() or (not wt.is_symlink() and not any(wt.iterdir())):
        return None
    kept = wt.with_name(f"{wt.name}-kept-{int(_time.time() * 1000)}")
    wt.rename(kept)
    logger.warning("spawn.worktree.leftover_kept path=%s moved_to=%s", wt, kept)
    return kept


async def create_worktree(
    *,
    project_root,
    agent_name: str,
    branch: str,
    wt_path,
    timeout: float = 20.0,
) -> tuple[bool, str]:
    """Create a real git worktree for an agent at wt_path on branch.

    Handles the re-spawn case: if the branch or worktree already exists from a
    prior run, removes them before creating a fresh one. Returns (ok, error).

    When the prior worktree has commits not yet on main (e.g. an abandoned
    agent that completed its scaffold commit), the function checks whether the
    checkout is safe to reuse (HEAD on expected branch, no merge conflicts).
    If safe, it returns (True, "") without touching the checkout so the retry
    inherits all prior work.  If not safe, it falls through to the existing
    "refuse if unmerged" guard.

    This is the authoritative worktree-creation path. Callers must not call
    git worktree add directly so the pre-clean logic is always applied.
    """
    from pathlib import Path as _P

    cwd = str(project_root)
    wt = _P(wt_path)

    # Safety: refuse if branch has unmerged commits, regardless of whether
    # the worktree directory exists. The directory may have been removed already
    # (by a prior partial cleanup, manual rm, or the bash reaper racing with a
    # commit) while the branch still holds commits not on main. The unconditional
    # `git branch -D` at step 2 below would orphan those commits without this
    # gate. This is the fix for the "second deletion path" (see CLAUDE.md
    # "Worktree hygiene": unique worktrees are always parked, never deleted).
    #
    # Exception (→1546): when the worktree directory still exists, try to reuse
    # it instead of refusing. A retry running in the same checkout is safer than
    # falling back to the main repo (race hazard) and preserves the prior
    # agent's in-progress work. Safety checks: HEAD on expected branch and no
    # unresolved merge conflicts.
    if await _has_unmerged_commits(cwd, branch):
        if wt.exists():
            reuse_ok, reuse_reason = await _check_worktree_reuse_safe(str(wt), branch)
            if reuse_ok:
                logger.info(
                    "spawn.worktree.reusing name=%s path=%s branch=%s "
                    "-- abandoned worktree has unmerged commits but is safe to reuse",
                    agent_name, wt, branch,
                )
                return True, ""
            logger.warning(
                "spawn.worktree.reuse_unsafe name=%s branch=%s reason=%s "
                "-- worktree has unmerged commits and is not safe to reuse",
                agent_name, branch, reuse_reason,
            )
            return False, (
                f"worktree has unmerged commits and is not safe to reuse: {reuse_reason}"
            )
        _onelines = await _unmerged_onelines(cwd, branch)
        logger.warning(
            "spawn.worktree.unmerged_safety name=%s branch=%s -- refusing pre-clean; "
            "cherry-pick before re-spawning. unmerged commits:\n%s",
            agent_name, branch, _onelines,
        )
        return False, f"safety: branch {branch} has unmerged commits; cherry-pick before re-spawning"

    # The same care for work that never reached a commit. An agent that died
    # mid-edit leaves its changes only here, and Recover comes through this path.
    if wt.exists():
        if not await _is_own_worktree(wt):
            set_aside_leftover_folder(wt)
        elif await _has_unsaved_work(str(wt)):
            reuse_ok, reuse_reason = await _check_worktree_reuse_safe(str(wt), branch)
            if reuse_ok:
                logger.info(
                    "spawn.worktree.reusing_unsaved name=%s path=%s branch=%s",
                    agent_name, wt, branch,
                )
                return True, ""
            return False, (
                f"{wt} holds unsaved work and cannot be reused ({reuse_reason}). "
                "Save or remove that work first."
            )

    async with _worktree_git_mutex:
        # 1. Remove any existing registered worktree at this path.
        #    Worktrees are created with --lock, so a plain `git worktree remove
        #    --force` will be refused ("locked") unless we unlock first.
        if wt.exists():
            # Unlock (no-op if not locked; never fatal).
            await _run_git("worktree", "unlock", str(wt), cwd=cwd, timeout=5.0)
            # Now remove the worktree registration and its directory.
            rc, _, err = await _run_git(
                "worktree", "remove", str(wt),
                cwd=cwd, timeout=timeout,
            )
            if rc != 0:
                logger.debug(
                    "spawn.worktree.pre_remove_nonzero path=%s rc=%s err=%s",
                    wt, rc, err.decode(errors="replace")[:120],
                )
            if wt.exists():
                if await _is_own_worktree(wt):
                    return False, f"Could not safely remove {wt}. Worktree retained."
                set_aside_leftover_folder(wt)
                if wt.exists():
                    wt.rmdir()

        # 2. Delete the branch if it still exists.
        rc, _, _ = await _run_git(
            "branch", "-D", branch,
            cwd=cwd, timeout=5.0,
        )
        # rc != 0 just means the branch didn't exist; that's fine.

        # 3. Create the worktree on a fresh branch pinned to the repo's
        #    current branch (falls back to "main" on detached HEAD), so
        #    agents working on a non-main branch never start from stale main.
        base_ref = await _resolve_base_ref(cwd)
        wt.parent.mkdir(parents=True, exist_ok=True)
        rc, out, err = await _run_git(
            "worktree", "add", "--lock",
            str(wt), "-b", branch, base_ref,
            cwd=cwd, timeout=timeout,
        )
        if rc != 0:
            # Leave partial directories for safe recovery on the next attempt.
            err_msg = err.decode(errors="replace")[:200]
            logger.warning(
                "spawn.worktree.add_failed name=%s rc=%s err=%s",
                agent_name, rc, err_msg,
            )
            return False, f"git worktree add exited {rc}: {err_msg}"

        # Ensure the new worktree is never sparse. git worktree add can inherit
        # sparse-checkout state from system or global git config even when the
        # local repo has no sparse config. Disabling it is a no-op when sparse
        # mode is inactive and guarantees a full source tree when it is.
        await _run_git("sparse-checkout", "disable", cwd=str(wt), timeout=5.0)

        # Symlink app/node_modules from the main repo so node tooling (vitest,
        # tsc, vite) works immediately without a fresh npm install (→2040).
        _src_nm = _P(project_root) / "app" / "node_modules"
        _wt_app = wt / "app"
        _wt_nm = _wt_app / "node_modules"
        if _src_nm.exists() and not _wt_nm.exists() and not _wt_nm.is_symlink():
            try:
                _wt_app.mkdir(parents=True, exist_ok=True)
                _wt_nm.symlink_to(str(_src_nm))
                logger.info(
                    "spawn.worktree.node_modules_symlinked path=%s -> %s",
                    _wt_nm, _src_nm,
                )
            except Exception as exc:
                logger.warning(
                    "spawn.worktree.node_modules_symlink_failed path=%s err=%s",
                    _wt_nm, exc,
                )

    logger.info(
        "spawn.worktree.created name=%s path=%s branch=%s",
        agent_name, wt, branch,
    )
    return True, ""


# ---------------------------------------------------------------------------
# Workspace root resolution (→2963)
# ---------------------------------------------------------------------------

# Environment variable that overrides where agent workspaces live.
WORKTREES_DIR_ENV_VAR = "YOUROS_WORKTREES_DIR"

# Historical default, relative to the project root. The coding runtime that
# creates and switches these workspaces expects this exact layout, so the
# default must stay put; only the override is new.
DEFAULT_WORKTREES_SUBDIR = ".claude/worktrees"


def worktrees_root(project_root=None) -> Path:
    """Return the canonical agent workspace root (→2963).

    Default: ``<project_root>/.claude/worktrees`` -- byte-for-byte the
    historical hard-wired location. Set ``YOUROS_WORKTREES_DIR`` to move it:
    an absolute value is used as-is, a relative value resolves against the
    project root. The environment is read at call time, never cached, so
    tests and runtime reconfiguration always see the current value.

    Every backend consumer of the workspace folder must resolve through
    this function instead of hard-wiring the path.
    """
    if project_root is None:
        from config import PROJECT_ROOT as _project_root
        project_root = _project_root
    root = Path(project_root)
    raw = os.environ.get(WORKTREES_DIR_ENV_VAR, "").strip()
    if raw:
        override = Path(raw).expanduser()
        return override if override.is_absolute() else root / override
    return root / DEFAULT_WORKTREES_SUBDIR


def worktree_path_for(agent_name: str, project_root=None) -> Path:
    """Canonical workspace path for an agent: ``<root>/agent-<short id>``.

    Mirrors the spawn path's construction (short_worktree_id caps the id so
    the socket path stays bindable) under the configured root.
    """
    return worktrees_root(project_root) / f"agent-{short_worktree_id(agent_name)}"


# macOS sun_path (Unix-domain socket address) is 104 bytes, so the kernel
# rejects bind() when the sock path is >= 104 chars. The ostk MCP server
# binds <cwd>/.ostk/ostk.sock, so when cwd is a deeply nested worktree path
# the bind fails, the kernel falls back to degraded mode, and only static
# tools register (context/search/recall/nudge). bash/read/fs_ops disappear
# and the subagent silently falls through to native tools (cwd-leak risk).
SOCK_SUFFIX_LEN = len("/.ostk/ostk.sock")
SUN_PATH_MAX = 104
SHORT_CWD_DIR = "/tmp"

# Prefix the workspace path adds around the agent name (default root):
#   <worktrees_root()>/agent-<id>/.ostk/ostk.sock
# We must keep the total under SUN_PATH_MAX (104).  With the default root,
# realistic checkouts (~50 chars) plus ".claude/worktrees/agent-" (24) plus
# "/.ostk/ostk.sock" (16) leaves ~14 chars for the id before macOS rejects
# bind().  short_cwd_for_worktree() falls back to a /tmp symlink for the
# cwd, but the MCP server in the spawned subagent does not always honor
# OSTK_SOCKET or OSTK_ROOT and still tries to bind at the real path.  Capping
# the worktree id at spawn time keeps the path short structurally so the
# bind always succeeds.  30 chars gives a comfortable margin even on long
# project roots.
#
# The cap is deliberately a DETERMINISTIC constant, not derived from the
# resolved root: worktree ids must be identical across machines and across
# YOUROS_WORKTREES_DIR settings because scripts/worktree-reaper.sh
# re-derives them with the same fixed cap for its active-agent protection.
# When a CONFIGURED root is long enough to overflow sun_path anyway,
# short_cwd_for_worktree() measures the resolved path's ACTUAL length and
# handles the overflow with the /tmp symlink fallback.
WORKTREE_ID_MAX_LEN = 30


def short_worktree_id(name: str, max_len: int = WORKTREE_ID_MAX_LEN) -> str:
    """Return a worktree-dir-safe identifier derived from an agent name.

    Long agent names blow past macOS sun_path (104) when combined with the
    nested ``<worktrees_root()>/agent-<name>/.ostk/ostk.sock``
    structure, which forces the ostk MCP server to fall back to degraded mode
    and silently drops bash/read/fs_ops from the subagent's tool surface.

    If ``name`` already fits within ``max_len`` we return it unchanged so
    debugging and ``git worktree list`` stay readable for normal short names.
    Otherwise we truncate the readable prefix and append a stable 8-character
    blake2s hash of the full name so two different long names never collide.
    The same input always produces the same output.
    """
    if len(name) <= max_len:
        return name
    import hashlib
    digest = hashlib.blake2s(name.encode(), digest_size=4).hexdigest()  # 8 hex
    prefix_len = max_len - 9  # "-" + 8 hex chars
    prefix = name[:prefix_len].rstrip("-_")
    return f"{prefix}-{digest}"


def short_cwd_for_worktree(wt_path) -> str:
    """Return a cwd that keeps <cwd>/.ostk/ostk.sock under macOS SUN_PATH_MAX.

    For short worktree paths (most cases) this is just str(wt_path).
    For long worktree paths (long agent names, or a long configured
    workspace root -- the check measures the resolved path's actual length)
    this is a /tmp symlink that resolves to the worktree, so the kernel
    sees a short cwd and binds a sock path that fits sun_path.
    """
    import hashlib
    import os
    from pathlib import Path as _P

    wt = _P(wt_path)
    wt_str = str(wt)
    if len(wt_str) + SOCK_SUFFIX_LEN < SUN_PATH_MAX:
        return wt_str

    short_name = hashlib.sha256(wt_str.encode()).hexdigest()[:8]
    short = _P(SHORT_CWD_DIR) / f"myos-wt-{short_name}"
    if short.is_symlink() or short.exists():
        try:
            short.unlink()
        except Exception:
            pass
    try:
        os.symlink(wt_str, str(short))
    except Exception as exc:
        logger.warning(
            "spawn.short_cwd.symlink_failed wt=%s short=%s err=%s",
            wt_str, short, exc,
        )
        return wt_str
    logger.info(
        "spawn.short_cwd.created wt=%s short=%s wt_len=%d",
        wt_str, short, len(wt_str),
    )
    return str(short)


async def unlock_worktree(
    *,
    project_root,
    wt_path,
    timeout: float = 10.0,
) -> bool:
    """Unlock a git worktree created with ``--lock`` (→2612).

    Called when the owning agent reaches a terminal status so finished
    agents' worktrees stop piling up locked forever — the cleanup reaper
    (scripts/worktree-reaper.sh, →2608 guard) deliberately skips locked
    worktrees, so without this unlock the pile can only grow.

    Tolerant by design: an already-unlocked worktree, an unregistered or
    missing path, or a git failure is logged and reported as False —
    never raised. Returns True only when git exits 0.
    """
    cwd = str(project_root)
    try:
        rc, _, err = await _run_git(
            "worktree", "unlock", str(wt_path),
            cwd=cwd, timeout=timeout,
        )
    except Exception as exc:
        logger.warning(
            "spawn.worktree.unlock_failed path=%s err=%s", wt_path, exc,
        )
        return False
    if rc == 0:
        logger.info("spawn.worktree.unlocked path=%s", wt_path)
        return True
    # Non-zero exit: already unlocked ("not locked") or not a registered
    # worktree — both are acceptable end states for a finished agent.
    logger.info(
        "spawn.worktree.unlock_noop path=%s rc=%s err=%s",
        wt_path, rc, err.decode(errors="replace")[:120],
    )
    return False


async def remove_worktree(
    *,
    project_root,
    wt_path,
    branch: str,
    timeout: float = 10.0,
) -> bool:
    """Remove a git worktree and delete its branch.

    Called from the agent completion path so the next re-spawn of the same
    agent name gets a clean slate. Never raises; returns True on full success.
    """
    from pathlib import Path as _P

    cwd = str(project_root)
    wt = _P(wt_path)
    ok = True

    # Safety: refuse to delete a worktree that has unmerged commits.
    if await _has_unmerged_commits(cwd, branch):
        _onelines = await _unmerged_onelines(cwd, branch)
        logger.warning(
            "spawn.worktree.remove_unmerged_safety branch=%s -- refusing removal; "
            "cherry-pick before removing. unmerged commits:\n%s",
            branch, _onelines,
        )
        return False

    # Safety: refuse to delete a worktree that has uncommitted changes (staged
    # or unstaged). Agents that write files but delegate committing to the parent
    # (e.g. a "ready for parent to commit" pattern) would lose all their work
    # silently without this guard. The worktree-reaper.sh shell script performs
    # the same wt_dirty check; mirror it here so the Python cleanup path is
    # equally safe. Only meaningful when the directory exists.
    if wt.exists():
        if await _has_unsaved_work(str(wt)):
            logger.warning(
                "spawn.worktree.dirty_safety branch=%s -- refusing removal (uncommitted changes)",
                branch,
            )
            return False

    async with _worktree_git_mutex:
        if wt.exists() or True:  # attempt even if dir is gone (unregister stale entry)
            # Unlock first; worktrees are created with --lock so a plain remove
            # --force will be refused without the prior unlock.
            await _run_git("worktree", "unlock", str(wt), cwd=cwd, timeout=5.0)
            rc, _, err = await _run_git(
                "worktree", "remove", "--force", str(wt),
                cwd=cwd, timeout=timeout,
            )
            if rc != 0:
                logger.warning(
                    "spawn.worktree.remove_failed path=%s rc=%s err=%s",
                    wt, rc, err.decode(errors="replace")[:120],
                )
                ok = False
            # Ensure directory is gone even if git didn't clean it.
            if wt.exists():
                import shutil as _shutil
                try:
                    _shutil.rmtree(str(wt))
                except Exception as exc:
                    logger.warning("spawn.worktree.rmtree_failed path=%s err=%s", wt, exc)
                    ok = False

        # Delete the branch.
        rc, _, _ = await _run_git("branch", "-D", branch, cwd=cwd, timeout=5.0)
        if rc != 0:
            logger.debug("spawn.worktree.branch_delete_nonzero branch=%s rc=%s", branch, rc)
            # Not fatal; branch may have already been deleted by the agent itself.

    return ok


async def sync_claude_dir_to_worktree(src_claude_dir, dst_claude_dir, timeout=10.0):
    """Sync .claude/ (hooks + lib) into a new worktree via rsync copy.

    L2.3 (→902): git worktree add does not copy untracked dirs, so without
    this every "isolated" worktree runs main's hooks by reference. Hook
    file mutations race across sessions. rsync the dir at fork time.

    →1349: hooks/ is rsync-copied (not symlinked) so writes inside a
    worktree's .claude/hooks/ stay in that worktree and never leak back to
    the parent repo. The →971 symlink approach solved stale-hook propagation
    but introduced a write-back leakage bug: any agent editing hooks files
    in its worktree was actually editing the parent's hooks/ through the
    symlink. New worktrees already receive the latest hooks at spawn time
    via rsync, so the propagation benefit of the symlink is not needed.

    Excludes nested worktrees/ (infinite recursion) and session-history/
    (bloat). Failure is logged WARN but never raises; the worktree remains
    functional with parent hooks.

    Returns True on success, False on any failure. Never raises.
    """
    import shutil as _shutil
    from pathlib import Path as _P

    try:
        src = _P(src_claude_dir)
        dst = _P(dst_claude_dir)
        if not src.exists():
            logger.warning(
                "spawn.hook_sync.src_missing src=%s", src,
            )
            return False
        dst.mkdir(parents=True, exist_ok=True)

        # If a stale symlink exists from a previous →971 spawn, remove it so
        # rsync writes real files instead of writing through the symlink.
        dst_hooks = dst / "hooks"
        if dst_hooks.is_symlink():
            dst_hooks.unlink()
            logger.info(
                "spawn.hook_sync.removed_stale_symlink dst=%s", dst_hooks,
            )

        proc = await asyncio.create_subprocess_exec(
            "rsync", "-a",
            "--exclude=worktrees/",
            "--exclude=session-history/",
            f"{src}/", f"{dst}/",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            out, err = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        except asyncio.TimeoutError:
            try:
                proc.kill()
            except Exception:
                pass
            logger.warning(
                "spawn.hook_sync.timeout src=%s dst=%s timeout=%s",
                src, dst, timeout,
            )
            return False
        if proc.returncode != 0:
            logger.warning(
                "spawn.hook_sync.failed rc=%s src=%s dst=%s err=%s",
                proc.returncode, src, dst,
                (err or b"").decode(errors="replace")[:200],
            )
            return False

        logger.info("spawn.hook_sync.ok src=%s dst=%s", src, dst)
        return True
    except Exception as exc:
        logger.warning(
            "spawn.hook_sync.exception src=%s dst=%s err=%s",
            src_claude_dir, dst_claude_dir, exc,
        )
        return False
