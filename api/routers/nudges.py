"""Unified proactive smart nudges router.

Aggregates up to 3 calm, plain-English nudges from:
1. Active task suggestions (stale P0s, hidden bottlenecks, forgotten tasks, etc.)
2. Confirmed or high-signal observation patterns (repeated workflows, recurring blockers)
3. Proven agent templates ready to reuse

Snoozed, dismissed, and resolved nudge state is persisted atomically (mode 0o600)
at <youros_home()>/nudges_state.json, resolving YOUROS_HOME dynamically on every
read and write.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional
from urllib.parse import quote

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from routers import patterns as patterns_router
from services import agent_patterns as agent_patterns_service
from services import task_suggestions
from services.atomic_io import SECRET_FILE_MODE, atomic_write_json
from services.ostk import OstkError, ostk
from services.youros_paths import youros_home

_log = logging.getLogger(__name__)

router = APIRouter(prefix="/nudges", tags=["nudges"])

MAX_NUDGES = 3


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _state_path() -> Path:
    """Resolve nudges state path dynamically so YOUROS_HOME overrides take effect."""
    return youros_home() / "nudges_state.json"


def _default_state() -> dict[str, Any]:
    return {"dismissed": [], "applied": [], "snoozed": {}}


def _load_state() -> dict[str, Any]:
    path = _state_path()
    if not path.exists():
        return _default_state()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return _default_state()
    if not isinstance(raw, dict):
        return _default_state()
    dismissed = raw.get("dismissed")
    applied = raw.get("applied")
    snoozed = raw.get("snoozed")
    return {
        "dismissed": [str(x) for x in dismissed] if isinstance(dismissed, list) else [],
        "applied": [str(x) for x in applied] if isinstance(applied, list) else [],
        "snoozed": (
            {str(k): str(v) for k, v in snoozed.items()}
            if isinstance(snoozed, dict)
            else {}
        ),
    }


def _save_state(state: dict[str, Any]) -> None:
    atomic_write_json(_state_path(), state, mode=SECRET_FILE_MODE)


def _parse_iso(ts: Optional[str]) -> Optional[datetime]:
    if not ts:
        return None
    s = ts.strip()
    if not s:
        return None
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _is_hidden(nudge_id: str, state: dict[str, Any], now: datetime) -> bool:
    if nudge_id in state["dismissed"] or nudge_id in state["applied"]:
        return True
    snooze_until_raw = state["snoozed"].get(nudge_id)
    if snooze_until_raw:
        snooze_until = _parse_iso(snooze_until_raw)
        if snooze_until is not None and snooze_until > now:
            return True
    return False


# ---------------------------------------------------------------------------
# Candidate builders (each fails open on error)
# ---------------------------------------------------------------------------

_TASK_RULE_META: dict[str, tuple[float, str, str]] = {
    "hidden_bottleneck": (95.0, "Unblock waiting tasks", "Bump to P0"),
    "stale_p0_long": (90.0, "Review long-running P0 task", "Close task"),
    "stale_p0": (85.0, "Quiet P0 task needs a check-in", "Demote to P1"),
    "too_many_p0s": (75.0, "Trim your P0 list", "Demote to P1"),
    "orphaned_cluster": (70.0, "Link related tasks", "Link tasks"),
    "missing_description": (65.0, "Add context to a priority task", "Add description"),
    "forgotten": (60.0, "Clean up a forgotten task", "Close task"),
    "long_blocked": (55.0, "Task waiting on a stale blocker", "Review blocker"),
}


async def _collect_task_suggestion_nudges() -> list[dict[str, Any]]:
    try:
        items = await task_suggestions.suggestions()
    except Exception:
        _log.debug("nudges: task_suggestions collector failed", exc_info=True)
        return []

    if not items:
        return []

    task_titles: dict[str, str] = {}
    try:
        all_tasks = await ostk.list_tasks()
        for t in all_tasks or []:
            if isinstance(t, dict) and t.get("id"):
                t_title = str(t.get("title") or "").strip()
                if t_title:
                    task_titles[str(t["id"])] = t_title
    except Exception:
        _log.debug("nudges: task title lookup failed", exc_info=True)
        task_titles = {}

    out: list[dict[str, Any]] = []
    for item in items or []:
        if not isinstance(item, dict) or not item.get("id"):
            continue
        rule_type = str(item.get("type") or "")
        score, base_title, action_label = _TASK_RULE_META.get(
            rule_type, (50.0, "Task cleanup suggestion", "Apply")
        )
        task_id = str(item.get("task_id") or "")
        action_payload = item.get("suggested_action_payload") or {}
        task_title = str(item.get("task_title") or task_titles.get(task_id) or "").strip()
        tag = (
            str(action_payload.get("tag") or "").strip()
            if isinstance(action_payload, dict)
            else ""
        )

        if rule_type == "orphaned_cluster" and tag:
            display_title = f'Link related tasks ("{tag}")'
        elif task_title and task_title.lower() not in base_title.lower():
            truncated = f"{task_title[:68]}{'...' if len(task_title) > 68 else ''}"
            display_title = f"{base_title}: {truncated}"
        else:
            display_title = base_title

        out.append({
            "id": f"task:{item['id']}",
            "source": "task_suggestions",
            "title": display_title,
            "reason": str(item.get("message") or display_title),
            "action_label": action_label,
            "payload": {
                "suggestion_id": item["id"],
                "task_id": task_id,
                "task_title": task_title,
                "type": rule_type,
                "suggested_action": item.get("suggested_action"),
                "suggested_action_payload": action_payload,
            },
            "_score": score,
        })
    return out


async def _collect_pattern_nudges() -> list[dict[str, Any]]:
    try:
        resp = await patterns_router.get_clusters()
        clusters = resp.get("clusters", []) if isinstance(resp, dict) else []
    except Exception:
        _log.debug("nudges: patterns collector failed", exc_info=True)
        return []

    out: list[dict[str, Any]] = []
    for c in clusters:
        if not isinstance(c, dict) or not c.get("id"):
            continue
        tier = int(c.get("tier", 1))
        if tier == 0:
            continue
        kind = str(c.get("kind") or "")
        count = int(c.get("count", 0))
        label = str(c.get("label") or f"Pattern: {kind}")

        is_high_signal = (
            tier >= 2
            or (kind in ("workflow:repeat", "blocker:recurring") and count >= 2)
            or count >= 3
        )
        if not is_high_signal:
            continue

        if kind == "blocker:recurring":
            score = 88.0 + min(count * 2.0, 10.0) + (5.0 if tier >= 2 else 0.0)
            title = "Address a recurring blocker"
            reason = (
                f"{label} (came up {count} times). "
                "Worth tackling the root cause so it stops slowing you down."
            )
            action_label = "Track root cause"
        elif kind == "workflow:repeat":
            score = 82.0 + min(count * 2.0, 10.0) + (5.0 if tier >= 2 else 0.0)
            title = "Turn a repeated workflow into a shortcut"
            reason = (
                f"{label} (seen {count} times). "
                "Save it as a reusable shortcut so you do not have to repeat the same steps."
            )
            action_label = "Save shortcut"
        else:
            score = (72.0 if tier >= 2 else 58.0) + min(float(count), 8.0)
            title = label
            reason = f"Noticed {count} times across your recent sessions."
            action_label = "Confirm pattern"

        out.append({
            "id": f"pattern:{c['id']}",
            "source": "patterns",
            "title": title,
            "reason": reason,
            "action_label": action_label,
            "payload": {
                "cluster_id": c["id"],
                "kind": kind,
                "topic": c.get("topic", ""),
                "count": count,
                "tier": tier,
            },
            "_score": score,
        })
    return out


def _collect_agent_pattern_nudges() -> list[dict[str, Any]]:
    try:
        proven = agent_patterns_service.proven_templates()
    except Exception:
        _log.debug("nudges: agent_patterns collector failed", exc_info=True)
        return []

    out: list[dict[str, Any]] = []
    for entry in proven or []:
        if not isinstance(entry, dict):
            continue
        tid = str(entry.get("template_id") or entry.get("template_name") or "").strip()
        if not tid:
            continue
        tname = str(entry.get("template_name") or tid)
        rate = float(entry.get("success_rate") or 0.0)
        rate_pct = int(round(rate * 100))
        runs = int(entry.get("spawn_count") or 0)
        model = str(entry.get("model") or "sonnet")

        score = 68.0 + min(rate * 10.0, 10.0) + min(float(runs), 5.0)
        out.append({
            "id": f"agent:{tid}",
            "source": "agent_patterns",
            "title": f'Reuse proven template "{tname}"',
            "reason": (
                f'"{tname}" succeeded {rate_pct}% of the time across '
                f"{runs} runs on {model}."
            ),
            "action_label": "Use template",
            "payload": {
                "template_id": tid,
                "template_name": tname,
                "model": model,
                "budget": entry.get("budget"),
                "success_rate": rate,
                "spawn_count": runs,
            },
            "_score": score,
        })
    return out


# ---------------------------------------------------------------------------
# Request models
# ---------------------------------------------------------------------------


class SnoozeRequest(BaseModel):
    hours: int = Field(default=24, ge=1, le=168)


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------


@router.get("")
async def list_nudges():
    """Return up to 3 ranked, calm, plain-English proactive nudges."""
    now = _utcnow()
    state = _load_state()

    candidates: list[dict[str, Any]] = []
    candidates.extend(await _collect_task_suggestion_nudges())
    candidates.extend(await _collect_pattern_nudges())
    candidates.extend(_collect_agent_pattern_nudges())

    visible = [c for c in candidates if not _is_hidden(c["id"], state, now)]
    visible.sort(key=lambda c: (-float(c.get("_score", 0.0)), c["id"]))

    result = []
    for c in visible[:MAX_NUDGES]:
        result.append({
            "id": c["id"],
            "source": c["source"],
            "title": c["title"],
            "reason": c["reason"],
            "action_label": c["action_label"],
            "payload": c["payload"],
        })
    return {"nudges": result}


@router.post("/{nudge_id}/apply")
async def apply_nudge(nudge_id: str):
    """Execute a nudge action and mark it resolved so it does not reappear."""
    state = _load_state()

    if nudge_id.startswith("task:"):
        suggestion_id = nudge_id[len("task:"):]
        suggestion = await task_suggestions.get_suggestion(suggestion_id)
        if suggestion is None:
            raise HTTPException(status_code=404, detail="Nudge not found")

        if suggestion.get("suggested_action") is None:
            task_suggestions.dismiss_suggestion(suggestion_id)
            result: dict[str, Any] = {"ok": True, "result": "Marked as reviewed"}
        else:
            try:
                result = await task_suggestions.apply_suggestion(suggestion_id)
            except OstkError as exc:
                raise HTTPException(
                    status_code=500, detail=f"Failed to apply nudge: {exc}"
                )
            if not result.get("ok"):
                err = str(result.get("error") or "Could not apply nudge")
                if err == "suggestion not found":
                    raise HTTPException(status_code=404, detail="Nudge not found")
                raise HTTPException(status_code=400, detail=err)

        if nudge_id not in state["applied"]:
            state["applied"].append(nudge_id)
        state["snoozed"].pop(nudge_id, None)
        _save_state(state)
        return {
            "ok": True,
            "id": nudge_id,
            "source": "task_suggestions",
            "result": result.get("result", "Applied"),
            "needs_user_input": bool(result.get("needs_user_input", False)),
        }

    if nudge_id.startswith("pattern:"):
        cluster_id = nudge_id[len("pattern:"):]
        matched_cluster: Optional[dict[str, Any]] = None
        try:
            cluster_data = await patterns_router.get_clusters()
            for c in cluster_data.get("clusters", []):
                if c.get("id") == cluster_id:
                    matched_cluster = c
                    break
        except Exception:
            matched_cluster = None

        if matched_cluster is not None and int(matched_cluster.get("tier", 1)) < 2:
            try:
                patterns_router.store_tier(
                    cluster_id,
                    2,
                    label=str(matched_cluster.get("label") or ""),
                    kind=str(matched_cluster.get("kind") or ""),
                )
            except Exception:
                _log.debug("nudges: best-effort tier confirm skipped", exc_info=True)

        result_msg = "Pattern action recorded"
        created_task_out: Optional[str] = None
        if matched_cluster is not None and str(matched_cluster.get("kind") or "") == "blocker:recurring":
            label = str(matched_cluster.get("label") or "").strip()
            task_title = f"Investigate {label}" if label else f"Investigate recurring blocker ({cluster_id})"
            try:
                created_task_out = await ostk.add_task(
                    task_title[:120],
                    priority="P1",
                    description=f"Created from Smart Suggestions for recurring blocker pattern {cluster_id}.",
                )
                result_msg = "Created P1 root-cause task."
            except (OstkError, Exception):
                _log.debug("nudges: best-effort root-cause task creation skipped", exc_info=True)

        if nudge_id not in state["applied"]:
            state["applied"].append(nudge_id)
        state["snoozed"].pop(nudge_id, None)
        _save_state(state)
        payload: dict[str, Any] = {
            "ok": True,
            "id": nudge_id,
            "source": "patterns",
            "result": result_msg,
        }
        if created_task_out:
            payload["task_output"] = created_task_out
        return payload

    if nudge_id.startswith("agent:"):
        template_id = nudge_id[len("agent:"):].strip()
        if nudge_id not in state["applied"]:
            state["applied"].append(nudge_id)
        state["snoozed"].pop(nudge_id, None)
        _save_state(state)
        return {
            "ok": True,
            "id": nudge_id,
            "source": "agent_patterns",
            "result": "Opening agent template",
            "redirect_url": f"/agents?template={quote(template_id, safe='')}",
        }

    raise HTTPException(status_code=404, detail="Nudge not found")


@router.post("/{nudge_id}/snooze")
async def snooze_nudge(nudge_id: str, body: Optional[SnoozeRequest] = None):
    """Hide a nudge for a number of hours (1 to 168, default 24)."""
    hours = body.hours if body is not None else 24
    snooze_until = (_utcnow() + timedelta(hours=hours)).isoformat()

    state = _load_state()
    state["snoozed"][nudge_id] = snooze_until
    _save_state(state)

    return {
        "ok": True,
        "id": nudge_id,
        "hours": hours,
        "snooze_until": snooze_until,
    }


@router.post("/{nudge_id}/dismiss")
async def dismiss_nudge(nudge_id: str):
    """Permanently hide a nudge ID (delegating task suggestions cleanly)."""
    if nudge_id.startswith("task:"):
        suggestion_id = nudge_id[len("task:"):]
        try:
            task_suggestions.dismiss_suggestion(suggestion_id)
        except Exception:
            _log.debug("nudges: task suggestion dismiss failed", exc_info=True)

    state = _load_state()
    if nudge_id not in state["dismissed"]:
        state["dismissed"].append(nudge_id)
    state["snoozed"].pop(nudge_id, None)
    _save_state(state)

    return {"ok": True, "id": nudge_id, "dismissed": True}
