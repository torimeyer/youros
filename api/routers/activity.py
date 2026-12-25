import asyncio
import json
import re
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any, Optional

from fastapi import APIRouter, Query

from config import OSTK_DIR
from routers.agent_undo import (
    _build_diff_preview,
    _extract_recorded_commit_sha,
    _get_agent_meta,
    _is_git_repo,
    _is_merge_commit,
    _verify_commit_in_repo,
)
from routers.turn_audit import list_recent_turns
from services.ostk import ostk, invalidate_audit_cache, read_audit_entries
from services.secret_scanner import redact_secrets

router = APIRouter(tags=["activity"])

_AGENT_NAME_QUOTED_RE = re.compile(r'name="([^"]+)"')
_AGENT_NAME_BARE_RE = re.compile(r"\bname=([^\s]+)")
_SINGLE_TOKEN_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
_SHA_RE = re.compile(r"^[0-9a-f]{7,40}$", re.IGNORECASE)
_MAX_ACTIVITY_GIT_LOOKUPS = 10


EVENT_LABELS = {
    "task.added": "Task created",
    "task.closed": "Task closed",
    "task.reopened": "Task reopened",
    "needle.linked": "Tasks linked",
    "needle.activated": "Task activated",
    "agent.spawned": "Agent started",
    "agent.completed": "Agent finished",
    "agent.failed": "Agent failed",
    "agent.killed": "Agent stopped",
    "chat.file_edit": "Chat edited files",
    "session.shutdown": "Session ended",
    "decision.recorded": "Decision recorded",
    "tack.unknown": "Unrecognized command",
    "tack.resolved": "Command resolved",
    "draft.created": "Draft created",
    "needle.refined": "Task refined",
    "request.submitted": "Request submitted",
    "request.denied": "Request denied",
    "spec_built_start": "Build started",
    "spec_built_complete": "Build finished",
    "spec_journey_started": "Journey started",
    "spec_journey_complete": "Journey completed",
}

EVENT_CATEGORIES = {
    "task.added": "task",
    "task.closed": "task",
    "task.reopened": "task",
    "needle.linked": "task",
    "needle.activated": "task",
    "needle.refined": "task",
    "agent.spawned": "agent",
    "agent.completed": "agent",
    "agent.failed": "agent",
    "agent.killed": "agent",
    "chat.file_edit": "chat",
    "session.shutdown": "system",
    "decision.recorded": "decision",
    "tack.unknown": "system",
    "tack.resolved": "system",
    "draft.created": "system",
    "request.submitted": "system",
    "request.denied": "system",
}

# Events that are internal system noise. Hiding them keeps the feed
# focused on actions the user actually cares about.
HIDDEN_EVENTS = {
    "chat.completion",
    "tool.bash",
    "heartbeat_injected",
    "tack.unknown",
    "cli.deprecated",
}


def _extract_agent_name(ev: dict[str, Any], detail: str) -> Optional[str]:
    """Extract an agent name from a raw event dict or detail string."""
    direct = ev.get("agent_name") or ev.get("name")
    if isinstance(direct, str) and direct.strip():
        return direct.strip()
    if detail:
        quoted = _AGENT_NAME_QUOTED_RE.search(detail)
        if quoted:
            return quoted.group(1).strip()
        bare = _AGENT_NAME_BARE_RE.search(detail)
        if bare:
            return bare.group(1).strip()
        stripped = detail.strip()
        if _SINGLE_TOKEN_RE.match(stripped):
            return stripped
    return None


def _meta_repo_path(meta: dict[str, Any]) -> Optional[Path]:
    for key in ("repo_path", "project_path"):
        raw = meta.get(key)
        if isinstance(raw, str) and raw.strip():
            try:
                candidate = Path(raw.strip()).expanduser().resolve()
                if _is_git_repo(candidate):
                    return candidate
            except OSError:
                continue
    return None


