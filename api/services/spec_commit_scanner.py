"""Passive git-commit watcher for multi-repo spec auto-status and delivery receipts.

Scans canonical git repositories on a periodic schedule without blocking the
event loop. Tracks persistent per-repo and per-ref checkpoints so commits are
processed in chronological order across ticks and restarts, enforces strict
canonical repository scoping and timestamp guards, records structured
``git_detected`` delivery receipts, and applies the configured
``spec_completion_policy`` when ``Closes S###`` lands on a spec's target
branch.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import subprocess
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone as _tz
from pathlib import Path
from typing import Any, Iterable, Optional

from services.atomic_io import atomic_write_json
from services.ostk import COMPLETED_SPEC_STATUSES
from services.repo_identity import (
    RepoIdentity,
    compute_project_id,
    deduplicate_canonical_repos,
    is_git_repo,
    resolve_repo_identity,
)
from services.settings_store import get_spec_completion_policy
from services.spec_mutations import (
    mutate_spec_locked,
    read_frontmatter_value,
    read_spec_revision,
    upsert_frontmatter_key,
)
from services.spec_receipts import list_receipts, record_receipt
from services.youros_paths import youros_home

logger = logging.getLogger(__name__)

_TASK_ID_RE = re.compile(r"(?:→|->)(\d+)")
SPEC_ID_REF_RE = re.compile(r"\b(S\d{3,5})\b", re.IGNORECASE)
CLOSES_SPEC_RE = re.compile(r"\bcloses\s+(S\d{3,5})\b", re.IGNORECASE)

_GIT_LOG_PRETTY = "--pretty=%H%x1f%an%x1f%cI%x1f%B%x1e"

_SCANNER_COMPLETED_STATUSES: frozenset[str] = COMPLETED_SPEC_STATUSES | frozenset({"verified"})

DEFAULT_MAX_COMMITS_PER_REF = 25
DEFAULT_MAX_REFS_PER_REPO = 10
DEFAULT_PER_REPO_TIMEOUT_SECONDS = 5.0
DEFAULT_TICK_BUDGET_SECONDS = 15.0

# Commit hashes already processed this process lifetime for legacy scan_and_claim.
_seen_commits: set[str] = set()

# Non-overlapping lock so periodic scan_all_repos ticks never stack.
_scan_lock = asyncio.Lock()

# Strong references for fire-and-forget background notification tasks.
_background_tasks: set[asyncio.Task[Any]] = set()

_SPECS_DIR_ENV = os.environ.get("MYOS_USER_SPECS_DIR", str(youros_home() / "specs"))
SPECS_DIR = Path(_SPECS_DIR_ENV)


@dataclass
class _ActiveSpecEntry:
    spec_id: Optional[str]
    spec_id_key: Optional[str]
    slug: str
    abs_path: str
    status: str
    project_id: Optional[str]
    repo_path: Optional[str]
    target_branch: Optional[str]
    baseline_dt: Optional[datetime]
    spec_revision: int
    completed: bool = False


@dataclass
class _SpecIndex:
    by_id: dict[str, _ActiveSpecEntry] = field(default_factory=dict)
    by_slug: dict[str, _ActiveSpecEntry] = field(default_factory=dict)
    by_path: dict[str, _ActiveSpecEntry] = field(default_factory=dict)
    conflicted_ids: set[str] = field(default_factory=set)
    unfinished_repo_paths: list[str] = field(default_factory=list)


def _utc_now_iso() -> str:
    return datetime.now(_tz.utc).isoformat().replace("+00:00", "Z")


def _normalize_spec_id_key(raw: str) -> Optional[str]:
    cleaned = (raw or "").strip().upper()
    if not cleaned:
        return None
    match = re.fullmatch(r"S0*(\d+)", cleaned)
    if not match:
        return None
    num = int(match.group(1))
    return f"S{num:03d}"


def _parse_iso_datetime(raw: Optional[str]) -> Optional[datetime]:
    if not raw or not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=_tz.utc)
    return dt.astimezone(_tz.utc)


def _file_baseline_dt(path: Path) -> Optional[datetime]:
    try:
        st = path.stat()
    except OSError:
        return None
    ts = st.st_mtime
    birthtime = getattr(st, "st_birthtime", None)
    if isinstance(birthtime, (int, float)) and birthtime > 0:
        ts = min(ts, birthtime)
    return datetime.fromtimestamp(ts, tz=_tz.utc).replace(microsecond=0)


def _spec_baseline_dt(content: str, path: Path) -> Optional[datetime]:
    for key in ("promoted_at", "created_at"):
        parsed = _parse_iso_datetime(read_frontmatter_value(content, key))
        if parsed is not None:
            return parsed.replace(microsecond=0)
    return _file_baseline_dt(path)


def _resolve_spec_project_id(fm_project_id: str, fm_repo_path: str) -> Optional[str]:
    if fm_project_id:
        return fm_project_id.strip()
    if fm_repo_path:
        raw = fm_repo_path.strip()
        try:
            return resolve_repo_identity(raw).project_id
        except Exception:
            try:
                return compute_project_id(raw)
            except Exception:
                return None
    return None


def _build_spec_index(specs_dir: Optional[Path] = None) -> _SpecIndex:
    """Index active top-level specs under specs_dir (never archive/)."""
    d = specs_dir if specs_dir is not None else SPECS_DIR
    index = _SpecIndex()
    if not d.is_dir():
        return index

    seen_id_counts: dict[str, int] = {}
    parsed_entries: list[_ActiveSpecEntry] = []

    for md in sorted(d.glob("*.md")):
        if not md.is_file():
            continue
        try:
            content = md.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue

        raw_spec_id = read_frontmatter_value(content, "spec_id").strip().upper()
        spec_id_key = _normalize_spec_id_key(raw_spec_id)
        if spec_id_key is not None:
            seen_id_counts[spec_id_key] = seen_id_counts.get(spec_id_key, 0) + 1

        status = read_frontmatter_value(content, "status").strip().lower()
        is_completed = status in _SCANNER_COMPLETED_STATUSES
        fm_project_id = read_frontmatter_value(content, "project_id").strip()
        fm_repo_path = read_frontmatter_value(content, "repo_path").strip()
        fm_target_branch = read_frontmatter_value(content, "target_branch").strip() or None
        project_id = _resolve_spec_project_id(fm_project_id, fm_repo_path)

        entry = _ActiveSpecEntry(
            spec_id=raw_spec_id or None,
            spec_id_key=spec_id_key,
            slug=md.stem,
            abs_path=str(md.resolve()),
            status=status,
            project_id=project_id,
            repo_path=fm_repo_path or None,
            target_branch=fm_target_branch,
            baseline_dt=_spec_baseline_dt(content, md),
            spec_revision=read_spec_revision(content),
            completed=is_completed,
        )
        parsed_entries.append(entry)

    index.conflicted_ids = {k for k, count in seen_id_counts.items() if count > 1}

    for entry in parsed_entries:
        index.by_path[entry.abs_path] = entry
        if entry.completed:
            continue
        index.by_slug[entry.slug] = entry
        if entry.repo_path:
            index.unfinished_repo_paths.append(entry.repo_path)
        if entry.spec_id_key and entry.spec_id_key not in index.conflicted_ids:
            index.by_id[entry.spec_id_key] = entry

    return index


def _get_slug_map(specs_dir: Optional[Path] = None) -> dict[str, str]:
    """Return {slug: absolute_path_str} for all top-level specs under SPECS_DIR."""
    d = specs_dir if specs_dir is not None else SPECS_DIR
    if not d.is_dir():
        return {}
    return {md.stem: str(md.resolve()) for md in d.glob("*.md")}


def _parse_git_log_output(stdout: str) -> list[dict]:
    """Parse git log output formatted with _GIT_LOG_PRETTY into commit dicts."""
    commits: list[dict] = []
    if not stdout:
        return commits
    for raw_record in stdout.split("\x1e"):
        record = raw_record.lstrip("\r\n")
        if not record.strip():
            continue
        parts = record.split("\x1f", 3)
        if len(parts) != 4:
            continue
        commit_hash = parts[0].strip()
        author = parts[1].strip()
        committed_at = parts[2].strip()
        message = parts[3].rstrip()
        if not commit_hash:
            continue
        commits.append(
            {
                "hash": commit_hash,
                "author": author,
                "committed_at": committed_at,
                "message": message,
            }
        )
    return commits


def _recent_commits(repo_path: Path, n: int = 5, *, timeout: float = 10.0) -> list[dict]:
    """Return the last N commits as list of {hash, author, committed_at, message}."""
    try:
        result = subprocess.run(
            ["git", "-C", str(repo_path), "log", f"-{n}", _GIT_LOG_PRETTY],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        if result.returncode != 0:
            return []
        return _parse_git_log_output(result.stdout)
    except Exception:
        logger.debug("spec_commit_scanner: git log failed", exc_info=True)
        return []


def _run_git(repo_path: Path, args: list[str], *, timeout: float = 5.0) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo_path), *args],
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def _fetch_commits_by_shas(
    repo_path: Path,
    shas: list[str],
    *,
    timeout: float = 5.0,
) -> list[dict]:
    if not shas:
        return []
    proc = _run_git(
        repo_path,
        ["show", "--no-patch", _GIT_LOG_PRETTY, *shas],
        timeout=timeout,
    )
    if proc.returncode != 0:
        return []
    return _parse_git_log_output(proc.stdout)


def _commits_since_checkpoint(
    repo_path: Path,
    ref_name: str,
    checkpoint_sha: Optional[str],
    *,
    head_sha: Optional[str] = None,
    max_commits: int = DEFAULT_MAX_COMMITS_PER_REF,
    last_updated_at: Optional[str] = None,
    fallback_base_sha: Optional[str] = None,
    timeout: float = DEFAULT_PER_REPO_TIMEOUT_SECONDS,
) -> tuple[list[dict], Optional[str]]:
    """Return chronological commits since checkpoint_sha and the new checkpoint SHA.

    Handles three cases cleanly:
    1. Normal fast-forward: walks ``checkpoint_sha..ref`` chronologically up to
       ``max_commits`` and advances checkpoint to the last processed commit SHA.
    2. Rebase / force-push (``checkpoint_sha`` is no longer an ancestor of ref):
       falls back to ``git log --since=<last_updated_at> -n <max_commits>``
       and advances checkpoint to the current ref HEAD.
    3. New ref without a prior checkpoint (when ``fallback_base_sha`` is given
       or ``establish_baseline`` is False): walks ``fallback_base_sha..ref``
       if ancestor, otherwise falls back to bounded ``git log``.
    """
    full_ref = f"refs/heads/{ref_name}"
    resolved_head = head_sha
    if not resolved_head:
        proc_head = _run_git(repo_path, ["rev-parse", "--verify", full_ref], timeout=timeout)
        if proc_head.returncode != 0:
            return [], checkpoint_sha
        resolved_head = proc_head.stdout.strip()
    if not resolved_head:
        return [], checkpoint_sha

    base_sha = checkpoint_sha or fallback_base_sha
    if base_sha:
        if base_sha == resolved_head:
            return [], resolved_head

        ancestor_check = _run_git(
            repo_path,
            ["merge-base", "--is-ancestor", base_sha, full_ref],
            timeout=timeout,
        )
        if ancestor_check.returncode == 0:
            rev_proc = _run_git(
                repo_path,
                ["rev-list", "--reverse", f"{base_sha}..{full_ref}"],
                timeout=timeout,
            )
            if rev_proc.returncode != 0:
                return [], checkpoint_sha
            shas = [line.strip() for line in rev_proc.stdout.splitlines() if line.strip()]
            if not shas:
                return [], resolved_head
            batch = shas[:max_commits]
            commits = _fetch_commits_by_shas(repo_path, batch, timeout=timeout)
            if not commits:
                # Reading the commits failed: keep the old checkpoint so the
                # next tick retries them instead of skipping them for good.
                return [], checkpoint_sha
            return commits, batch[-1]

        # Rebased / force-pushed or diverged branch: recover safely using --since
        log_args = ["log"]
        if last_updated_at:
            log_args.append(f"--since={last_updated_at}")
        log_args.extend([f"-n{max_commits}", _GIT_LOG_PRETTY, full_ref])
        log_proc = _run_git(repo_path, log_args, timeout=timeout)
        if log_proc.returncode != 0:
            return [], resolved_head
        commits = list(reversed(_parse_git_log_output(log_proc.stdout)))
        return commits, resolved_head

    # No checkpoint and no fallback base (e.g. establish_baseline=False)
    log_proc = _run_git(
        repo_path,
        ["log", f"-n{max_commits}", _GIT_LOG_PRETTY, full_ref],
        timeout=timeout,
    )
    if log_proc.returncode != 0:
        return [], resolved_head
    commits = list(reversed(_parse_git_log_output(log_proc.stdout)))
    return commits, resolved_head


def _list_repo_refs(
    repo_path: Path,
    target_branch: str,
    *,
    priority_branches: Optional[set[str]] = None,
    max_refs: int = DEFAULT_MAX_REFS_PER_REPO,
    timeout: float = DEFAULT_PER_REPO_TIMEOUT_SECONDS,
) -> list[tuple[str, str]]:
    """Return ordered list of (branch_name, head_sha) with target_branch first."""
    proc = _run_git(
        repo_path,
        [
            "for-each-ref",
            "--sort=-committerdate",
            "--format=%(refname:short)\t%(objectname)",
            "refs/heads/",
        ],
        timeout=timeout,
    )
    if proc.returncode != 0:
        return []

    by_name: dict[str, str] = {}
    ordered_names: list[str] = []
    for line in proc.stdout.splitlines():
        if not line.strip():
            continue
        parts = line.split("\t", 1)
        if len(parts) != 2:
            continue
        name = parts[0].strip()
        sha = parts[1].strip()
        if name and sha:
            by_name[name] = sha
            ordered_names.append(name)

    selected: list[str] = []
    if target_branch in by_name:
        selected.append(target_branch)

    if priority_branches:
        for branch in sorted(priority_branches):
            if branch in by_name and branch not in selected:
                selected.append(branch)

    for name in ordered_names:
        if len(selected) >= max_refs:
            break
        if name not in selected:
            selected.append(name)

    return [(name, by_name[name]) for name in selected[:max_refs]]


def _slugs_in_message(message: str, slug_map: dict[str, str]) -> list[str]:
    """Return absolute spec paths whose slug appears as a whole word in message."""
    found: list[str] = []
    for slug, abs_path in slug_map.items():
        if re.search(r"\b" + re.escape(slug) + r"\b", message, re.IGNORECASE):
            found.append(abs_path)
    return found


def _task_ids_in_message(message: str) -> list[str]:
    """Return task IDs (digit strings) mentioned via →NNNN or ->NNNN in message."""
    return [m.group(1) for m in _TASK_ID_RE.finditer(message)]


def _spec_ids_in_message(message: str) -> list[str]:
    """Return deduplicated normalized spec ID keys mentioned in message."""
    found: list[str] = []
    for m in SPEC_ID_REF_RE.finditer(message or ""):
        key = _normalize_spec_id_key(m.group(1))
        if key and key not in found:
            found.append(key)
    return found


def _closed_spec_ids_in_message(message: str) -> list[str]:
    """Return deduplicated normalized spec ID keys explicitly closed via Closes S###."""
    found: list[str] = []
    for m in CLOSES_SPEC_RE.finditer(message or ""):
        key = _normalize_spec_id_key(m.group(1))
        if key and key not in found:
            found.append(key)
    return found


