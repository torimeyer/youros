"""Canonical Project Decisions store (newest-wins across Claude, Codex, and Gemini).

Stores append-only JSONL records per project (in ``<repo>/.ostk/decisions.jsonl``
when ``.ostk/`` exists, or ``~/.youros/decisions/<repo_slug>/decisions.jsonl``
otherwise), merges legacy ``~/.youros/memory/decisions.jsonl`` entries, filters
internal automation entries, resolves newest-wins active / superseded / retired
views with visibility inheritance, and maintains an always-fresh ``DECISIONS.md``
mirror for external CLI tools.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import subprocess
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Optional

from services.atomic_io import atomic_write_text, exclusive_file_lock
from services.youros_paths import youros_home

logger = logging.getLogger(__name__)

INTERNAL_KEY_PREFIXES: tuple[str, ...] = (
    "pattern:",
    "skip-hook",
    "drop-stash",
    "retire-branch",
)
VALID_VISIBILITIES: frozenset[str] = frozenset({"private", "shared"})
DUAL_WRITE_DEDUP_WINDOW_SECONDS: float = 5.0

CLI_LINK_PROVIDERS: tuple[dict[str, str], ...] = (
    {"id": "claude", "label": "Claude Code", "filename": "CLAUDE.md"},
    {"id": "codex", "label": "Codex", "filename": "AGENTS.md"},
    {"id": "gemini", "label": "Gemini CLI", "filename": "GEMINI.md"},
)
ALLOWED_CLI_LINK_TARGETS: frozenset[str] = frozenset(p["filename"] for p in CLI_LINK_PROVIDERS)
MANAGED_BLOCK_START = "<!-- BEGIN yourOS managed instructions -->"
MANAGED_BLOCK_END = "<!-- END yourOS managed instructions -->"
_MANAGED_BLOCK_RE = re.compile(
    re.escape(MANAGED_BLOCK_START) + r".*?" + re.escape(MANAGED_BLOCK_END),
    re.DOTALL,
)
_DECISIONS_MENTION_RE = re.compile(
    r"DECISIONS\.md|ostk\s+search\s+--scope\s+decisions",
    re.IGNORECASE,
)


class DecisionConflictError(RuntimeError):
    """Raised when an optimistic concurrency check fails on a decision topic."""


def _snapshot_entry(entry: Optional[dict[str, Any]]) -> Optional[dict[str, Any]]:
    if not entry:
        return None
    snap: dict[str, Any] = {
        "id": entry.get("id", ""),
        "key": entry.get("key", ""),
        "value": entry.get("value", ""),
        "reason": entry.get("reason", ""),
        "pinned": bool(entry.get("pinned", False)),
        "status": entry.get("status", "active"),
    }
    if entry.get("visibility") in VALID_VISIBILITIES:
        snap["visibility"] = entry["visibility"]
    return snap


def resolve_repo_root(repo_root: Optional[Path | str] = None) -> Path:
    """Resolve the canonical project root directory.

    Uses the explicit *repo_root* when provided; otherwise queries
    ``services.ostk.get_effective_root()`` and falls back to ``ostk.cwd``.
    """
    if repo_root is not None:
        return Path(os.path.abspath(os.path.expanduser(str(repo_root)))).resolve()
    try:
        from services import ostk as ostk_mod

        root = ostk_mod.get_effective_root()
        if root is not None:
            return Path(root).expanduser().resolve()
    except Exception:
        pass
    try:
        from services.ostk import ostk as ostk_client

        if getattr(ostk_client, "cwd", None):
            return Path(ostk_client.cwd).expanduser().resolve()
    except Exception:
        pass
    return Path.cwd().resolve()


def repo_slug(repo_root: Path | str) -> str:
    """Return a deterministic collision-free slug ``<name>-<sha256[:8]>``."""
    resolved = Path(os.path.abspath(os.path.expanduser(str(repo_root)))).resolve()
    digest = hashlib.sha256(str(resolved).encode("utf-8")).hexdigest()[:8]
    name = resolved.name or "root"
    return f"{name}-{digest}"


def ostk_decisions_path(repo_root: Path) -> Path:
    return repo_root.resolve() / ".ostk" / "decisions.jsonl"


def fallback_decisions_path(repo_root: Path) -> Path:
    return youros_home() / "decisions" / repo_slug(repo_root) / "decisions.jsonl"


def legacy_project_fallback_decisions_path(repo_root: Path) -> Path:
    """Read-only backward compatibility path for pre-isolation fallback files."""
    return youros_home() / "projects" / repo_slug(repo_root) / "decisions.jsonl"


def legacy_memory_decisions_path() -> Path:
    return youros_home() / "memory" / "decisions.jsonl"


def _is_git_repo(repo_root: Path) -> bool:
    resolved = repo_root.resolve()
    return any((parent / ".git").exists() for parent in (resolved, *resolved.parents))


def primary_decisions_path(repo_root: Path) -> Path:
    """Return the active write target for *repo_root*.

    If ``<repo>/.ostk/`` exists inside a git repository (including nested
    subdirectories) where ``.ostk/decisions.jsonl`` is NOT gitignored, store
    new decisions in the external project directory so private decisions and
    local paths never become untracked files eligible for accidental git
    commits. Existing entries in ``.ostk/decisions.jsonl`` are still read via
    dual-read resolution.
    """
    resolved = repo_root.resolve()
    if (resolved / ".ostk").is_dir():
        if _is_git_repo(resolved) and not _is_path_gitignored(resolved, ".ostk/decisions.jsonl"):
            return fallback_decisions_path(resolved)
        return ostk_decisions_path(resolved)
    return fallback_decisions_path(resolved)


_GITIGNORE_CACHE: dict[tuple[str, str, tuple[tuple[str, float], ...], bool], bool] = {}


def _gitignore_fingerprint(resolved: Path) -> tuple[tuple[str, float], ...]:
    """Return mtimes of all relevant gitignore files from *resolved* up to the git root."""
    watched: list[tuple[str, float]] = []
    for parent in (resolved, *resolved.parents):
        gi = parent / ".gitignore"
        try:
            if gi.is_file():
                watched.append((str(gi), gi.stat().st_mtime))
        except OSError:
            pass
        git_marker = parent / ".git"
        if git_marker.exists():
            exclude = git_marker / "info" / "exclude"
            try:
                if exclude.is_file():
                    watched.append((str(exclude), exclude.stat().st_mtime))
            except OSError:
                pass
            break
    return tuple(watched)


def _is_path_gitignored(repo_root: Path, rel_path: str) -> bool:
    """Return True only when ``<repo>/.ostk/`` exists and *rel_path* is ignored by git.

    Memoized by ``(resolved_repo, rel_path, gitignore fingerprint, .ostk exists)``
    covering nested parent ``.gitignore`` files and ``.git/info/exclude`` so
    prompt builds do not spawn a ``git`` subprocess on every turn while still
    invalidating immediately if any ignore rule changes.
    """
    resolved = repo_root.resolve()
    ostk_exists = (resolved / ".ostk").is_dir()
    if not ostk_exists:
        return False
    cache_key = (str(resolved), rel_path, _gitignore_fingerprint(resolved), ostk_exists)
    cached = _GITIGNORE_CACHE.get(cache_key)
    if cached is not None:
        return cached
    try:
        proc = subprocess.run(
            ["git", "check-ignore", "-q", rel_path],
            cwd=str(resolved),
            capture_output=True,
            text=True,
            timeout=2.0,
            check=False,
        )
        result = proc.returncode == 0
    except Exception:
        result = False
    if len(_GITIGNORE_CACHE) > 256:
        _GITIGNORE_CACHE.clear()
    _GITIGNORE_CACHE[cache_key] = result
    return result


def _is_ostk_gitignored(repo_root: Path) -> bool:
    """Return True only when ``<repo>/.ostk/`` exists and both the ledger and
    markdown mirror paths are ignored by git."""
    return (
        _is_path_gitignored(repo_root, ".ostk/decisions.jsonl")
        and _is_path_gitignored(repo_root, ".ostk/DECISIONS.md")
    )


def get_mirror_path(repo_root: Optional[Path | str] = None) -> Path:
    """Return the markdown mirror path for *repo_root*.

    Uses ``<repo>/.ostk/DECISIONS.md`` ONLY when ``.ostk/`` exists and is
    gitignored; otherwise uses ``~/.youros/decisions/<repo_slug>/DECISIONS.md``.
    """
    resolved = resolve_repo_root(repo_root)
    if _is_ostk_gitignored(resolved):
        return resolved / ".ostk" / "DECISIONS.md"
    return youros_home() / "decisions" / repo_slug(resolved) / "DECISIONS.md"


def get_mirror_display_info(repo_root: Optional[Path | str] = None) -> dict[str, Any]:
    """Return portable display path metadata for the mirror without leaking home paths."""
    resolved = resolve_repo_root(repo_root)
    mirror_path = get_mirror_path(resolved)
    try:
        rel = mirror_path.resolve().relative_to(resolved.resolve())
        return {
            "mirror_path": str(mirror_path),
            "display_mirror_path": rel.as_posix(),
            "is_portable": True,
            "portability_warning": None,
        }
    except ValueError:
        return {
            "mirror_path": str(mirror_path),
            "display_mirror_path": f"~/.youros/decisions/{repo_slug(resolved)}/DECISIONS.md",
            "is_portable": False,
            "portability_warning": (
                "Decisions are stored locally under ~/.youros/decisions/ because this project "
                "does not have a gitignored .ostk/ folder yet. Linked instruction files stay "
                "portable and read .ostk/DECISIONS.md when present."
            ),
        }


def clean_key(key: str) -> str:
    """Collapse internal newlines/tabs into single spaces and trim."""
    return re.sub(r"\s+", " ", str(key or "")).strip()


def normalize_key(key: str) -> str:
    """Normalize a topic key to a lowercase ASCII slug."""
    return re.sub(r"[^a-z0-9]+", "-", clean_key(key).lower()).strip("-")


def normalize_visibility(visibility: Optional[str]) -> Optional[str]:
    """Validate and normalize visibility to ``'private'``, ``'shared'``, or ``None``.

    Raises ``ValueError`` for any non-empty value outside ``{'private', 'shared'}``.
    """
    if visibility is None:
        return None
    if not isinstance(visibility, str):
        raise ValueError("Visibility must be 'private' or 'shared'")
    cleaned = visibility.strip().lower()
    if not cleaned:
        return None
    if cleaned not in VALID_VISIBILITIES:
        raise ValueError("Visibility must be 'private' or 'shared'")
    return cleaned


def is_project_decision(entry: Any) -> bool:
    """Return True if *entry* is a user/project decision rather than an internal record."""
    if not isinstance(entry, dict):
        return False
    if str(entry.get("kind") or "").strip().lower() == "internal":
        return False
    raw_key = clean_key(str(entry.get("key") or ""))
    if not raw_key:
        return False
    lowered = raw_key.lower()
    if any(lowered.startswith(prefix) for prefix in INTERNAL_KEY_PREFIXES):
        return False
    return bool(normalize_key(raw_key))


def _parse_timestamp(raw: Any) -> float:
    text = str(raw or "").strip()
    if not text:
        return 0.0
    try:
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        dt = datetime.fromisoformat(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except Exception:
        return 0.0


def _synthesize_id(
    source: str,
    line_index: int,
    normalized_key: str,
    value: str,
    timestamp: str,
) -> str:
    payload = f"{source}:{line_index}:{normalized_key}:{value}:{timestamp}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def _normalize_entry(
    raw: dict[str, Any],
    *,
    source: str,
    source_order: int,
    line_index: int,
    repo_root_str: str,
) -> Optional[dict[str, Any]]:
    if not is_project_decision(raw):
        return None

    key = clean_key(str(raw.get("key") or ""))
    norm_key = str(raw.get("normalized_key") or "").strip() or normalize_key(key)
    if not norm_key:
        return None

    value = str(raw.get("value") or "").strip()
    reason = str(raw.get("reason") or "").strip()
    status_raw = str(raw.get("status") or "").strip().lower()
    status = "retired" if status_raw == "retired" else "active"

    timestamp = str(raw.get("timestamp") or raw.get("ts") or "").strip()
    ts_num = _parse_timestamp(timestamp)

    raw_id = str(raw.get("id") or "").strip()
    entry_id = raw_id or _synthesize_id(source, line_index, norm_key, value, timestamp)

    if "pinned" in raw and raw["pinned"] is not None:
        pinned = bool(raw["pinned"])
        pinned_explicit = True
    else:
        pinned = source == "legacy_memory"
        pinned_explicit = source == "legacy_memory"

    vis_raw = raw.get("visibility")
    if vis_raw is None:
        visibility: Optional[str] = None
    else:
        vis_cleaned = str(vis_raw).strip().lower()
        if not vis_cleaned:
            visibility = None
        elif vis_cleaned in VALID_VISIBILITIES:
            visibility = vis_cleaned
        else:
            # Fail closed on unrecognized non-empty visibility values so legacy
            # typos or non-standard labels can never default to "shared".
            visibility = "private"

    rev_raw = raw.get("revision")
    revision: Optional[int] = None
    if isinstance(rev_raw, int) and rev_raw >= 1:
        revision = rev_raw

    record: dict[str, Any] = {
        "id": entry_id,
        "key": key,
        "normalized_key": norm_key,
        "value": value,
        "reason": reason,
        "status": status,
        "pinned": pinned,
        "revision": revision,
        "timestamp": timestamp,
        "repo_root": str(raw.get("repo_root") or repo_root_str),
        "_source": source,
        "_source_order": source_order,
        "_line_index": line_index,
        "_ts_num": ts_num,
        "_pinned_explicit": pinned_explicit,
    }
    if visibility is not None:
        record["visibility"] = visibility
    source_provider = raw.get("source_provider")
    if isinstance(source_provider, str) and source_provider.strip():
        record["source_provider"] = source_provider.strip()
    session_id = raw.get("session_id")
    if isinstance(session_id, str) and session_id.strip():
        record["session_id"] = session_id.strip()
    slug_val = raw.get("repo_slug")
    if isinstance(slug_val, str) and slug_val.strip():
        record["repo_slug"] = slug_val.strip()
    return record


def _read_jsonl_source(
    path: Path,
    *,
    source: str,
    source_order: int,
    repo_root_str: str,
    filter_repo_root: Optional[str] = None,
) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    entries: list[dict[str, Any]] = []
    try:
        # Use split("\n") instead of splitlines() so Unicode line separators
        # (\u2028 / \u2029) inside JSON string values never break a record.
        raw_lines = path.read_text(encoding="utf-8", errors="replace").split("\n")
    except OSError:
        return []
    for idx, line in enumerate(raw_lines):
        stripped = line.strip()
        if not stripped:
            continue
        try:
            parsed = json.loads(stripped)
        except json.JSONDecodeError:
            continue
        if not isinstance(parsed, dict):
            continue
        if filter_repo_root is not None:
            entry_repo = str(parsed.get("repo_root") or "").strip()
            if not entry_repo:
                continue
            try:
                if str(Path(entry_repo).expanduser().resolve()) != filter_repo_root:
                    continue
            except Exception:
                continue
        norm = _normalize_entry(
            parsed,
            source=source,
            source_order=source_order,
            line_index=idx,
            repo_root_str=repo_root_str,
        )
        if norm is not None:
            entries.append(norm)
    return entries


def _deduplicate_legacy_dual_writes(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Collapse legacy dual-writes where ``ostk`` and ``legacy_memory`` match within 5s."""
    ostk_entries = [e for e in entries if e["_source"] == "ostk"]
    legacy_entries = [e for e in entries if e["_source"] == "legacy_memory"]
    if not ostk_entries or not legacy_entries:
        return entries

    matched_legacy_ids: set[int] = set()
    for oe in ostk_entries:
        for le in legacy_entries:
            if id(le) in matched_legacy_ids:
                continue
            if (
                oe["normalized_key"] == le["normalized_key"]
                and oe["value"] == le["value"]
                and abs(oe["_ts_num"] - le["_ts_num"]) <= DUAL_WRITE_DEDUP_WINDOW_SECONDS
            ):
                matched_legacy_ids.add(id(le))
                if le.get("pinned"):
                    oe["pinned"] = True
                    oe["_pinned_explicit"] = True
                if not oe.get("reason") and le.get("reason"):
                    oe["reason"] = le["reason"]
                if "visibility" not in oe and "visibility" in le:
                    oe["visibility"] = le["visibility"]
                break

    if not matched_legacy_ids:
        return entries
    return [e for e in entries if id(e) not in matched_legacy_ids]