def _enrich_agent_entry_sync(
    agent_name: str,
    event_type: str,
    raw_commit_sha: Optional[str],
    allow_git_lookup: bool,
) -> tuple[dict[str, Any], bool]:
    """Build optional undo/diff metadata for an agent timeline row.

    Returns (extra_fields, did_git_lookup).
    """
    extra: dict[str, Any] = {"agent_name": agent_name}
    meta = _get_agent_meta(agent_name)
    repo = _meta_repo_path(meta)
    if repo is not None:
        extra["repo_name"] = repo.name

    commit_sha: Optional[str] = None
    if isinstance(raw_commit_sha, str) and _SHA_RE.match(raw_commit_sha.strip()):
        commit_sha = raw_commit_sha.strip()
    if not commit_sha and meta:
        commit_sha = _extract_recorded_commit_sha(meta)

    did_git_lookup = False
    if event_type == "agent.completed" and commit_sha:
        if repo is not None and allow_git_lookup:
            did_git_lookup = True
            verified = _verify_commit_in_repo(commit_sha, repo)
            if verified:
                commit_sha = verified
                extra["commit_sha"] = commit_sha
                is_merge = _is_merge_commit(repo, commit_sha)
                extra["undoable"] = is_merge is False
                preview = _build_diff_preview(repo, commit_sha)
                if preview:
                    extra["diff_preview"] = preview
            else:
                extra["commit_sha"] = commit_sha
                extra["undoable"] = False
        else:
            extra["commit_sha"] = commit_sha
            extra["undoable"] = True
            stored_preview = meta.get("diff_preview")
            if isinstance(stored_preview, str) and stored_preview.strip():
                extra["diff_preview"] = redact_secrets(stored_preview)[:12_000]

    return extra, did_git_lookup