def _spec_path_for_task(task_id: str) -> Optional[str]:
    """Look up which spec owns task_id via the in-memory _spec_task_origin map."""
    try:
        from routers.specs import _spec_task_origin  # type: ignore[import]

        return _spec_task_origin.get(task_id)
    except Exception:
        return None


async def _record_passive_claim(spec_path: str, author: str) -> None:
    """Record a passive claim directly into _spec_claims (no HTTP round-trip).

    Calls _ensure_decomposed so the spec gets tasks if it hasn't been built
    yet, then appends a {source: passive} claim entry.
    """
    try:
        from routers.specs import _spec_claims, _ensure_decomposed  # type: ignore[import]
    except Exception:
        logger.debug("spec_commit_scanner: could not import spec claim state")
        return

    tasks = await _ensure_decomposed(spec_path)
    task_ids = [str(t.get("id", "")).lstrip("→") for t in tasks]

    claim: dict = {
        "agent": f"passive/{author}",
        "source": "passive",
        "started_at": datetime.now(_tz.utc).isoformat(),
        "task_ids": task_ids,
    }
    if spec_path not in _spec_claims:
        _spec_claims[spec_path] = []
    _spec_claims[spec_path].append(claim)
    logger.info("spec_commit_scanner: passive claim recorded for %s (author=%s)", spec_path, author)