def _strip_internal_fields(entry: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in entry.items() if not k.startswith("_")}


def resolve_entries(entries: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """Resolve normalized entries into newest-wins active / superseded / retired lists."""
    ordered = sorted(
        entries,
        key=lambda e: (e["_ts_num"], e["_source_order"], e["_line_index"]),
    )

    by_key: dict[str, list[dict[str, Any]]] = {}
    for seq, entry in enumerate(ordered):
        entry["_sort_seq"] = seq
        by_key.setdefault(entry["normalized_key"], []).append(entry)

    active: list[dict[str, Any]] = []
    superseded: list[dict[str, Any]] = []
    retired: list[dict[str, Any]] = []

    for norm_key, group in by_key.items():
        last_visibility: Optional[str] = None
        last_active_pinned = False
        rev_counter = 0
        for item in group:
            rev_counter += 1
            vis = item.get("visibility")
            if isinstance(vis, str) and vis in VALID_VISIBILITIES:
                last_visibility = vis
            elif last_visibility is not None:
                item["visibility"] = last_visibility
            if item["status"] == "retired":
                last_active_pinned = False
            else:
                if item.get("_pinned_explicit"):
                    last_active_pinned = bool(item.get("pinned"))
                else:
                    item["pinned"] = last_active_pinned
            if item.get("revision") is None:
                item["revision"] = rev_counter

        newest = group[-1]
        earlier = group[:-1]

        for old in earlier:
            old_copy = _strip_internal_fields(old)
            old_copy["superseded_by"] = newest["id"]
            old_copy["superseded_at"] = newest["timestamp"]
            old_copy["_ts_num"] = old["_ts_num"]
            old_copy["_sort_seq"] = old["_sort_seq"]
            superseded.append(old_copy)

        newest_copy = _strip_internal_fields(newest)
        newest_copy["_ts_num"] = newest["_ts_num"]
        newest_copy["_sort_seq"] = newest["_sort_seq"]
        if newest["status"] == "retired":
            retired.append(newest_copy)
        else:
            active.append(newest_copy)

    active.sort(
        key=lambda e: (1 if e.get("pinned") else 0, e.get("_ts_num", 0.0), e.get("_sort_seq", 0)),
        reverse=True,
    )
    superseded.sort(
        key=lambda e: (e.get("_ts_num", 0.0), e.get("_sort_seq", 0)),
        reverse=True,
    )
    retired.sort(
        key=lambda e: (e.get("_ts_num", 0.0), e.get("_sort_seq", 0)),
        reverse=True,
    )

    clean_active = [_strip_internal_fields(e) for e in active]
    clean_superseded = [_strip_internal_fields(e) for e in superseded]
    clean_retired = [_strip_internal_fields(e) for e in retired]

    fp_items = sorted(
        (e["normalized_key"], e["id"], e["status"], bool(e.get("pinned")))
        for e in (*clean_active, *clean_retired)
    )
    fingerprint = hashlib.sha256(
        json.dumps(fp_items, separators=(",", ":")).encode("utf-8")
    ).hexdigest()[:16]

    return {
        "active": clean_active,
        "superseded": clean_superseded,
        "retired": clean_retired,
        "active_count": len(clean_active),
        "superseded_count": len(clean_superseded),
        "retired_count": len(clean_retired),
        "history_count": len(clean_superseded) + len(clean_retired),
        "fingerprint": fingerprint,
    }


def resolve_raw_entries(
    raw_entries: Iterable[dict[str, Any]],
    *,
    source: str = "external",
    repo_root_str: str = "",
) -> dict[str, Any]:
    """Normalize and resolve an arbitrary list of raw decision dicts (used by team_sync)."""
    normalized: list[dict[str, Any]] = []
    for idx, raw in enumerate(raw_entries):
        if not isinstance(raw, dict):
            continue
        norm = _normalize_entry(
            raw,
            source=source,
            source_order=0,
            line_index=idx,
            repo_root_str=repo_root_str,
        )
        if norm is not None:
            normalized.append(norm)
    return resolve_entries(normalized)


def _is_temp_worktree(resolved_repo: Path) -> bool:
    """Return True for ephemeral agent/git worktrees where empty mirrors should not be auto-created."""
    parts = resolved_repo.parts
    for idx in range(len(parts) - 1):
        if parts[idx] == ".claude" and parts[idx + 1] == "worktrees":
            return True
    if (resolved_repo / ".git").is_file() and not (resolved_repo / ".ostk").is_dir():
        return True
    return False


def _read_all_sources_for_repo(resolved_repo: Path) -> tuple[list[dict[str, Any]], float]:
    repo_str = str(resolved_repo)
    ostk_path = ostk_decisions_path(resolved_repo)
    fallback_path = fallback_decisions_path(resolved_repo)
    legacy_project_fallback = legacy_project_fallback_decisions_path(resolved_repo)
    legacy_path = legacy_memory_decisions_path()

    entries: list[dict[str, Any]] = []
    entries.extend(_read_jsonl_source(ostk_path, source="ostk", source_order=0, repo_root_str=repo_str))
    entries.extend(
        _read_jsonl_source(fallback_path, source="project_fallback", source_order=1, repo_root_str=repo_str)
    )
    if legacy_project_fallback.is_file():
        entries.extend(
            _read_jsonl_source(
                legacy_project_fallback,
                source="legacy_project_fallback",
                source_order=2,
                repo_root_str=repo_str,
            )
        )
    entries.extend(
        _read_jsonl_source(
            legacy_path,
            source="legacy_memory",
            source_order=3,
            repo_root_str=repo_str,
            filter_repo_root=repo_str,
        )
    )
    entries = _deduplicate_legacy_dual_writes(entries)

    max_mtime = 0.0
    for src_path in (ostk_path, fallback_path, legacy_project_fallback, legacy_path):
        try:
            if src_path.is_file():
                mt = src_path.stat().st_mtime
                if mt > max_mtime:
                    max_mtime = mt
        except OSError:
            pass
    return entries, max_mtime


def _render_decisions_mirror_md(resolved_repo: Path, active: list[dict[str, Any]]) -> str:
    lines: list[str] = [
        f"# Project Decisions ({resolved_repo.name})",
        "",
        "Auto-generated summary of active project decisions (newest wins). Do not edit manually.",
        "",
    ]
    if not active:
        lines.append(
            "_No active project decisions yet. Decisions saved in yourOS or via `ostk decide` will appear here automatically._"
        )
        lines.append("")
        return "\n".join(lines)

    for entry in active:
        key = clean_key(entry.get("key", ""))
        val = re.sub(r"\s+", " ", str(entry.get("value") or "")).strip()
        reason = re.sub(r"\s+", " ", str(entry.get("reason") or "")).strip()
        pin_tag = " [pinned]" if entry.get("pinned") else ""
        date_str = str(entry.get("timestamp") or "")[:10]
        provider = str(entry.get("source_provider") or "").strip()
        meta_parts = [p for p in (date_str, provider) if p]
        meta = f" ({', '.join(meta_parts)})" if meta_parts else ""
        reason_part = f" Reason: {reason}" if reason else ""
        lines.append(f"- **{key}**{pin_tag}: {val}{meta}{reason_part}")
    lines.append("")
    return "\n".join(lines)


def _mirror_content_matches(mirror_path: Path, expected_content: str) -> bool:
    try:
        return mirror_path.is_file() and mirror_path.read_text(encoding="utf-8") == expected_content
    except OSError:
        return False


def sync_decisions_mirror(
    repo_root: Optional[Path | str] = None,
    *,
    resolved: Optional[dict[str, Any]] = None,
) -> Path:
    """Atomically write the ``DECISIONS.md`` mirror for *repo_root* when content changed."""
    resolved_repo = resolve_repo_root(repo_root)
    if resolved is None:
        entries, _ = _read_all_sources_for_repo(resolved_repo)
        resolved = resolve_entries(entries)
    mirror_path = get_mirror_path(resolved_repo)
    content = _render_decisions_mirror_md(resolved_repo, resolved["active"])
    if _mirror_content_matches(mirror_path, content):
        return mirror_path
    try:
        atomic_write_text(mirror_path, content)
    except OSError as exc:
        logger.warning("Failed to write DECISIONS.md mirror at %s: %s", mirror_path, exc)
    return mirror_path


def ensure_decisions_mirror(repo_root: Optional[Path | str] = None) -> Optional[Path]:
    """Ensure ``DECISIONS.md`` exists and is up to date for *repo_root* without raising on OS errors."""
    try:
        resolved_repo = resolve_repo_root(repo_root)
        if not resolved_repo.is_dir():
            return None
        resolve_decisions(resolved_repo, refresh_mirror=True)
        mirror_path = get_mirror_path(resolved_repo)
        return mirror_path if mirror_path.is_file() else None
    except OSError as exc:
        logger.warning("Failed to ensure DECISIONS.md mirror for %s: %s", repo_root, exc)
        return None


def resolve_decisions(
    repo_root: Optional[Path | str] = None,
    *,
    refresh_mirror: bool = True,
) -> dict[str, Any]:
    """Read all sources, resolve newest-wins decisions, and lazily refresh the mirror."""
    resolved_repo = resolve_repo_root(repo_root)
    entries, _ = _read_all_sources_for_repo(resolved_repo)
    result = resolve_entries(entries)
    display_info = get_mirror_display_info(resolved_repo)
    mirror_path = Path(display_info["mirror_path"])
    result["mirror_path"] = display_info["mirror_path"]
    result["display_mirror_path"] = display_info["display_mirror_path"]
    result["is_portable"] = display_info["is_portable"]

    if refresh_mirror and resolved_repo.is_dir():
        if not (_is_temp_worktree(resolved_repo) and not entries):
            expected_content = _render_decisions_mirror_md(resolved_repo, result["active"])
            if not _mirror_content_matches(mirror_path, expected_content):
                lock_path = primary_decisions_path(resolved_repo).with_suffix(".jsonl.lock")
                try:
                    with exclusive_file_lock(lock_path):
                        fresh_entries, _ = _read_all_sources_for_repo(resolved_repo)
                        if not (_is_temp_worktree(resolved_repo) and not fresh_entries):
                            fresh_resolved = resolve_entries(fresh_entries)
                            fresh_content = _render_decisions_mirror_md(
                                resolved_repo, fresh_resolved["active"]
                            )
                            if not _mirror_content_matches(mirror_path, fresh_content):
                                atomic_write_text(mirror_path, fresh_content)
                except OSError as exc:
                    logger.warning("Failed to refresh DECISIONS.md mirror at %s: %s", mirror_path, exc)

    return result


def list_project_decisions(repo_root: Optional[Path | str] = None) -> list[dict[str, Any]]:
    """Return active project decisions (pinned first, then newest first)."""
    return resolve_decisions(repo_root)["active"]


def _latest_entry_for_key(resolved: dict[str, Any], norm_key: str) -> tuple[Optional[dict[str, Any]], Optional[dict[str, Any]]]:
    """Return ``(prev_active, last_entry)`` for *norm_key*."""
    for entry in resolved["active"]:
        if entry["normalized_key"] == norm_key:
            return entry, entry
    for entry in resolved["retired"]:
        if entry["normalized_key"] == norm_key:
            return None, entry
    return None, None


def _append_jsonl_locked(target_path: Path, record: dict[str, Any]) -> None:
    target_path.parent.mkdir(parents=True, exist_ok=True)
    # ensure_ascii=True escapes \u2028/\u2029 so JSONL records are always single-line safe.
    line = json.dumps(record, ensure_ascii=True) + "\n"
    needs_leading_newline = False
    try:
        if target_path.is_file() and target_path.stat().st_size > 0:
            with open(target_path, "rb") as rf:
                rf.seek(-1, os.SEEK_END)
                needs_leading_newline = rf.read(1) != b"\n"
    except OSError:
        needs_leading_newline = False
    with open(target_path, "a", encoding="utf-8") as fh:
        if needs_leading_newline:
            fh.write("\n")
        fh.write(line)
        fh.flush()


def record_decision(
    key: str,
    value: str,
    reason: str = "",
    *,
    visibility: Optional[str] = None,
    pinned: Optional[bool] = None,
    source_provider: Optional[str] = None,
    session_id: Optional[str] = None,
    repo_root: Optional[Path | str] = None,
    expected_current_id: Optional[str] = None,
    expect_absent: bool = False,
    lock_timeout: Optional[float] = None,
) -> dict[str, Any]:
    """Record a new or updated project decision with cross-platform file locking."""
    cleaned_key = clean_key(key)
    norm_key = normalize_key(cleaned_key)
    if not norm_key:
        raise ValueError("Decision key must contain at least one letter or number")
    if not is_project_decision({"key": cleaned_key}):
        raise ValueError("Decision key uses a reserved internal prefix")

    cleaned_value = str(value or "").strip()
    if not cleaned_value:
        raise ValueError("Decision value is required")

    norm_visibility = normalize_visibility(visibility)
    cleaned_reason = str(reason or "").strip()
    resolved_repo = resolve_repo_root(repo_root)
    target_path = primary_decisions_path(resolved_repo)
    lock_path = target_path.with_suffix(".jsonl.lock")

    with exclusive_file_lock(lock_path, timeout_seconds=lock_timeout):
        current = resolve_decisions(resolved_repo, refresh_mirror=False)
        prev_active, last_entry = _latest_entry_for_key(current, norm_key)

        if expect_absent and prev_active is not None:
            raise DecisionConflictError("Decision already exists")

        if expected_current_id is not None:
            if last_entry is None or last_entry.get("id") != expected_current_id:
                raise DecisionConflictError("Decision was modified by another action")

        previous_entry = _snapshot_entry(prev_active)
        revision = int(last_entry.get("revision") or 0) + 1 if last_entry else 1
        effective_pinned = (
            bool(pinned)
            if pinned is not None
            else (bool(prev_active.get("pinned")) if prev_active else False)
        )
        effective_visibility: Optional[str]
        if norm_visibility is not None:
            effective_visibility = norm_visibility
        elif last_entry and isinstance(last_entry.get("visibility"), str) and last_entry["visibility"] in VALID_VISIBILITIES:
            effective_visibility = last_entry["visibility"]
        else:
            effective_visibility = None

        record: dict[str, Any] = {
            "id": str(uuid.uuid4()),
            "key": cleaned_key,
            "normalized_key": norm_key,
            "value": cleaned_value,
            "reason": cleaned_reason,
            "status": "active",
            "pinned": effective_pinned,
            "revision": revision,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "repo_root": str(resolved_repo),
        }
        if effective_visibility is not None:
            record["visibility"] = effective_visibility
        if isinstance(source_provider, str) and source_provider.strip():
            record["source_provider"] = source_provider.strip()
        if isinstance(session_id, str) and session_id.strip():
            record["session_id"] = session_id.strip()

        _append_jsonl_locked(target_path, record)
        updated = resolve_decisions(resolved_repo, refresh_mirror=False)
        sync_decisions_mirror(resolved_repo, resolved=updated)

    return {
        "decision": record,
        "superseded_previous": prev_active is not None,
        "previous_value": prev_active["value"] if prev_active else None,
        "previous_visibility": prev_active.get("visibility") if prev_active else None,
        "previous_entry": previous_entry,
        "decisions_path": str(target_path),
    }


def retire_decision(
    key: str,
    *,
    visibility: Optional[str] = None,
    source_provider: Optional[str] = None,
    session_id: Optional[str] = None,
    repo_root: Optional[Path | str] = None,
    expected_current_id: Optional[str] = None,
    if_missing_noop: bool = False,
    lock_timeout: Optional[float] = None,
) -> dict[str, Any]:
    """Append a retired tombstone for *key*, inheriting visibility from prior entries."""
    cleaned_key = clean_key(key)
    norm_key = normalize_key(cleaned_key)
    if not norm_key:
        raise ValueError("Decision key must contain at least one letter or number")
    if not is_project_decision({"key": cleaned_key}):
        raise ValueError("Decision key uses a reserved internal prefix")

    norm_visibility = normalize_visibility(visibility)
    resolved_repo = resolve_repo_root(repo_root)
    target_path = primary_decisions_path(resolved_repo)
    lock_path = target_path.with_suffix(".jsonl.lock")

    with exclusive_file_lock(lock_path, timeout_seconds=lock_timeout):
        current = resolve_decisions(resolved_repo, refresh_mirror=False)
        prev_active, last_entry = _latest_entry_for_key(current, norm_key)

        if if_missing_noop and prev_active is None:
            return {"ok": False, "noop": True, "retired_key": norm_key}

        if expected_current_id is not None:
            if last_entry is None or last_entry.get("id") != expected_current_id:
                raise DecisionConflictError("Decision was modified by another action")

        previous_entry = _snapshot_entry(prev_active)
        revision = int(last_entry.get("revision") or 0) + 1 if last_entry else 1
        display_key = last_entry["key"] if last_entry else cleaned_key
        effective_visibility: Optional[str]
        if norm_visibility is not None:
            effective_visibility = norm_visibility
        elif last_entry and isinstance(last_entry.get("visibility"), str) and last_entry["visibility"] in VALID_VISIBILITIES:
            effective_visibility = last_entry["visibility"]
        else:
            effective_visibility = None

        record: dict[str, Any] = {
            "id": str(uuid.uuid4()),
            "key": display_key,
            "normalized_key": norm_key,
            "value": "",
            "reason": "",
            "status": "retired",
            "pinned": False,
            "revision": revision,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "repo_root": str(resolved_repo),
        }
        if effective_visibility is not None:
            record["visibility"] = effective_visibility
        if isinstance(source_provider, str) and source_provider.strip():
            record["source_provider"] = source_provider.strip()
        if isinstance(session_id, str) and session_id.strip():
            record["session_id"] = session_id.strip()

        _append_jsonl_locked(target_path, record)
        updated = resolve_decisions(resolved_repo, refresh_mirror=False)
        sync_decisions_mirror(resolved_repo, resolved=updated)

    return {
        "ok": True,
        "key": display_key,
        "retired_key": norm_key,
        "retired_id": record["id"],
        "visibility": effective_visibility,
        "previous_visibility": prev_active.get("visibility") if prev_active else None,
        "had_previous_active": prev_active is not None,
        "previous_entry": previous_entry,
        "active_count": updated["active_count"],
        "history_count": updated["history_count"],
    }


def undo_decision(
    key: str,
    *,
    expected_current_id: str,
    previous_entry: Optional[dict[str, Any]] = None,
    repo_root: Optional[Path | str] = None,
    lock_timeout: Optional[float] = None,
) -> dict[str, Any]:
    """Undo the most recent action on *key* with optimistic concurrency protection."""
    cleaned_key = clean_key(key)
    norm_key = normalize_key(cleaned_key)
    if not norm_key:
        raise ValueError("Decision key must contain at least one letter or number")
    if not is_project_decision({"key": cleaned_key}):
        raise ValueError("Decision key uses a reserved internal prefix")
    if not expected_current_id or not isinstance(expected_current_id, str):
        raise ValueError("expected_current_id is required to undo a decision")

    resolved_repo = resolve_repo_root(repo_root)
    target_path = primary_decisions_path(resolved_repo)
    lock_path = target_path.with_suffix(".jsonl.lock")

    with exclusive_file_lock(lock_path, timeout_seconds=lock_timeout):
        current = resolve_decisions(resolved_repo, refresh_mirror=False)
        prev_active, last_entry = _latest_entry_for_key(current, norm_key)

        if last_entry is None or last_entry.get("id") != expected_current_id:
            raise DecisionConflictError("Decision was modified by another action")

        previous_visibility = last_entry.get("visibility")
        revision = int(last_entry.get("revision") or 0) + 1

        if previous_entry is not None and str(previous_entry.get("status") or "active").strip().lower() != "retired":
            restored_key = clean_key(str(previous_entry.get("key") or last_entry["key"]))
            restored_val = str(previous_entry.get("value") or "").strip()
            if not restored_val:
                raise ValueError("previous_entry value is required to restore a decision")
            restored_reason = str(previous_entry.get("reason") or "").strip()
            restored_pinned = bool(previous_entry.get("pinned", False))
            restored_vis = normalize_visibility(previous_entry.get("visibility"))
            record: dict[str, Any] = {
                "id": str(uuid.uuid4()),
                "key": restored_key,
                "normalized_key": norm_key,
                "value": restored_val,
                "reason": restored_reason,
                "status": "active",
                "pinned": restored_pinned,
                "revision": revision,
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "repo_root": str(resolved_repo),
            }
            if restored_vis is not None:
                record["visibility"] = restored_vis
            restored = True
        else:
            record = {
                "id": str(uuid.uuid4()),
                "key": last_entry["key"],
                "normalized_key": norm_key,
                "value": "",
                "reason": "",
                "status": "retired",
                "pinned": False,
                "revision": revision,
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "repo_root": str(resolved_repo),
            }
            if previous_visibility in VALID_VISIBILITIES:
                record["visibility"] = previous_visibility
            restored = False

        _append_jsonl_locked(target_path, record)
        updated = resolve_decisions(resolved_repo, refresh_mirror=False)
        sync_decisions_mirror(resolved_repo, resolved=updated)

    return {
        "ok": True,
        "undone_key": norm_key,
        "restored": restored,
        "visibility": record.get("visibility"),
        "previous_visibility": previous_visibility,
        "had_previous_active": prev_active is not None,
        "active_count": updated["active_count"],
        "history_count": updated["history_count"],
    }


def toggle_pin_decision(
    key: str,
    pinned: bool,
    *,
    repo_root: Optional[Path | str] = None,
) -> dict[str, Any]:
    """Toggle pinned status on an active decision while preserving its value and visibility."""
    cleaned_key = clean_key(key)
    norm_key = normalize_key(cleaned_key)
    if not norm_key:
        raise ValueError("Decision key must contain at least one letter or number")

    resolved_repo = resolve_repo_root(repo_root)
    target_path = primary_decisions_path(resolved_repo)
    lock_path = target_path.with_suffix(".jsonl.lock")

    with exclusive_file_lock(lock_path):
        current = resolve_decisions(resolved_repo, refresh_mirror=False)
        prev_active, _ = _latest_entry_for_key(current, norm_key)
        if prev_active is None:
            raise KeyError(f"Active decision not found for key: {cleaned_key}")

        revision = int(prev_active.get("revision") or 0) + 1
        record: dict[str, Any] = {
            "id": str(uuid.uuid4()),
            "key": prev_active["key"],
            "normalized_key": norm_key,
            "value": prev_active["value"],
            "reason": prev_active.get("reason", ""),
            "status": "active",
            "pinned": bool(pinned),
            "revision": revision,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "repo_root": str(resolved_repo),
        }
        if prev_active.get("visibility") in VALID_VISIBILITIES:
            record["visibility"] = prev_active["visibility"]
        if prev_active.get("source_provider"):
            record["source_provider"] = prev_active["source_provider"]
        if prev_active.get("session_id"):
            record["session_id"] = prev_active["session_id"]

        _append_jsonl_locked(target_path, record)
        updated = resolve_decisions(resolved_repo, refresh_mirror=False)
        sync_decisions_mirror(resolved_repo, resolved=updated)

    return updated


def _collapse_inline(text: Any) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()


def _format_single_entry(entry: dict[str, Any], max_entry_chars: int) -> str:
    key = _collapse_inline(entry.get("key"))
    val = _collapse_inline(entry.get("value"))
    reason = _collapse_inline(entry.get("reason"))
    pin_prefix = "[pinned] " if entry.get("pinned") else ""
    line = f"- {pin_prefix}{key}: {val}"
    if reason:
        line += f" (reason: {reason})"
    if len(line) > max_entry_chars:
        line = line[: max(0, max_entry_chars - 3)].rstrip() + "..."
    return line


def format_active_decisions_block(
    active: list[dict[str, Any]],
    *,
    max_items: int = 25,
    max_chars: int = 4000,
) -> str:
    """Format active decisions for system-prompt injection under pinned + char budgets."""
    if not active:
        return ""

    header = (
        "## Active Project Decisions\n"
        "Treat these current project decisions as the source of truth (newest wins over older notes)."
    )

    pinned_all = [e for e in active if e.get("pinned")]
    unpinned_all = [e for e in active if not e.get("pinned")]

    reserved_pinned = pinned_all[:15]
    remaining_candidates = pinned_all[15:] + unpinned_all

    # Reserve room for potential omitted footer
    footer_reserve = len(f"\n(+{len(active)} more active decisions in Project Decisions)")
    budget = max(len(header), max_chars - footer_reserve)

    lines: list[str] = [header]
    used_chars = len(header)
    included_count = 0

    def _try_add(entry: dict[str, Any], max_len: int) -> bool:
        nonlocal used_chars, included_count
        if included_count >= max_items:
            return False
        formatted = _format_single_entry(entry, max_len)
        addition = len(formatted) + 1  # newline
        if used_chars + addition > budget:
            return False
        lines.append(formatted)
        used_chars += addition
        included_count += 1
        return True

    # 1. Reserved pinned budget (up to 15 pinned entries, trimmed to 200 chars each
    # when needed so 15 pinned entries can never overflow the 4,000-char cap).
    pinned_at_280 = [_format_single_entry(e, 280) for e in reserved_pinned]
    pinned_total_280 = sum(len(s) + 1 for s in pinned_at_280)
    pinned_cap = 200 if (used_chars + pinned_total_280 > budget) else 280
    for entry in reserved_pinned:
        if not _try_add(entry, pinned_cap):
            break

    # 2. Fill remaining capacity with newest remaining decisions
    for entry in remaining_candidates:
        if included_count >= max_items:
            break
        if not _try_add(entry, 280):
            break

    omitted = len(active) - included_count
    if omitted > 0:
        footer = f"(+{omitted} more active decisions in Project Decisions)"
        if used_chars + len(footer) + 1 <= max_chars:
            lines.append(footer)

    return "\n".join(lines)


def build_decisions_delta_block(
    prev_active_keys: set[str],
    current_resolved: dict[str, Any],
) -> str:
    """Build a compact delta block when active decisions changed mid-session."""
    current_active = current_resolved.get("active") or []
    current_active_keys = {e["normalized_key"] for e in current_active}
    retired_keys = sorted(prev_active_keys - current_active_keys)

    parts: list[str] = ["[Project Decisions Updated]"]
    if retired_keys:
        parts.append(f"Retired since last turn: {', '.join(retired_keys)}")
    if current_active:
        parts.append(format_active_decisions_block(current_active))
    else:
        parts.append("All previous project decisions were retired.")
    return "\n".join(parts)


def _resolve_cli_link_target(resolved_repo: Path, target: str) -> Path:
    """Validate *target* against the strict allowlist and block symlink escapes outside *resolved_repo*."""
    if target not in ALLOWED_CLI_LINK_TARGETS:
        raise ValueError(f"Unsupported instruction file: {target}")
    repo_real = resolved_repo.resolve()
    candidate = repo_real / target
    real_target = candidate.resolve()
    if not real_target.is_relative_to(repo_real):
        raise ValueError(f"Refusing to access symlink outside project root: {target}")
    if real_target.is_dir():
        raise ValueError(f"Target path is a directory: {target}")
    return real_target


def _build_managed_instruction_block(is_portable: bool) -> str:
    if is_portable:
        line = (
            "Read .ostk/DECISIONS.md (or run `ostk search --scope decisions`) "
            "for active project decisions before planning or implementing changes."
        )
    else:
        line = (
            "Read .ostk/DECISIONS.md when present (or run `ostk search --scope decisions`) "
            "for active project decisions before planning or implementing changes."
        )
    return f"{MANAGED_BLOCK_START}\n{line}\n{MANAGED_BLOCK_END}\n"


def get_cli_links_status(repo_root: Optional[Path | str] = None) -> dict[str, Any]:
    """Inspect CLAUDE.md, AGENTS.md, and GEMINI.md link status for *repo_root*."""
    resolved_repo = resolve_repo_root(repo_root)
    display_info = get_mirror_display_info(resolved_repo)
    providers: list[dict[str, Any]] = []
    for spec in CLI_LINK_PROVIDERS:
        filename = spec["filename"]
        exists = False
        linked = False
        managed_linked = False
        try:
            real_target = _resolve_cli_link_target(resolved_repo, filename)
            if real_target.is_file():
                exists = True
                text = real_target.read_text(encoding="utf-8", errors="replace")
                managed_linked = bool(_MANAGED_BLOCK_RE.search(text))
                linked = managed_linked or bool(_DECISIONS_MENTION_RE.search(text))
        except (ValueError, OSError):
            exists = False
            linked = False
            managed_linked = False
        providers.append(
            {
                "id": spec["id"],
                "label": spec["label"],
                "filename": filename,
                "exists": exists,
                "linked": linked,
                "managed_linked": managed_linked,
            }
        )
    return {
        "repo_root": str(resolved_repo),
        "mirror_path": display_info["mirror_path"],
        "display_mirror_path": display_info["display_mirror_path"],
        "is_portable": display_info["is_portable"],
        "portability_warning": display_info["portability_warning"],
        "providers": providers,
    }


def update_cli_link(
    target: str,
    action: str,
    *,
    repo_root: Optional[Path | str] = None,
) -> dict[str, Any]:
    """Link or unlink a portable managed instructions block in CLAUDE.md, AGENTS.md, or GEMINI.md."""
    if action not in ("link", "unlink"):
        raise ValueError("Action must be 'link' or 'unlink'")
    resolved_repo = resolve_repo_root(repo_root)
    if not resolved_repo.is_dir():
        raise ValueError("Active project folder does not exist")
    real_target = _resolve_cli_link_target(resolved_repo, target)
    display_info = get_mirror_display_info(resolved_repo)
    lock_path = youros_home() / "decisions" / repo_slug(resolved_repo) / "cli-links.lock"

    already_linked = False
    removed = False

    with exclusive_file_lock(lock_path):
        existing = ""
        if real_target.is_file():
            existing = real_target.read_text(encoding="utf-8")

        if action == "link":
            if _MANAGED_BLOCK_RE.search(existing) or _DECISIONS_MENTION_RE.search(existing):
                already_linked = True
            else:
                block = _build_managed_instruction_block(bool(display_info["is_portable"]))
                if existing:
                    if existing.endswith("\n\n"):
                        new_content = existing + block
                    elif existing.endswith("\n"):
                        new_content = existing + "\n" + block
                    else:
                        new_content = existing + "\n\n" + block
                else:
                    new_content = block
                atomic_write_text(real_target, new_content)
        else:
            if real_target.is_file() and _MANAGED_BLOCK_RE.search(existing):
                stripped = _MANAGED_BLOCK_RE.sub("", existing)
                stripped = re.sub(r"\n{3,}", "\n\n", stripped)
                stripped = stripped.strip("\n")
                new_content = (stripped + "\n") if stripped else ""
                atomic_write_text(real_target, new_content)
                removed = True

    status = get_cli_links_status(resolved_repo)
    return {
        "ok": True,
        "target": target,
        "action": action,
        "already_linked": already_linked,
        "removed": removed,
        **status,
    }