@router.get("/activity")
async def get_activity(
    last: int = Query(default=50, ge=1, le=500),
    target: Optional[str] = Query(default=None),
    journey_id: Optional[str] = Query(default=None),
):
    """Return a chronological feed of everything that happened.

    Each event includes:
    - timestamp: ISO timestamp
    - event: raw event type (e.g. task.added)
    - label: plain-language description (e.g. "Task created")
    - category: grouping for filters (task, agent, chat, system)
    - detail: extra info like the task ID and title
    - Optional metadata when available: agent_name, repo_name, commit_sha,
      turn_id, undoable, diff_preview
    """
    # Over-fetch the raw window (->2887): the history log also contains
    # hidden internal rows (HIDDEN_EVENTS, e.g. cli.deprecated noise written
    # by deprecated-alias CLI calls). Fetching exactly `last` raw rows let
    # that noise consume the whole window and the feed filtered down to
    # nothing. Fetch a larger window, filter, then trim to `last` below.
    fetch_last = min(5000, max(last * 10, 500))
    raw_events = await ostk.get_history(last=fetch_last, target=target)

    # Pre-fetch tasks to enrich titles for 'Closed' events that only have IDs.
    # ostk.list_tasks is TTL-cached so this is fast across concurrent calls.
    task_map = {}
    try:
        all_tasks = await ostk.list_tasks()
        task_map = {t["id"]: t.get("title", "") for t in all_tasks}
    except Exception:
        pass

    # Build a timestamp-keyed index from audit.jsonl entries that carry a
    # journey_id field so we can (a) enrich activity events with their journey_id
    # and (b) filter by journey_id when the query param is set.
    # The audit.jsonl "ts" field is the authoritative ISO timestamp; ostk history
    # lines use a compatible format so the first 19 chars match closely enough.
    journey_index: dict[str, str] = {}  # ts_prefix -> journey_id
    journey_detail_index: dict[str, dict] = {}  # ts_prefix -> full audit entry
    if journey_id or True:  # always build; cost is amortised by read_audit_entries cache
        try:
            audit_entries = read_audit_entries(OSTK_DIR / "audit.jsonl")
            for entry in audit_entries:
                jid = entry.get("journey_id")
                if jid:
                    ts = entry.get("ts", "")
                    if ts:
                        # Use first 19 chars (YYYY-MM-DDTHH:MM:SS) as key
                        key = ts[:19]
                        journey_index[key] = jid
                        journey_detail_index[key] = entry
        except Exception:
            pass

    # When journey_id is requested but audit has matching entries, also include
    # those trace events directly (they may not appear in ostk history output).
    extra_events: list[dict] = []
    if journey_id:
        for entry in journey_detail_index.values():
            if entry.get("journey_id") == journey_id:
                ev_type = entry.get("event", "")
                ts = entry.get("ts", "")
                detail_parts = []
                for k, v in entry.items():
                    if k not in ("ts", "trace_id", "event", "journey_id"):
                        detail_parts.append(f"{k}={v}")
                extra_events.append({
                    "timestamp": ts,
                    "event": ev_type,
                    "label": EVENT_LABELS.get(ev_type, ev_type.replace(".", " ").title()),
                    "category": EVENT_CATEGORIES.get(ev_type, "other"),
                    "detail": " ".join(detail_parts),
                    "journey_id": journey_id,
                })

    # Load recent chat file-edit turns so timeline rows can expose inline diffs and undo.
    recent_turns: list[dict[str, Any]] = []
    turn_by_id: dict[str, dict[str, Any]] = {}
    if not target and not journey_id:
        try:
            recent_turns = await asyncio.to_thread(list_recent_turns, min(last, 50))
            turn_by_id = {t["turn_id"]: t for t in recent_turns if t.get("turn_id")}
        except Exception:
            recent_turns = []
            turn_by_id = {}

    events = []
    seen_turn_ids: set[str] = set()
    git_lookups = 0

    for ev in raw_events:
        event_type = ev.get("event", "")
        if event_type in HIDDEN_EVENTS:
            continue
        detail = ev.get("detail", "")
        if event_type == "tack.resolved":
            inp = detail.split("input=", 1)[-1][:60] if "input=" in detail else detail[:60]
            detail = f"Ran: {inp}" if inp else detail
        elif event_type in ("task.closed", "task.reopened", "needle.activated"):
            # ostk emits "->NNN reason: none" when no close reason was given.
            # Strip the meaningless "reason: none" / "reason: null" suffix so
            # the feed shows the task ID and title only.
            detail = re.sub(r"\s+reason:\s*(none|null)\s*$", "", detail, flags=re.IGNORECASE).strip()

            # Enrich with title if detail is just an ID (e.g. "->2203")
            if detail.startswith("→") and " " not in detail:
                title = task_map.get(detail)
                if title:
                    detail = f"{detail} {title}"

        # Attach journey_id from audit index when the timestamp prefix matches.
        ts_key = ev.get("timestamp", "")[:19]
        ev_journey_id = journey_index.get(ts_key)

        entry: dict[str, Any] = {
            "timestamp": ev.get("timestamp", ""),
            "event": event_type,
            "label": EVENT_LABELS.get(event_type, event_type.replace(".", " ").title()),
            "category": EVENT_CATEGORIES.get(event_type, "other"),
            "detail": detail,
        }
        if ev_journey_id:
            entry["journey_id"] = ev_journey_id

        # Enrich agent events with safe undo/diff metadata when available.
        if event_type.startswith("agent."):
            agent_name = _extract_agent_name(ev, detail)
            if agent_name:
                audit_row = journey_detail_index.get(ts_key) or {}
                raw_sha = ev.get("commit_sha") or audit_row.get("commit_sha")
                agent_extra, did_lookup = await asyncio.to_thread(
                    _enrich_agent_entry_sync,
                    agent_name,
                    event_type,
                    raw_sha if isinstance(raw_sha, str) else None,
                    git_lookups < _MAX_ACTIVITY_GIT_LOOKUPS,
                )
                if did_lookup:
                    git_lookups += 1
                entry.update(agent_extra)

        # Attach turn_audit metadata if this event already references a turn_id.
        ev_turn_id = ev.get("turn_id")
        if isinstance(ev_turn_id, str) and ev_turn_id in turn_by_id:
            t_rec = turn_by_id[ev_turn_id]
            seen_turn_ids.add(ev_turn_id)
            entry["turn_id"] = ev_turn_id
            entry["undoable"] = bool(t_rec.get("undoable"))
            if t_rec.get("diff_preview"):
                entry["diff_preview"] = t_rec["diff_preview"]

        # Filter by journey_id when requested (->2518).
        if journey_id and ev_journey_id != journey_id:
            continue

        events.append(entry)

    # Merge recent chat file-edit turns from turn_audit_store into the timeline.
    for turn in recent_turns:
        tid = turn.get("turn_id")
        if not tid or tid in seen_turn_ids:
            continue
        turn_entry: dict[str, Any] = {
            "timestamp": turn.get("created_at", ""),
            "event": "chat.file_edit",
            "label": EVENT_LABELS["chat.file_edit"],
            "category": EVENT_CATEGORIES["chat.file_edit"],
            "detail": turn.get("summary", "Edited files in chat"),
            "turn_id": tid,
            "undoable": bool(turn.get("undoable")),
        }
        if turn.get("diff_preview"):
            turn_entry["diff_preview"] = turn["diff_preview"]
        events.append(turn_entry)

    # Merge trace-only events (from audit.jsonl) that weren't in ostk history.
    if journey_id and extra_events:
        existing_ts = {e["timestamp"][:19] for e in events}
        for ex in extra_events:
            if ex["timestamp"][:19] not in existing_ts:
                events.append(ex)

    # Return newest first for the feed, trimmed to the requested count
    # (the fetch window above is deliberately larger than `last`).
    events.sort(key=lambda e: e.get("timestamp", ""), reverse=True)
    events = events[:last]

    return {"events": events, "count": len(events)}