def _call_fire_spec_complete_notification(spec_path: str) -> None:
    try:
        from routers.specs import _fire_spec_complete_notification  # type: ignore[import]

        _fire_spec_complete_notification(spec_path)
    except Exception:
        logger.debug("spec_commit_scanner: spec complete notification failed for %s", spec_path, exc_info=True)


def _schedule_completion_notification(spec_path: str) -> None:
    """Fire _fire_spec_complete_notification in a background thread task."""
    try:
        task = asyncio.create_task(
            asyncio.to_thread(_call_fire_spec_complete_notification, spec_path)
        )
        _background_tasks.add(task)
        task.add_done_callback(_background_tasks.discard)
    except RuntimeError:
        _call_fire_spec_complete_notification(spec_path)


def _complete_spec_sync(
    spec_path: str,
    closed_at_iso: str,
    *,
    locks_dir: Optional[Path] = None,
) -> bool:
    """Atomically set status: complete and closed_at if spec is not already completed."""

    def _mutator(text: str, _rev: int) -> tuple[str, bool]:
        current_status = read_frontmatter_value(text, "status").strip().lower()
        if current_status in _SCANNER_COMPLETED_STATUSES:
            return text, False
        updated = upsert_frontmatter_key(text, "status", "complete")
        updated = upsert_frontmatter_key(updated, "closed_at", closed_at_iso)
        return updated, True

    _, _, did_complete = mutate_spec_locked(
        spec_path,
        _mutator,
        bump_revision=True,
        locks_dir=locks_dir,
    )
    return bool(did_complete)


def _default_checkpoints_path() -> Path:
    return youros_home() / "spec_scanner_checkpoints.json"