@router.post("/activity/dedupe-audit")
async def dedupe_audit_log(window_seconds: int = 60):
    """Collapse duplicate ``agent.completed`` (and ``agent.failed``) rows in
    `.ostk/audit.jsonl` down to one per ``(name, window_seconds)`` bucket.

    Intended as a one-shot cleanup for audit logs that accumulated duplicates
    before the in-process dedup guard was added. Returns the number of rows
    removed.

    Parameters
    ----------
    window_seconds:
        Any two events with the same event type and agent name whose
        timestamps fall within this many seconds of each other are
        considered duplicates; all but the first are removed.
        Default: 60.
    """
    audit_path = OSTK_DIR / "audit.jsonl"
    if not audit_path.exists():
        return {"removed": 0, "message": "audit.jsonl not found"}

    try:
        lines = audit_path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError as exc:
        return {"removed": 0, "error": str(exc)}

    kept: list[str] = []
    removed = 0
    # last_seen[(event_type, agent_name)] -> datetime of the last kept event
    last_seen: dict[tuple[str, str], datetime] = {}
    dedupe_events = {"agent.completed", "agent.failed"}

    for raw in lines:
        raw = raw.strip()
        if not raw:
            kept.append(raw)
            continue
        try:
            entry = json.loads(raw)
        except json.JSONDecodeError:
            kept.append(raw)
            continue

        event_type = entry.get("event", "")
        name = entry.get("name", "")

        if event_type not in dedupe_events or not name:
            kept.append(raw)
            continue

        ts_raw = entry.get("timestamp", "")
        try:
            ts = datetime.fromisoformat(ts_raw.replace("Z", "+00:00"))
        except (ValueError, AttributeError):
            kept.append(raw)
            continue

        key = (event_type, name)
        prev = last_seen.get(key)
        if prev is not None and (ts - prev).total_seconds() < window_seconds:
            # Duplicate within the window: drop it.
            removed += 1
            continue

        last_seen[key] = ts
        kept.append(raw)

    if removed == 0:
        return {"removed": 0, "message": "No duplicates found"}

    # Write the cleaned file atomically.
    tmp_path = audit_path.with_suffix(".jsonl.dedup_tmp")
    try:
        tmp_path.write_text("\n".join(kept) + "\n", encoding="utf-8")
        tmp_path.replace(audit_path)
    except OSError as exc:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        return {"removed": 0, "error": f"Failed to write cleaned file: {exc}"}

    # Invalidate the ostk audit cache so the next read picks up the cleaned file.
    try:
        invalidate_audit_cache(audit_path)
    except Exception:
        pass

    return {"removed": removed, "message": f"Removed {removed} duplicate rows"}