def _load_checkpoints(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {"version": 1, "round_robin_cursor": 0, "repos": {}}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return {"version": 1, "round_robin_cursor": 0, "repos": {}}
        repos = raw.get("repos")
        if not isinstance(repos, dict):
            repos = {}
        cursor = raw.get("round_robin_cursor", 0)
        if not isinstance(cursor, int) or cursor < 0:
            cursor = 0
        return {
            "version": 1,
            "round_robin_cursor": cursor,
            "repos": repos,
        }
    except (OSError, json.JSONDecodeError):
        return {"version": 1, "round_robin_cursor": 0, "repos": {}}


def _save_checkpoints(path: Path, state: dict[str, Any]) -> None:
    try:
        atomic_write_json(path, state)
    except OSError:
        logger.warning("spec_commit_scanner: failed to save checkpoints to %s", path, exc_info=True)


def _scan_repo_refs_sync(
    repo_info: dict[str, Any],
    repo_checkpoint: Optional[dict[str, Any]],
    *,
    priority_branches: Optional[set[str]] = None,
    establish_baseline: bool = True,
    max_commits_per_ref: int = DEFAULT_MAX_COMMITS_PER_REF,
    max_refs_per_repo: int = DEFAULT_MAX_REFS_PER_REPO,
    timeout: float = DEFAULT_PER_REPO_TIMEOUT_SECONDS,
) -> tuple[list[tuple[str, list[dict]]], dict[str, Any]]:
    """Scan all selected refs of one canonical repo synchronously (run in worker thread)."""
    repo_path = Path(repo_info["canonical_repo_path"])
    target_branch = str(repo_info.get("target_branch") or "main")
    now_iso = _utc_now_iso()

    existing_refs = {}
    if isinstance(repo_checkpoint, dict) and isinstance(repo_checkpoint.get("refs"), dict):
        existing_refs = dict(repo_checkpoint["refs"])
    repo_seen_before = bool(existing_refs)
    repo_last_scanned = (
        repo_checkpoint.get("last_scanned_at")
        if isinstance(repo_checkpoint, dict)
        else None
    )

    # Target branch checkpoint SHA serves as a clean merge-base floor for newly
    # created branches on an already-checkpointed repo.
    target_cp_entry = existing_refs.get(target_branch)
    target_cp_sha = (
        target_cp_entry.get("sha")
        if isinstance(target_cp_entry, dict) and isinstance(target_cp_entry.get("sha"), str)
        else None
    )

    refs = _list_repo_refs(
        repo_path,
        target_branch,
        priority_branches=priority_branches,
        max_refs=max_refs_per_repo,
        timeout=timeout,
    )

    ref_commits: list[tuple[str, list[dict]]] = []
    updated_refs: dict[str, Any] = dict(existing_refs)

    for ref_name, head_sha in refs:
        cp_entry = existing_refs.get(ref_name)
        cp_sha = (
            cp_entry.get("sha")
            if isinstance(cp_entry, dict) and isinstance(cp_entry.get("sha"), str)
            else None
        )
        cp_updated_at = (
            cp_entry.get("updated_at")
            if isinstance(cp_entry, dict) and isinstance(cp_entry.get("updated_at"), str)
            else repo_last_scanned
        )

        # First-time baseline for a never-before-seen repository: record HEAD
        # without scanning historical commits.
        if cp_sha is None and not repo_seen_before and establish_baseline:
            updated_refs[ref_name] = {"sha": head_sha, "updated_at": now_iso}
            continue

        fallback_base = target_cp_sha if (cp_sha is None and repo_seen_before) else None
        commits, new_sha = _commits_since_checkpoint(
            repo_path,
            ref_name,
            cp_sha,
            head_sha=head_sha,
            max_commits=max_commits_per_ref,
            last_updated_at=cp_updated_at,
            fallback_base_sha=fallback_base,
            timeout=timeout,
        )
        if commits:
            ref_commits.append((ref_name, commits))
        if new_sha:
            updated_refs[ref_name] = {"sha": new_sha, "updated_at": now_iso}

    new_repo_checkpoint = {
        "last_scanned_at": now_iso,
        "refs": updated_refs,
    }
    return ref_commits, new_repo_checkpoint


async def _collect_candidate_repo_paths(spec_index: _SpecIndex) -> list[str | Path]:
    """Collect candidate repo paths from unfinished specs, discovered repos, and PROJECT_ROOT."""
    candidates: list[str | Path] = []
    candidates.extend(spec_index.unfinished_repo_paths)

    try:
        from routers import projects as projects_router  # type: ignore[import]

        payload = await projects_router.list_git_repos()
        repos = payload.get("repos", []) if isinstance(payload, dict) else []
        for item in repos:
            if isinstance(item, dict):
                path_val = item.get("path") or item.get("canonical_repo_path")
                if isinstance(path_val, str) and path_val.strip():
                    candidates.append(path_val.strip())
    except Exception:
        logger.debug("spec_commit_scanner: could not list git repos", exc_info=True)

    try:
        from config import PROJECT_ROOT  # type: ignore[import]

        if PROJECT_ROOT:
            candidates.append(Path(PROJECT_ROOT))
    except Exception:
        pass

    return candidates


def _commit_is_older_than_spec(commit: dict, spec: _ActiveSpecEntry) -> bool:
    if spec.baseline_dt is None:
        return False
    commit_dt = _parse_iso_datetime(commit.get("committed_at"))
    if commit_dt is None:
        return False
    return commit_dt < spec.baseline_dt


def _commit_summary_line(message: str) -> str:
    if not message:
        return ""
    first_line = message.splitlines()[0].strip()
    return first_line[:200]


async def scan_all_repos(
    *,
    specs_dir: Optional[Path] = None,
    checkpoints_path: Optional[Path] = None,
    receipts_dir: Optional[Path] = None,
    repo_paths: Optional[list[str | Path]] = None,
    establish_baseline: bool = True,
    max_commits_per_ref: int = DEFAULT_MAX_COMMITS_PER_REF,
    max_refs_per_repo: int = DEFAULT_MAX_REFS_PER_REPO,
    per_repo_timeout_seconds: float = DEFAULT_PER_REPO_TIMEOUT_SECONDS,
    tick_budget_seconds: float = DEFAULT_TICK_BUDGET_SECONDS,
    completion_policy: Optional[str] = None,
    locks_dir: Optional[Path] = None,
) -> dict[str, Any]:
    """Scan canonical repositories fairly with persistent checkpoints and policy handling."""
    if _scan_lock.locked():
        return {
            "skipped_overlapping": True,
            "repos_scanned": 0,
            "commits_scanned": 0,
            "claims_recorded": 0,
            "receipts_recorded": 0,
            "specs_completed": 0,
        }

    async with _scan_lock:
        cp_path = Path(checkpoints_path) if checkpoints_path is not None else _default_checkpoints_path()
        spec_index = await asyncio.to_thread(_build_spec_index, specs_dir)
        checkpoints = await asyncio.to_thread(_load_checkpoints, cp_path)

        if repo_paths is not None:
            raw_candidates: list[str | Path] = list(repo_paths)
        else:
            raw_candidates = await _collect_candidate_repo_paths(spec_index)

        canonical_repos = await asyncio.to_thread(deduplicate_canonical_repos, raw_candidates)
        if not canonical_repos:
            return {
                "skipped_overlapping": False,
                "repos_scanned": 0,
                "commits_scanned": 0,
                "claims_recorded": 0,
                "receipts_recorded": 0,
                "specs_completed": 0,
            }

        # Map project_id -> custom spec target_branches so they are prioritized.
        priority_by_project: dict[str, set[str]] = {}
        for spec in spec_index.by_id.values():
            if spec.project_id and spec.target_branch:
                priority_by_project.setdefault(spec.project_id, set()).add(spec.target_branch)

        n_repos = len(canonical_repos)
        cursor = int(checkpoints.get("round_robin_cursor", 0) or 0) % n_repos
        ordered_repos = canonical_repos[cursor:] + canonical_repos[:cursor]

        policy = completion_policy or get_spec_completion_policy()
        repos_cp: dict[str, Any] = checkpoints.setdefault("repos", {})

        repos_scanned = 0
        commits_scanned = 0
        claims_recorded = 0
        receipts_recorded = 0
        specs_completed = 0
        processed_count = 0

        tick_start = time.monotonic()

        for repo_info in ordered_repos:
            elapsed = time.monotonic() - tick_start
            if processed_count > 0 and elapsed >= tick_budget_seconds:
                break

            canonical_key = repo_info["canonical_repo_path"]
            repo_project_id = repo_info["project_id"]
            repo_target_branch = repo_info["target_branch"]
            existing_repo_cp = repos_cp.get(canonical_key)

            remaining = tick_budget_seconds - elapsed
            call_timeout = (
                per_repo_timeout_seconds
                if processed_count == 0
                else min(per_repo_timeout_seconds, max(0.1, remaining))
            )

            try:
                ref_commits, new_repo_cp = await asyncio.wait_for(
                    asyncio.to_thread(
                        _scan_repo_refs_sync,
                        repo_info,
                        existing_repo_cp,
                        priority_branches=priority_by_project.get(repo_project_id),
                        establish_baseline=establish_baseline,
                        max_commits_per_ref=max_commits_per_ref,
                        max_refs_per_repo=max_refs_per_repo,
                        timeout=per_repo_timeout_seconds,
                    ),
                    timeout=call_timeout,
                )
            except asyncio.TimeoutError:
                logger.warning(
                    "spec_commit_scanner: timed out scanning %s after %.2fs",
                    canonical_key,
                    call_timeout,
                )
                processed_count += 1
                continue
            except Exception:
                logger.exception("spec_commit_scanner: failed scanning %s", canonical_key)
                processed_count += 1
                continue

            repos_cp[canonical_key] = new_repo_cp
            repos_scanned += 1
            processed_count += 1

            # Build slug map eligible for this repo: unlinked specs + specs linked to this repo.
            eligible_slug_map = {
                slug: entry.abs_path
                for slug, entry in spec_index.by_slug.items()
                if not entry.completed
                and (entry.project_id is None or entry.project_id == repo_project_id)
            }

            for ref_name, commits in ref_commits:
                for commit in commits:
                    commits_scanned += 1
                    msg = commit.get("message") or ""
                    author = commit.get("author") or "unknown"
                    commit_sha = commit.get("hash") or ""
                    committed_at = commit.get("committed_at") or _utc_now_iso()

                    claimed_paths_this_commit: set[str] = set()

                    closed_keys = _closed_spec_ids_in_message(msg)
                    closed_set = set(closed_keys)
                    mentioned_keys = _spec_ids_in_message(msg)

                    # 1. Handle explicit Closes S### matches (linked specs in matching repo only)
                    for spec_key in closed_keys:
                        if spec_key in spec_index.conflicted_ids:
                            continue
                        spec = spec_index.by_id.get(spec_key)
                        if spec is None or spec.completed:
                            continue
                        if spec.project_id is None or spec.project_id != repo_project_id:
                            continue
                        if _commit_is_older_than_spec(commit, spec):
                            continue

                        spec_target = spec.target_branch or repo_target_branch or "main"
                        is_target_branch = ref_name == spec_target
                        delivery_event = "merged" if is_target_branch else "implementation_reported"

                        receipt_payload = {
                            "spec_id": spec.spec_id or spec_key,
                            "project_id": repo_project_id,
                            "repo_path": canonical_key,
                            "branch": ref_name,
                            "commit_sha": commit_sha,
                            "source": "spec_commit_scanner",
                            "reported_at": committed_at,
                            "summary": _commit_summary_line(msg),
                            "evidence_source": "git_detected",
                            "spec_revision": str(spec.spec_revision),
                            "delivery_event": delivery_event,
                        }
                        try:
                            _, created = await asyncio.to_thread(
                                record_receipt,
                                spec.spec_id or spec_key,
                                receipt_payload,
                                receipts_dir=receipts_dir,
                            )
                            if created:
                                receipts_recorded += 1
                        except Exception:
                            logger.exception(
                                "spec_commit_scanner: receipt failed for %s commit=%s",
                                spec_key,
                                commit_sha,
                            )

                        if is_target_branch:
                            if policy == "complete_on_merge":
                                try:
                                    did_complete = await asyncio.to_thread(
                                        _complete_spec_sync,
                                        spec.abs_path,
                                        _utc_now_iso(),
                                        locks_dir=locks_dir,
                                    )
                                    if did_complete:
                                        spec.completed = True
                                        specs_completed += 1
                                        _schedule_completion_notification(spec.abs_path)
                                except Exception:
                                    logger.exception(
                                        "spec_commit_scanner: failed completing %s commit=%s",
                                        spec.abs_path,
                                        commit_sha,
                                    )
                            # For require_review / complete_on_report, keep status as-is
                            # so delivery_state surfaces as "merged".
                        else:
                            if spec.abs_path not in claimed_paths_this_commit:
                                try:
                                    await _record_passive_claim(spec.abs_path, author)
                                    claimed_paths_this_commit.add(spec.abs_path)
                                    claims_recorded += 1
                                except Exception:
                                    logger.exception(
                                        "spec_commit_scanner: claim failed for %s commit=%s",
                                        spec.abs_path,
                                        commit_sha,
                                    )

                    # 2. Handle plain S### mentions (excluding IDs already handled as Closes)
                    for spec_key in mentioned_keys:
                        if spec_key in closed_set or spec_key in spec_index.conflicted_ids:
                            continue
                        spec = spec_index.by_id.get(spec_key)
                        if spec is None or spec.completed:
                            continue
                        if spec.project_id is None or spec.project_id != repo_project_id:
                            continue
                        if _commit_is_older_than_spec(commit, spec):
                            continue

                        receipt_payload = {
                            "spec_id": spec.spec_id or spec_key,
                            "project_id": repo_project_id,
                            "repo_path": canonical_key,
                            "branch": ref_name,
                            "commit_sha": commit_sha,
                            "source": "spec_commit_scanner",
                            "reported_at": committed_at,
                            "summary": _commit_summary_line(msg),
                            "evidence_source": "git_detected",
                            "spec_revision": str(spec.spec_revision),
                            "delivery_event": "progress",
                        }
                        try:
                            _, created = await asyncio.to_thread(
                                record_receipt,
                                spec.spec_id or spec_key,
                                receipt_payload,
                                receipts_dir=receipts_dir,
                            )
                            if created:
                                receipts_recorded += 1
                        except Exception:
                            logger.exception(
                                "spec_commit_scanner: progress receipt failed for %s commit=%s",
                                spec_key,
                                commit_sha,
                            )

                        if spec.abs_path not in claimed_paths_this_commit:
                            try:
                                await _record_passive_claim(spec.abs_path, author)
                                claimed_paths_this_commit.add(spec.abs_path)
                                claims_recorded += 1
                            except Exception:
                                logger.exception(
                                    "spec_commit_scanner: claim failed for %s commit=%s",
                                    spec.abs_path,
                                    commit_sha,
                                )

                    # 3. Legacy filename-slug and task-ID passive claims
                    legacy_paths: list[str] = []
                    for abs_path in _slugs_in_message(msg, eligible_slug_map):
                        entry = spec_index.by_path.get(abs_path)
                        if entry is not None and _commit_is_older_than_spec(commit, entry):
                            continue
                        if abs_path not in legacy_paths:
                            legacy_paths.append(abs_path)

                    for task_id in _task_ids_in_message(msg):
                        sp = _spec_path_for_task(task_id)
                        if not sp:
                            continue
                        entry = spec_index.by_path.get(sp)
                        if entry is not None:
                            if entry.completed:
                                continue
                            if entry.project_id is not None and entry.project_id != repo_project_id:
                                continue
                            if _commit_is_older_than_spec(commit, entry):
                                continue
                        if sp not in legacy_paths:
                            legacy_paths.append(sp)

                    for sp in legacy_paths:
                        if sp in claimed_paths_this_commit:
                            continue
                        try:
                            await _record_passive_claim(sp, author)
                            claimed_paths_this_commit.add(sp)
                            claims_recorded += 1
                        except Exception:
                            logger.exception(
                                "spec_commit_scanner: claim failed for %s commit=%s",
                                sp,
                                commit_sha,
                            )

        checkpoints["round_robin_cursor"] = (cursor + processed_count) % n_repos
        await asyncio.to_thread(_save_checkpoints, cp_path, checkpoints)

        return {
            "skipped_overlapping": False,
            "repos_scanned": repos_scanned,
            "commits_scanned": commits_scanned,
            "claims_recorded": claims_recorded,
            "receipts_recorded": receipts_recorded,
            "specs_completed": specs_completed,
        }


async def scan_and_claim(
    repo_path: Optional[Path] = None,
    specs_dir: Optional[Path] = None,
    seen_commits: Optional[set] = None,
) -> dict:
    """Scan recent commits in a single repo and record passive claims for spec matches.

    Preserves the legacy single-repo API and return shape
    ``{"commits_scanned": int, "claims_recorded": int}``.
    """
    if repo_path is None:
        from config import PROJECT_ROOT  # type: ignore[import]

        repo_path = Path(PROJECT_ROOT)

    if seen_commits is None:
        seen_commits = _seen_commits

    slug_map = _get_slug_map(specs_dir)
    # Offload blocking git log subprocess to a worker thread so the event loop stays free.
    commits = await asyncio.to_thread(_recent_commits, repo_path)

    commits_scanned = 0
    claims_recorded = 0

    for commit in commits:
        h = commit["hash"]
        if h in seen_commits:
            continue
        seen_commits.add(h)
        commits_scanned += 1

        msg = commit["message"]
        author = commit["author"]

        spec_paths: list[str] = []

        for abs_path in _slugs_in_message(msg, slug_map):
            if abs_path not in spec_paths:
                spec_paths.append(abs_path)

        for task_id in _task_ids_in_message(msg):
            sp = _spec_path_for_task(task_id)
            if sp and sp not in spec_paths:
                spec_paths.append(sp)

        for sp in spec_paths:
            try:
                await _record_passive_claim(sp, author)
                claims_recorded += 1
            except Exception:
                logger.exception("spec_commit_scanner: claim failed for %s commit=%s", sp, h)

    return {"commits_scanned": commits_scanned, "claims_recorded": claims_recorded}


# ---------------------------------------------------------------------------
# Read-only outside-work discovery (Wave 1D)
# ---------------------------------------------------------------------------

_C_ESCAPE_BYTES: dict[str, int] = {
    "a": 0x07,
    "b": 0x08,
    "t": 0x09,
    "n": 0x0A,
    "v": 0x0B,
    "f": 0x0C,
    "r": 0x0D,
    '"': 0x22,
    "\\": 0x5C,
}


@dataclass(frozen=True)
class _IsolatedWorkspace:
    project_id: str
    canonical_repo_path: str
    git_dir: Path
    worktree_dir: Optional[Path]
    worktree_requested: bool
    worktree_missing: bool


def _empty_uncommitted() -> dict[str, Any]:
    return {"has_uncommitted": False, "count": 0, "files": []}


def _run_git_readonly(
    repo_path: Path,
    args: list[str],
    *,
    timeout: float = DEFAULT_PER_REPO_TIMEOUT_SECONDS,
) -> subprocess.CompletedProcess[str]:
    """Run git without taking optional locks so .git/index is never written."""
    cmd = ["git", "-C", str(repo_path), *args]
    env = os.environ.copy()
    env["GIT_OPTIONAL_LOCKS"] = "0"
    try:
        return subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            env=env,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        logger.debug("spec_commit_scanner: read-only git call failed: %s", exc)
        return subprocess.CompletedProcess(cmd, returncode=-1, stdout="", stderr=str(exc))


def _verify_git_root_identity(
    raw_path: str | Path,
    *,
    timeout: float = DEFAULT_PER_REPO_TIMEOUT_SECONDS,
) -> Optional[tuple[Path, RepoIdentity]]:
    """Verify raw_path is an actual git repository or worktree root (never a child folder)."""
    if raw_path is None:
        return None
    raw_str = str(raw_path).strip()
    if not raw_str or "\x00" in raw_str:
        return None
    try:
        resolved = Path(raw_str).expanduser().resolve()
    except (OSError, ValueError):
        return None
    if not resolved.is_dir() or not is_git_repo(resolved):
        return None

    top_proc = _run_git_readonly(resolved, ["rev-parse", "--show-toplevel"], timeout=timeout)
    if top_proc.returncode != 0:
        return None
    top_raw = (top_proc.stdout or "").strip()
    if not top_raw:
        return None
    try:
        if Path(top_raw).resolve() != resolved:
            return None
    except (OSError, ValueError):
        return None

    try:
        identity = resolve_repo_identity(resolved)
    except Exception:
        return None
    return resolved, identity


def _resolve_isolated_workspace(
    repo_path: Optional[str | Path] = None,
    *,
    worktree_path: Optional[str | Path] = None,
    expected_project_id: Optional[str] = None,
    timeout: float = DEFAULT_PER_REPO_TIMEOUT_SECONDS,
) -> Optional[_IsolatedWorkspace]:
    """Resolve and enforce strict single-project isolation across repo_path and worktree_path.

    Never falls back to global PROJECT_ROOT or process working directory.
    """
    expected_pid = (expected_project_id or "").strip() or None
    has_repo = repo_path is not None and bool(str(repo_path).strip())
    has_wt = worktree_path is not None and bool(str(worktree_path).strip())

    if not has_repo and not has_wt:
        return None

    repo_verified: Optional[tuple[Path, RepoIdentity]] = None
    if has_repo and repo_path is not None:
        repo_verified = _verify_git_root_identity(repo_path, timeout=timeout)
        if repo_verified is None:
            return None
        _, repo_identity = repo_verified
        if expected_pid is not None and repo_identity.project_id != expected_pid:
            return None

    if has_wt and worktree_path is not None:
        wt_str = str(worktree_path).strip()
        if "\x00" in wt_str:
            return None
        try:
            wt_candidate = Path(wt_str).expanduser().resolve()
        except (OSError, ValueError):
            return None

        if not wt_candidate.exists():
            if repo_verified is None:
                return None
            repo_resolved, repo_identity = repo_verified
            return _IsolatedWorkspace(
                project_id=repo_identity.project_id,
                canonical_repo_path=repo_identity.canonical_repo_path,
                git_dir=repo_resolved,
                worktree_dir=None,
                worktree_requested=True,
                worktree_missing=True,
            )

        wt_verified = _verify_git_root_identity(wt_candidate, timeout=timeout)
        if wt_verified is None:
            return None
        wt_resolved, wt_identity = wt_verified
        if expected_pid is not None and wt_identity.project_id != expected_pid:
            return None
        if repo_verified is not None:
            _, repo_identity = repo_verified
            if (
                wt_identity.project_id != repo_identity.project_id
                or wt_identity.canonical_repo_path != repo_identity.canonical_repo_path
            ):
                return None
        return _IsolatedWorkspace(
            project_id=wt_identity.project_id,
            canonical_repo_path=wt_identity.canonical_repo_path,
            git_dir=wt_resolved,
            worktree_dir=wt_resolved,
            worktree_requested=True,
            worktree_missing=False,
        )

    assert repo_verified is not None
    repo_resolved, repo_identity = repo_verified
    return _IsolatedWorkspace(
        project_id=repo_identity.project_id,
        canonical_repo_path=repo_identity.canonical_repo_path,
        git_dir=repo_resolved,
        worktree_dir=None,
        worktree_requested=False,
        worktree_missing=False,
    )


def verify_project_repo_isolation(
    repo_path: Optional[str | Path] = None,
    *,
    worktree_path: Optional[str | Path] = None,
    expected_project_id: Optional[str] = None,
    timeout: float = DEFAULT_PER_REPO_TIMEOUT_SECONDS,
) -> Optional[RepoIdentity]:
    """Return verified RepoIdentity when paths belong to one isolated git project, else None."""
    workspace = _resolve_isolated_workspace(
        repo_path=repo_path,
        worktree_path=worktree_path,
        expected_project_id=expected_project_id,
        timeout=timeout,
    )
    if workspace is None:
        return None
    target = workspace.worktree_dir or workspace.git_dir
    return resolve_repo_identity(target)


def _current_checked_out_branch(
    target_dir: Path,
    *,
    timeout: float = DEFAULT_PER_REPO_TIMEOUT_SECONDS,
) -> Optional[str]:
    proc = _run_git_readonly(
        target_dir,
        ["symbolic-ref", "--quiet", "--short", "HEAD"],
        timeout=timeout,
    )
    if proc.returncode != 0:
        return None
    branch = (proc.stdout or "").strip()
    return branch or None


def _unquote_git_path(raw: str) -> str:
    """Decode C-quoted path strings emitted by git status --porcelain=v1."""
    if len(raw) < 2 or not (raw.startswith('"') and raw.endswith('"')):
        return raw
    inner = raw[1:-1]
    out = bytearray()
    i = 0
    n = len(inner)
    while i < n:
        ch = inner[i]
        if ch != "\\":
            out.extend(ch.encode("utf-8"))
            i += 1
            continue
        i += 1
        if i >= n:
            out.append(0x5C)
            break
        esc = inner[i]
        if esc in "01234567":
            oct_digits = esc
            i += 1
            for _ in range(2):
                if i < n and inner[i] in "01234567":
                    oct_digits += inner[i]
                    i += 1
                else:
                    break
            out.append(int(oct_digits, 8) & 0xFF)
        elif esc in _C_ESCAPE_BYTES:
            out.append(_C_ESCAPE_BYTES[esc])
            i += 1
        else:
            out.extend(esc.encode("utf-8"))
            i += 1
    return out.decode("utf-8", errors="replace")


def _extract_porcelain_target_path(raw_path: str, is_rename_or_copy: bool) -> str:
    if not is_rename_or_copy:
        return _unquote_git_path(raw_path)
    if raw_path.startswith('"'):
        i = 1
        n = len(raw_path)
        while i < n:
            if raw_path[i] == "\\" and i + 1 < n:
                i += 2
                continue
            if raw_path[i] == '"':
                i += 1
                break
            i += 1
        if raw_path[i : i + 4] == " -> ":
            return _unquote_git_path(raw_path[i + 4 :])
    if " -> " in raw_path:
        return _unquote_git_path(raw_path.split(" -> ", 1)[1])
    return _unquote_git_path(raw_path)


def _parse_porcelain_v1_status(stdout: str) -> list[dict[str, str]]:
    """Parse git status --porcelain=v1 -uall lines into normalized file records."""
    files: list[dict[str, str]] = []
    if not stdout:
        return files
    for raw_line in stdout.splitlines():
        line = raw_line.rstrip("\r\n")
        if len(line) < 4 or line[2] != " ":
            continue
        x = line[0]
        y = line[1]
        xy = line[:2]
        raw_path = line[3:]
        if xy == "!!":
            continue
        if xy == "??":
            files.append({"path": _unquote_git_path(raw_path), "status": "untracked"})
            continue

        is_rename_or_copy = x in ("R", "C") or y in ("R", "C")
        path = _extract_porcelain_target_path(raw_path, is_rename_or_copy)

        if y == "D" or (x == "D" and y in (" ", "D")):
            status = "deleted"
        elif x == "R" or y == "R":
            status = "renamed"
        elif (x in ("A", "C") and y != "U" and x != "U") or (y in ("A", "C") and x == " "):
            status = "added"
        else:
            status = "modified"

        files.append({"path": path, "status": status})
    return files


def inspect_uncommitted_workspace(
    repo_path: Optional[str | Path] = None,
    *,
    worktree_path: Optional[str | Path] = None,
    branch_name: Optional[str] = None,
    expected_project_id: Optional[str] = None,
    timeout: float = DEFAULT_PER_REPO_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    """Read-only inspection of uncommitted files in worktree_path (or repo_path on branch_name).

    Runs ``git status --porcelain=v1 -uall`` with ``GIT_OPTIONAL_LOCKS=0`` so
    neither ``.git/index`` nor any working tree file is touched.
    """
    clean_branch = (branch_name or "").strip() or None
    if clean_branch is not None and clean_branch.startswith("-"):
        return _empty_uncommitted()

    workspace = _resolve_isolated_workspace(
        repo_path=repo_path,
        worktree_path=worktree_path,
        expected_project_id=expected_project_id,
        timeout=timeout,
    )
    if workspace is None:
        return _empty_uncommitted()

    canonical_resolved = Path(workspace.canonical_repo_path)
    if workspace.worktree_requested:
        if workspace.worktree_missing or workspace.worktree_dir is None:
            return _empty_uncommitted()
        target_dir = workspace.worktree_dir
    else:
        target_dir = workspace.git_dir

    if clean_branch is not None:
        current_branch = _current_checked_out_branch(target_dir, timeout=timeout)
        is_linked_worktree = target_dir != canonical_resolved
        if is_linked_worktree:
            if current_branch is not None and current_branch != clean_branch:
                return _empty_uncommitted()
        else:
            if current_branch != clean_branch:
                return _empty_uncommitted()

    proc = _run_git_readonly(
        target_dir,
        ["status", "--porcelain=v1", "-uall"],
        timeout=timeout,
    )
    if proc.returncode != 0:
        return _empty_uncommitted()

    files = _parse_porcelain_v1_status(proc.stdout)
    return {
        "has_uncommitted": bool(files),
        "count": len(files),
        "files": files,
    }


async def inspect_uncommitted_workspace_async(
    repo_path: Optional[str | Path] = None,
    *,
    worktree_path: Optional[str | Path] = None,
    branch_name: Optional[str] = None,
    expected_project_id: Optional[str] = None,
    timeout: float = DEFAULT_PER_REPO_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    """Async thread-offloaded wrapper around inspect_uncommitted_workspace."""
    return await asyncio.to_thread(
        inspect_uncommitted_workspace,
        repo_path,
        worktree_path=worktree_path,
        branch_name=branch_name,
        expected_project_id=expected_project_id,
        timeout=timeout,
    )


def find_unlinked_branch_commits(
    repo_path: Optional[str | Path] = None,
    *,
    spec_id: Optional[str] = None,
    worktree_path: Optional[str | Path] = None,
    branch_name: Optional[str] = None,
    since_iso: Optional[str] = None,
    base_sha: Optional[str] = None,
    expected_project_id: Optional[str] = None,
    linked_commit_shas: Optional[Iterable[str]] = None,
    receipts_dir: Optional[Path] = None,
    max_commits: int = DEFAULT_MAX_COMMITS_PER_REF,
    timeout: float = DEFAULT_PER_REPO_TIMEOUT_SECONDS,
) -> list[dict[str, Any]]:
    """Find commits on a plan's branch/worktree after plan start that lack spec_id and are unlinked.

    Purely read-only: never mutates spec files, checkpoints, receipts, or git state,
    and never marks any discovered commit as verified.
    """
    clean_branch = (branch_name or "").strip() or None
    if clean_branch is not None and clean_branch.startswith("-"):
        return []

    clean_base = (base_sha or "").strip() or None
    if clean_base is not None and clean_base.startswith("-"):
        return []

    clean_since = (since_iso or "").strip() or None
    since_dt: Optional[datetime] = None
    if clean_since is not None:
        parsed_since = _parse_iso_datetime(clean_since)
        if parsed_since is None:
            return []
        since_dt = parsed_since.replace(microsecond=0)

    if clean_base is None and since_dt is None:
        return []

    if max_commits <= 0:
        return []

    workspace = _resolve_isolated_workspace(
        repo_path=repo_path,
        worktree_path=worktree_path,
        expected_project_id=expected_project_id,
        timeout=timeout,
    )
    if workspace is None:
        return []

    if clean_branch is not None:
        full_ref = f"refs/heads/{clean_branch}"
        verify_proc = _run_git_readonly(
            workspace.git_dir,
            ["rev-parse", "--verify", full_ref],
            timeout=timeout,
        )
        if verify_proc.returncode != 0:
            return []
        resolved_head = (verify_proc.stdout or "").strip()
        target_ref = full_ref
        effective_branch: Optional[str] = clean_branch
    else:
        if workspace.worktree_requested and workspace.worktree_missing:
            return []
        checkout_dir = workspace.worktree_dir or workspace.git_dir
        detected_branch = _current_checked_out_branch(checkout_dir, timeout=timeout)
        if detected_branch is not None:
            full_ref = f"refs/heads/{detected_branch}"
            verify_proc = _run_git_readonly(
                checkout_dir,
                ["rev-parse", "--verify", full_ref],
                timeout=timeout,
            )
            if verify_proc.returncode != 0:
                return []
            resolved_head = (verify_proc.stdout or "").strip()
            target_ref = full_ref
            effective_branch = detected_branch
        else:
            verify_proc = _run_git_readonly(
                checkout_dir,
                ["rev-parse", "--verify", "HEAD"],
                timeout=timeout,
            )
            if verify_proc.returncode != 0:
                return []
            resolved_head = (verify_proc.stdout or "").strip()
            target_ref = "HEAD"
            effective_branch = None

    if not resolved_head:
        return []

    raw_commits: list[dict] = []
    used_base_range = False
    if clean_base is not None:
        base_proc = _run_git_readonly(
            workspace.git_dir,
            ["rev-parse", "--verify", f"{clean_base}^{{commit}}"],
            timeout=timeout,
        )
        if base_proc.returncode == 0:
            resolved_base = (base_proc.stdout or "").strip()
            if resolved_base == resolved_head:
                return []
            anc_proc = _run_git_readonly(
                workspace.git_dir,
                ["merge-base", "--is-ancestor", resolved_base, target_ref],
                timeout=timeout,
            )
            if anc_proc.returncode == 0:
                used_base_range = True
                rev_proc = _run_git_readonly(
                    workspace.git_dir,
                    ["rev-list", "--reverse", f"{resolved_base}..{target_ref}"],
                    timeout=timeout,
                )
                if rev_proc.returncode != 0:
                    return []
                shas = [line.strip() for line in rev_proc.stdout.splitlines() if line.strip()]
                if shas:
                    batch = shas[-max_commits:]
                    show_proc = _run_git_readonly(
                        workspace.git_dir,
                        ["show", "--no-patch", _GIT_LOG_PRETTY, *batch],
                        timeout=timeout,
                    )
                    if show_proc.returncode == 0:
                        raw_commits = _parse_git_log_output(show_proc.stdout)

    if not used_base_range:
        if since_dt is None:
            return []
        log_proc = _run_git_readonly(
            workspace.git_dir,
            [
                "log",
                f"--since={since_dt.isoformat()}",
                f"-n{max_commits}",
                _GIT_LOG_PRETTY,
                target_ref,
            ],
            timeout=timeout,
        )
        if log_proc.returncode != 0:
            return []
        raw_commits = list(reversed(_parse_git_log_output(log_proc.stdout)))

    raw_spec_clean = (spec_id or "").strip().upper()
    spec_id_key = _normalize_spec_id_key(raw_spec_clean) if raw_spec_clean else None
    exact_spec_re = (
        re.compile(rf"\b{re.escape(raw_spec_clean)}\b", re.IGNORECASE)
        if re.fullmatch(r"S\d{1,5}", raw_spec_clean)
        else None
    )

    already_linked: set[str] = set()
    if linked_commit_shas is not None:
        for item in linked_commit_shas:
            if item is not None:
                cleaned_sha = str(item).strip().lower()
                if cleaned_sha:
                    already_linked.add(cleaned_sha)
    elif receipts_dir is not None and raw_spec_clean:
        try:
            existing_receipts = list_receipts(raw_spec_clean, receipts_dir=receipts_dir)
        except Exception:
            existing_receipts = []
        for rcpt in existing_receipts:
            if not isinstance(rcpt, dict):
                continue
            if rcpt.get("delivery_event") == "unlinked" or rcpt.get("unlinked") is True:
                rcpt_sha = str(rcpt.get("commit_sha") or "").strip().lower()
                if rcpt_sha:
                    already_linked.discard(rcpt_sha)
                continue
            rcpt_sha = str(rcpt.get("commit_sha") or "").strip().lower()
            if rcpt_sha:
                already_linked.add(rcpt_sha)

    found_not_linked: list[dict[str, Any]] = []
    for commit in raw_commits:
        commit_sha = str(commit.get("hash") or "").strip().lower()
        if not commit_sha:
            continue
        if since_dt is not None:
            commit_dt = _parse_iso_datetime(commit.get("committed_at"))
            if commit_dt is None or commit_dt < since_dt:
                continue
        if commit_sha in already_linked:
            continue
        msg = commit.get("message") or ""
        if spec_id_key is not None and spec_id_key in _spec_ids_in_message(msg):
            continue
        if exact_spec_re is not None and exact_spec_re.search(msg):
            continue
        found_not_linked.append(
            {
                "commit_sha": commit_sha,
                "hash": commit_sha,
                "summary": _commit_summary_line(msg),
                "message": msg,
                "author": commit.get("author") or "unknown",
                "committed_at": commit.get("committed_at") or "",
                "branch": effective_branch,
                "project_id": workspace.project_id,
                "repo_path": workspace.canonical_repo_path,
                "status": "found_not_linked",
                "verified": False,
            }
        )

    return found_not_linked


async def find_unlinked_branch_commits_async(
    repo_path: Optional[str | Path] = None,
    *,
    spec_id: Optional[str] = None,
    worktree_path: Optional[str | Path] = None,
    branch_name: Optional[str] = None,
    since_iso: Optional[str] = None,
    base_sha: Optional[str] = None,
    expected_project_id: Optional[str] = None,
    linked_commit_shas: Optional[Iterable[str]] = None,
    receipts_dir: Optional[Path] = None,
    max_commits: int = DEFAULT_MAX_COMMITS_PER_REF,
    timeout: float = DEFAULT_PER_REPO_TIMEOUT_SECONDS,
) -> list[dict[str, Any]]:
    """Async thread-offloaded wrapper around find_unlinked_branch_commits."""
    return await asyncio.to_thread(
        find_unlinked_branch_commits,
        repo_path,
        spec_id=spec_id,
        worktree_path=worktree_path,
        branch_name=branch_name,
        since_iso=since_iso,
        base_sha=base_sha,
        expected_project_id=expected_project_id,
        linked_commit_shas=linked_commit_shas,
        receipts_dir=receipts_dir,
        max_commits=max_commits,
        timeout=timeout,
    )


def discover_outside_work(
    repo_path: Optional[str | Path] = None,
    *,
    spec_id: Optional[str] = None,
    worktree_path: Optional[str | Path] = None,
    branch_name: Optional[str] = None,
    since_iso: Optional[str] = None,
    base_sha: Optional[str] = None,
    expected_project_id: Optional[str] = None,
    linked_commit_shas: Optional[Iterable[str]] = None,
    receipts_dir: Optional[Path] = None,
    max_commits: int = DEFAULT_MAX_COMMITS_PER_REF,
    timeout: float = DEFAULT_PER_REPO_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    """Discover both unlinked branch commits and uncommitted workspace files for one plan."""
    workspace = _resolve_isolated_workspace(
        repo_path=repo_path,
        worktree_path=worktree_path,
        expected_project_id=expected_project_id,
        timeout=timeout,
    )
    clean_branch = (branch_name or "").strip() or None
    if workspace is None or (clean_branch is not None and clean_branch.startswith("-")):
        return {
            "project_id": None,
            "repo_path": None,
            "worktree_path": None,
            "branch": None,
            "found_not_linked": [],
            "uncommitted": _empty_uncommitted(),
        }

    resolved_branch = clean_branch
    if resolved_branch is None and not (workspace.worktree_requested and workspace.worktree_missing):
        checkout_dir = workspace.worktree_dir or workspace.git_dir
        resolved_branch = _current_checked_out_branch(checkout_dir, timeout=timeout)

    found_not_linked = find_unlinked_branch_commits(
        repo_path=repo_path,
        spec_id=spec_id,
        worktree_path=worktree_path,
        branch_name=clean_branch,
        since_iso=since_iso,
        base_sha=base_sha,
        expected_project_id=expected_project_id,
        linked_commit_shas=linked_commit_shas,
        receipts_dir=receipts_dir,
        max_commits=max_commits,
        timeout=timeout,
    )
    uncommitted = inspect_uncommitted_workspace(
        repo_path=repo_path,
        worktree_path=worktree_path,
        branch_name=clean_branch,
        expected_project_id=expected_project_id,
        timeout=timeout,
    )
    return {
        "project_id": workspace.project_id,
        "repo_path": workspace.canonical_repo_path,
        "worktree_path": str(workspace.worktree_dir) if workspace.worktree_dir is not None else None,
        "branch": resolved_branch,
        "found_not_linked": found_not_linked,
        "uncommitted": uncommitted,
    }


async def discover_outside_work_async(
    repo_path: Optional[str | Path] = None,
    *,
    spec_id: Optional[str] = None,
    worktree_path: Optional[str | Path] = None,
    branch_name: Optional[str] = None,
    since_iso: Optional[str] = None,
    base_sha: Optional[str] = None,
    expected_project_id: Optional[str] = None,
    linked_commit_shas: Optional[Iterable[str]] = None,
    receipts_dir: Optional[Path] = None,
    max_commits: int = DEFAULT_MAX_COMMITS_PER_REF,
    timeout: float = DEFAULT_PER_REPO_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    """Async thread-offloaded wrapper around discover_outside_work."""
    return await asyncio.to_thread(
        discover_outside_work,
        repo_path,
        spec_id=spec_id,
        worktree_path=worktree_path,
        branch_name=branch_name,
        since_iso=since_iso,
        base_sha=base_sha,
        expected_project_id=expected_project_id,
        linked_commit_shas=linked_commit_shas,
        receipts_dir=receipts_dir,
        max_commits=max_commits,
        timeout=timeout,
    )
