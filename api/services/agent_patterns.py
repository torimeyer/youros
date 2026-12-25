"""Heuristic pattern recognition over past agent runs.

Mines the existing ``agent_state.json`` and ``agent_durations.json`` files,
plus any Claude Code transcripts on disk, and produces actionable
recommendations the user can see in the Insights tab.

This is NOT machine learning. It is a dumb analyzer that:
- Classifies each run (completed, failed, abandoned).
- Computes per-template stats (spawn count, success rate, median duration, best model).
- Applies a fixed rule set to emit recommendations (underbudgeted, overbudgeted,
  wrong model, slow template, abandoned pattern, high-success template).
- Detects consecutive failures (3+) and generates suggested adjustments.
- Identifies consistently successful templates and saves them as "proven".

Proven templates live in ``~/.youros/proven_templates.json`` so they survive
``git pull``.
"""

from __future__ import annotations

import copy
import json
import statistics
import threading
from collections import OrderedDict
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from config import OSTK_DIR
from services.agent_templates_store import BUILTIN_AGENT_TEMPLATES
from services.youros_paths import youros_home

# Paths the analyzer reads from. Kept as module-level constants so tests can
# patch them cleanly.
AGENT_STATE_PATH = OSTK_DIR / "agent_state.json"
AGENT_DURATIONS_PATH = OSTK_DIR / "agent_durations.json"
AGENT_TEMPLATES_PATH = youros_home() / "agent_templates.json"
PROVEN_TEMPLATES_PATH = youros_home() / "proven_templates.json"
DELETED_AGENTS_PATH = OSTK_DIR / "deleted_agents.json"

# Additional built-in task spawn modes used by the Tasks page ("quick" and "plan")
# that do not appear as standalone cards in BUILTIN_AGENT_TEMPLATES.
_EXTRA_BUILTIN_SPAWN_TEMPLATES: tuple[dict[str, Any], ...] = (
    {
        "id": "builtin-quick",
        "name": "Quick Build",
        "aliases": ["quick"],
        "model": "sonnet",
        "budget": 2.0,
        "source": "builtin",
    },
    {
        "id": "builtin-plan",
        "name": "Plan",
        "aliases": ["plan"],
        "model": "sonnet",
        "budget": 2.0,
        "source": "builtin",
    },
)

_CACHE_MAX_ENTRIES = 8
_CACHE_LOCK = threading.Lock()
_ANALYSIS_CACHE: OrderedDict[tuple[Any, ...], dict[str, Any]] = OrderedDict()


def invalidate_cache() -> None:
    """Clear cached analyze_runs() and template_stats() snapshots."""
    with _CACHE_LOCK:
        _ANALYSIS_CACHE.clear()


def _file_sig(path: Path) -> tuple[int, int]:
    try:
        st = path.stat()
        return (st.st_mtime_ns, st.st_size)
    except OSError:
        return (0, 0)


def _cache_key() -> tuple[Any, ...]:
    state_mtime_ns, state_size = _file_sig(AGENT_STATE_PATH)
    tmpl_mtime_ns, tmpl_size = _file_sig(AGENT_TEMPLATES_PATH)
    del_mtime_ns, del_size = _file_sig(DELETED_AGENTS_PATH)
    return (
        state_mtime_ns,
        state_size,
        tmpl_mtime_ns,
        tmpl_size,
        str(AGENT_STATE_PATH),
        str(AGENT_TEMPLATES_PATH),
        len(BUILTIN_AGENT_TEMPLATES),
        del_mtime_ns,
        del_size,
        str(DELETED_AGENTS_PATH),
        id(_cost_from_transcript),
        id(_load_agent_state),
    )


# ---------- low level loaders ----------

def _load_json(path: Path, default: Any) -> Any:
    try:
        if not path.exists():
            return default
        text = path.read_text()
        if not text.strip():
            return default
        return json.loads(text)
    except (json.JSONDecodeError, OSError):
        return default


def _load_agent_state() -> dict:
    data = _load_json(AGENT_STATE_PATH, {})
    return data if isinstance(data, dict) else {}


def _load_deleted_agents() -> set:
    """Return the set of agent names that have been explicitly deleted."""
    data = _load_json(DELETED_AGENTS_PATH, [])
    if isinstance(data, list):
        return set(data)
    return set()


def _load_duration_stats() -> list[dict]:
    data = _load_json(AGENT_DURATIONS_PATH, {"durations": []})
    if isinstance(data, dict):
        durs = data.get("durations", [])
        return durs if isinstance(durs, list) else []
    return []


def _load_custom_templates() -> list[dict]:
    data = _load_json(AGENT_TEMPLATES_PATH, [])
    return data if isinstance(data, list) else []


def _load_all_templates() -> list[dict]:
    """Merge BUILTIN_AGENT_TEMPLATES with custom templates from AGENT_TEMPLATES_PATH.

    Custom templates override built-ins on matching ``id`` or lowercased ``name``
    while preserving built-in fields when a disk entry is a partial marketplace
    install record (e.g. ``{"id": "builtin-pm-roadmap", "installed": True}``).
    """
    merged: list[dict] = [dict(t) for t in BUILTIN_AGENT_TEMPLATES]
    seen_ids = {str(t.get("id") or "") for t in merged if t.get("id")}
    seen_names = {(t.get("name") or "").strip().lower() for t in merged if t.get("name")}
    for extra in _EXTRA_BUILTIN_SPAWN_TEMPLATES:
        eid = str(extra.get("id") or "")
        ename = (extra.get("name") or "").strip().lower()
        if eid not in seen_ids and ename not in seen_names:
            merged.append(dict(extra))
            if eid:
                seen_ids.add(eid)
            if ename:
                seen_names.add(ename)

    for custom in _load_custom_templates():
        if not isinstance(custom, dict):
            continue
        cid = str(custom.get("id") or "").strip()
        cname = str(custom.get("name") or "").strip().lower()
        match_idx: Optional[int] = None
        for idx, existing in enumerate(merged):
            if cid and str(existing.get("id") or "").strip() == cid:
                match_idx = idx
                break
            if cname and str(existing.get("name") or "").strip().lower() == cname:
                match_idx = idx
                break
        if match_idx is not None:
            merged[match_idx] = {
                **merged[match_idx],
                **custom,
                "_is_custom": bool(cname),
            }
        else:
            merged.append({**custom, "_is_custom": True})

    return merged


# ---------- helpers ----------

def _parse_iso(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return None


def _classify_status(meta: dict) -> str:
    """Bucket an agent's raw status into: completed, failed, abandoned, running.

    ``meta`` comes straight out of ``agent_state.json``. Some rows have mixed
    signals (e.g. both abandoned_at and completed_at); completed wins.
    """
    raw = (meta.get("status") or "").lower()
    if raw in ("completed", "failed", "abandoned", "running"):
        return raw
    if raw in ("stopped", "killed"):
        return "failed"
    return "abandoned"


def _duration_seconds(meta: dict) -> Optional[float]:
    """Seconds between spawned_at and completed_at / abandoned_at.

    Returns ``None`` if we cannot parse the timestamps. Negative or absurd
    values are clamped out. An "absurd" upper bound is 24 hours. Anything
    larger is almost always a wall clock glitch from a paused laptop.
    """
    start = _parse_iso(meta.get("spawned_at"))
    end = _parse_iso(meta.get("completed_at") or meta.get("abandoned_at") or meta.get("failed_at"))
    if start is None or end is None:
        return None
    delta = (end - start).total_seconds()
    if delta < 0 or delta > 24 * 3600:
        return None
    return delta


def _match_template_for_agent(name: str, meta: dict, templates: list[dict]) -> Optional[dict]:
    """Best effort match of an agent to a template (built-in or custom).

    Two signals:
    1. Explicit ``meta['template_id']``, ``meta['template_name']``, or ``meta['template']``
       (matching ``id``, lowercased ``name``, or lowercased ``aliases``).
    2. Fallback: custom template names inside the agent name/prompt/task blob, or
       built-in template name/slug/alias prefix on the agent name (excluding chat rows).
    """
    if not templates:
        return None

    explicit_id = meta.get("template_id")
    explicit_name = meta.get("template_name")
    explicit_template = meta.get("template")
    if explicit_id:
        norm_id = str(explicit_id).strip().lower()
        for t in templates:
            tid = str(t.get("id") or "").strip()
            if tid == explicit_id or tid.lower() == norm_id:
                return t
    if explicit_name:
        norm = str(explicit_name).strip().lower()
        for t in templates:
            if (t.get("name") or "").strip().lower() == norm:
                return t
    if explicit_template:
        norm_t = str(explicit_template).strip().lower()
        if norm_t:
            # First pass: exact id or name/slug match
            for t in templates:
                tid_lower = str(t.get("id") or "").strip().lower()
                tname_lower = (t.get("name") or "").strip().lower()
                tslug = tname_lower.replace(" ", "-")
                if tid_lower in (norm_t, f"builtin-{norm_t}") or tname_lower == norm_t or tslug == norm_t:
                    return t
            # Second pass: alias match (e.g. "comprehensive" or "saa" -> Builder)
            for t in templates:
                aliases = [str(a).strip().lower() for a in (t.get("aliases") or []) if isinstance(a, str)]
                if norm_t in aliases:
                    return t

    prompt_blob = " ".join([
        name or "",
        meta.get("prompt") or "",
        meta.get("task") or "",
    ]).lower()
    if not prompt_blob:
        return None

    lower_name = (name or "").strip().lower()
    is_chat = str(meta.get("source") or "").strip().lower() == "chat"

    best: Optional[dict] = None
    best_len = 0
    for t in templates:
        tname = (t.get("name") or "").strip().lower()
        if not tname:
            continue
        is_custom = bool(t.get("_is_custom")) or str(t.get("source") or "").lower() == "custom"
        if is_custom:
            if tname in prompt_blob and len(tname) > best_len:
                best = t
                best_len = len(tname)
        elif not is_chat and lower_name:
            tokens = {tname, tname.replace(" ", "-")}
            for alias in (t.get("aliases") or []):
                if isinstance(alias, str) and alias.strip():
                    a_norm = alias.strip().lower()
                    tokens.add(a_norm)
                    tokens.add(a_norm.replace(" ", "-"))
            for tok in tokens:
                if not tok:
                    continue
                if (
                    lower_name == tok
                    or lower_name.startswith(f"{tok}-")
                    or lower_name.startswith(f"{tok}_")
                    or lower_name.startswith(f"{tok} ")
                ) and len(tok) > best_len:
                    best = t
                    best_len = len(tok)
    return best


def _cost_from_transcript(name: str) -> Optional[float]:
    """Read token usage from the resolved transcript and turn it into a
    rough dollar estimate. If the transcript cannot be found or parsed,
    return ``None`` and let callers fall back.
    """
    try:
        from routers.agents import _resolve_transcript_source  # local import to avoid cycles
    except Exception:
        return None

    try:
        path = _resolve_transcript_source(name)
    except Exception:
        return None
    if path is None or not path.exists() or path.stat().st_size == 0:
        return None

    # Prices (input / output) per 1M tokens. Rough numbers used across the app.
    # Haiku is cheapest, Sonnet middle, Opus most expensive.
    PRICES = {
        "haiku": (1.0, 5.0),
        "sonnet": (3.0, 15.0),
        "opus": (15.0, 75.0),
    }

    total_in = 0
    total_out = 0
    model_key = "sonnet"
    try:
        with path.open("r", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if not line or not line.startswith("{"):
                    continue
                try:
                    entry = json.loads(line)
                except json.JSONDecodeError:
                    continue
                msg = entry.get("message") or {}
                usage = msg.get("usage") or {}
                if not usage:
                    continue
                total_in += int(usage.get("input_tokens", 0) or 0)
                total_in += int(usage.get("cache_creation_input_tokens", 0) or 0)
                total_in += int(usage.get("cache_read_input_tokens", 0) or 0)
                total_out += int(usage.get("output_tokens", 0) or 0)
                model_name = (msg.get("model") or "").lower()
                if "haiku" in model_name:
                    model_key = "haiku"
                elif "opus" in model_key:
                    pass  # already opus
                elif "opus" in model_name:
                    model_key = "opus"
                elif "sonnet" in model_name and model_key != "opus":
                    model_key = "sonnet"
    except OSError:
        return None

    if total_in == 0 and total_out == 0:
        return None
    price_in, price_out = PRICES.get(model_key, PRICES["sonnet"])
    cost = (total_in / 1_000_000) * price_in + (total_out / 1_000_000) * price_out
    return round(cost, 4)


def _model_short(model: Optional[str]) -> str:
    if not model:
        return "sonnet"
    m = model.lower()
    if "haiku" in m:
        return "haiku"
    if "opus" in m:
        return "opus"
    if "sonnet" in m:
        return "sonnet"
    return m


# ---------- public API ----------

def _compute_runs_uncached() -> list[dict]:
    state = _load_agent_state()
    deleted = _load_deleted_agents()
    templates = _load_all_templates()

    rows: list[dict] = []
    for name, meta in state.items():
        if not isinstance(meta, dict):
            continue
        if name in deleted:
            continue
        classified = _classify_status(meta)
        duration = _duration_seconds(meta)
        budget_raw = meta.get("budget")
        try:
            budget_val = float(budget_raw) if budget_raw is not None else 0.0
        except (ValueError, TypeError):
            budget_val = 0.0
        template = _match_template_for_agent(name, meta, templates)
        cost = _cost_from_transcript(name)

        rows.append({
            "name": name,
            "status": classified,
            "raw_status": str(meta.get("status") or ""),
            "source": str(meta.get("source") or ""),
            "summary": str(meta.get("summary") or ""),
            "model": _model_short(meta.get("model")),
            "raw_model": meta.get("model") or "",
            "budget": budget_val,
            "cost": cost,
            "duration_sec": duration,
            "spawned_at": meta.get("spawned_at"),
            "template_id": template.get("id") if template else None,
            "template_name": template.get("name") if template else None,
        })

    rows.sort(key=lambda r: r.get("spawned_at") or "", reverse=True)
    return rows


def _get_cached_bundle() -> dict[str, Any]:
    key = _cache_key()
    with _CACHE_LOCK:
        cached = _ANALYSIS_CACHE.get(key)
        if cached is not None:
            _ANALYSIS_CACHE.move_to_end(key)
            return cached

    runs = _compute_runs_uncached()
    stats = _compute_template_stats_from_runs(runs)
    bundle = {"runs": runs, "stats": stats}

    with _CACHE_LOCK:
        _ANALYSIS_CACHE[key] = bundle
        _ANALYSIS_CACHE.move_to_end(key)
        while len(_ANALYSIS_CACHE) > _CACHE_MAX_ENTRIES:
            _ANALYSIS_CACHE.popitem(last=False)
    return bundle


def analyze_runs() -> list[dict]:
    """Return an analyzed row per agent.

    Shape::

        {
            "name": str,
            "status": "completed" | "failed" | "abandoned" | "running",
            "raw_status": str,              # unbucketed status, e.g. "completed_timeout"
            "source": str,                  # "api", "claude-code", "subagent", "chat", etc.
            "summary": str,                 # completion/failure summary, possibly empty
            "model": str,                   # short label (sonnet / haiku / opus)
            "raw_model": str,
            "budget": float,                # dollars, 0 if unknown
            "cost": float | None,           # estimated dollars consumed
            "duration_sec": float | None,
            "spawned_at": str | None,
            "template_id": str | None,
            "template_name": str | None,
        }

    Rows are sorted newest-first by spawn time.
    """
    return [dict(r) for r in _get_cached_bundle()["runs"]]


def _compute_template_stats_from_runs(runs: list[dict]) -> list[dict]:
    by_template: dict[str, dict] = {}
    for run in runs:
        tid = run.get("template_id")
        tname = run.get("template_name")
        if not tid or not tname:
            continue
        slot = by_template.setdefault(tid, {
            "template_id": tid,
            "template_name": tname,
            "runs": [],
        })
        slot["runs"].append(run)

    out: list[dict] = []
    for slot in by_template.values():
        t_runs = slot["runs"]
        total = len(t_runs)
        completed = sum(1 for r in t_runs if r["status"] == "completed")
        failed = sum(1 for r in t_runs if r["status"] == "failed")
        abandoned = sum(1 for r in t_runs if r["status"] == "abandoned")
        success_rate = completed / total if total else 0.0

        durations = [r["duration_sec"] for r in t_runs if r.get("duration_sec") is not None]
        median_duration = statistics.median(durations) if durations else None

        costs = [r["cost"] for r in t_runs if r.get("cost") is not None]
        median_cost = statistics.median(costs) if costs else None

        by_model: dict[str, dict] = {}
        for r in t_runs:
            mslot = by_model.setdefault(r["model"], {"count": 0, "completed": 0})
            mslot["count"] += 1
            if r["status"] == "completed":
                mslot["completed"] += 1
        for mslot in by_model.values():
            c = mslot["count"]
            mslot["success_rate"] = (mslot["completed"] / c) if c else 0.0

        best_model: Optional[str] = None
        best_rate = -1.0
        for m, mslot in by_model.items():
            # Only counts as "best" if it has at least 2 runs, so a single
            # lucky completion does not beat a well-tested model.
            if mslot["count"] < 2:
                continue
            if mslot["success_rate"] > best_rate:
                best_rate = mslot["success_rate"]
                best_model = m

        out.append({
            "template_id": slot["template_id"],
            "template_name": slot["template_name"],
            "spawn_count": total,
            "completed_count": completed,
            "failed_count": failed,
            "abandoned_count": abandoned,
            "success_rate": round(success_rate, 3),
            "median_duration_sec": median_duration,
            "median_cost": median_cost,
            "best_model": best_model,
            "by_model": by_model,
        })

    out.sort(key=lambda s: (-s["spawn_count"], s["template_name"]))
    return out


def template_stats() -> list[dict]:
    """Aggregate stats per template that has actually been used.

    Shape::

        {
            "template_id": str,
            "template_name": str,
            "spawn_count": int,
            "completed_count": int,
            "failed_count": int,
            "abandoned_count": int,
            "success_rate": float,           # 0.0 - 1.0
            "median_duration_sec": float | None,
            "median_cost": float | None,
            "best_model": str | None,        # short label (sonnet / haiku / opus)
            "by_model": {model: {count, completed, success_rate}},
        }
    """
    return copy.deepcopy(_get_cached_bundle()["stats"])


def recommendations() -> list[dict]:
    """Return a list of actionable recommendations.

    Each recommendation is a dict with keys:
    ``type``, ``severity`` (info|tip|warning), ``message``,
    and optionally ``related_template_id`` and ``suggested_value``.
    """
    runs = analyze_runs()
    stats = template_stats()
    out: list[dict] = []

    if not runs:
        return out

    # ---- 1. Underbudgeted completed runs ----
    # "Completed but burned >80% of budget" at least twice for the same template.
    under_by_template: dict[str, list[dict]] = {}
    for run in runs:
        if run["status"] != "completed":
            continue
        if not run.get("template_id") or run.get("cost") is None or not run.get("budget"):
            continue
        if run["budget"] <= 0:
            continue
        ratio = run["cost"] / run["budget"]
        if ratio > 0.8:
            under_by_template.setdefault(run["template_id"], []).append(run)
    for tid, hits in under_by_template.items():
        if len(hits) < 2:
            continue
        costs = [h["cost"] for h in hits]
        suggested = round(max(costs) * 1.5, 2)
        tname = hits[0].get("template_name") or "this template"
        out.append({
            "type": "underbudgeted",
            "severity": "warning",
            "message": (
                f"The \"{tname}\" template keeps hitting its budget cap. "
                f"Bump the default budget to ${suggested:.2f} so it stops running out of room."
            ),
            "related_template_id": tid,
            "suggested_value": suggested,
        })

    # ---- 2. Overbudgeted completed runs ----
    # "Completed using <30% of budget" consistently (at least 3 runs).
    over_by_template: dict[str, list[dict]] = {}
    for run in runs:
        if run["status"] != "completed":
            continue
        if not run.get("template_id") or run.get("cost") is None or not run.get("budget"):
            continue
        if run["budget"] <= 0:
            continue
        ratio = run["cost"] / run["budget"]
        if ratio < 0.3:
            over_by_template.setdefault(run["template_id"], []).append(run)
    for tid, hits in over_by_template.items():
        # Require every run for this template to qualify, so one pricey run
        # does not hide here.
        template_runs = [r for r in runs if r.get("template_id") == tid and r["status"] == "completed"]
        if len(template_runs) < 3 or len(hits) != len(template_runs):
            continue
        costs = [h["cost"] for h in hits]
        suggested = round(max(max(costs) * 1.5, 0.5), 2)
        tname = hits[0].get("template_name") or "this template"
        out.append({
            "type": "overbudgeted",
            "severity": "tip",
            "message": (
                f"The \"{tname}\" template rarely uses its full budget. "
                f"You can lower the default to ${suggested:.2f} and save tokens."
            ),
            "related_template_id": tid,
            "suggested_value": suggested,
        })

    # ---- 3. Wrong model ----
    # If template T has >=2 runs on two different models, and one model's
    # success rate is at least 30 points higher, recommend it.
    for s in stats:
        models = s.get("by_model") or {}
        eligible = {m: d for m, d in models.items() if d["count"] >= 2}
        if len(eligible) < 2:
            continue
        best = max(eligible.items(), key=lambda kv: kv[1]["success_rate"])
        worst = min(eligible.items(), key=lambda kv: kv[1]["success_rate"])
        if best[0] == worst[0]:
            continue
        if best[1]["success_rate"] - worst[1]["success_rate"] < 0.3:
            continue
        out.append({
            "type": "wrong_model",
            "severity": "tip",
            "message": (
                f"The \"{s['template_name']}\" template works far better on {best[0]} "
                f"({int(best[1]['success_rate'] * 100)}% success) than on {worst[0]} "
                f"({int(worst[1]['success_rate'] * 100)}% success). "
                f"Switch the default model to {best[0]}."
            ),
            "related_template_id": s["template_id"],
            "suggested_value": best[0],
        })

    # ---- 4. Slow template ----
    for s in stats:
        md = s.get("median_duration_sec")
        if md is None or md <= 300:  # 5 minutes
            continue
        minutes = round(md / 60, 1)
        out.append({
            "type": "slow_template",
            "severity": "tip",
            "message": (
                f"The \"{s['template_name']}\" template typically takes about "
                f"{minutes} minutes. Consider splitting it into smaller parallel "
                f"agents so it finishes faster."
            ),
            "related_template_id": s["template_id"],
            "suggested_value": None,
        })

    # ---- 5. Abandoned-fast pattern ----
    # Agents that abandoned within 60 seconds. Separate real prompt failures
    # (agent ran but gave up) from infrastructure errors (agent never ran,
    # e.g. API 500 errors). An agent with cost=None had no transcript, which
    # means it never got to execute.
    fast_abandons_prompt = []
    fast_abandons_infra = []
    for r in runs:
        if r["status"] != "abandoned":
            continue
        if r.get("duration_sec") is None or r["duration_sec"] > 60:
            continue
        if r.get("cost") is not None:
            fast_abandons_prompt.append(r)
        else:
            fast_abandons_infra.append(r)

    if fast_abandons_prompt:
        sample_names = ", ".join(r["name"] for r in fast_abandons_prompt[:3])
        more = f" (and {len(fast_abandons_prompt) - 3} more)" if len(fast_abandons_prompt) > 3 else ""
        out.append({
            "type": "abandoned_fast",
            "severity": "warning",
            "message": (
                f"{len(fast_abandons_prompt)} agents gave up in the first minute: "
                f"{sample_names}{more}. These are usually bad prompts. Open each one, "
                f"check the prompt, and fix whatever is confusing the agent."
            ),
            "related_template_id": None,
            "suggested_value": None,
        })

    if fast_abandons_infra:
        sample_names = ", ".join(r["name"] for r in fast_abandons_infra[:3])
        more = f" (and {len(fast_abandons_infra) - 3} more)" if len(fast_abandons_infra) > 3 else ""
        out.append({
            "type": "abandoned_infra",
            "severity": "info",
            "message": (
                f"{len(fast_abandons_infra)} agents registered but never ran: "
                f"{sample_names}{more}. This usually means the AI provider had an "
                f"outage or the parent session ended before the agent could start."
            ),
            "related_template_id": None,
            "suggested_value": None,
        })

    # ---- 6. High-success template highlights ----
    # Top 3 templates by success rate (need at least 2 runs to count).
    eligible_stats = [s for s in stats if s["spawn_count"] >= 2]
    eligible_stats.sort(key=lambda s: (-s["success_rate"], -s["spawn_count"]))
    for s in eligible_stats[:3]:
        if s["success_rate"] <= 0:
            continue
        out.append({
            "type": "high_success",
            "severity": "info",
            "message": (
                f"\"{s['template_name']}\" is one of your most reliable templates: "
                f"{int(s['success_rate'] * 100)}% success across {s['spawn_count']} runs."
            ),
            "related_template_id": s["template_id"],
            "suggested_value": None,
        })

    return out


# ---------- proven templates ----------

def _load_proven_templates() -> list[dict]:
    import services.agent_patterns as _self
    data = _load_json(_self.PROVEN_TEMPLATES_PATH, [])
    return data if isinstance(data, list) else []


def _save_proven_templates(templates: list[dict]) -> None:
    import services.agent_patterns as _self
    path: Path = _self.PROVEN_TEMPLATES_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    from services.atomic_io import atomic_write_json
    atomic_write_json(path, templates)


def proven_templates() -> list[dict]:
    """Return all proven (high-confidence) templates.

    Shape per item::

        {
            "template_name": str,
            "template_id": str,
            "model": str,
            "budget": float,
            "success_rate": float,
            "spawn_count": int,
            "promoted_at": str,   # ISO timestamp
        }
    """
    return _load_proven_templates()


def promote_template(template_name: str) -> dict | None:
    """Promote a template to proven status based on its stats.

    If the template has a good track record (>= 2 runs, >= 75% success),
    save its winning configuration. Returns the promoted entry, or None
    if the template was not found or did not qualify.
    """
    stats = template_stats()
    match = None
    for s in stats:
        if s["template_name"].lower() == template_name.lower():
            match = s
            break

    if not match:
        return None

    # Threshold: at least 2 runs and >= 75% success
    if match["spawn_count"] < 2 or match["success_rate"] < 0.75:
        return None

    templates = _load_all_templates()
    tmpl_config = None
    for t in templates:
        if t.get("id") == match["template_id"]:
            tmpl_config = t
            break

    entry = {
        "template_name": match["template_name"],
        "template_id": match["template_id"],
        "model": match.get("best_model") or (tmpl_config.get("model") if tmpl_config else "sonnet"),
        "budget": tmpl_config.get("budget", 2.0) if tmpl_config else 2.0,
        "success_rate": match["success_rate"],
        "spawn_count": match["spawn_count"],
        "promoted_at": datetime.now().isoformat(),
    }

    existing = _load_proven_templates()
    # Replace if already proven
    existing = [e for e in existing if e.get("template_id") != match["template_id"]]
    existing.append(entry)
    _save_proven_templates(existing)

    return entry


def suggested_adjustments() -> list[dict]:
    """Generate suggested adjustments for templates that fail repeatedly.

    When a template has 3+ consecutive failures (most recent runs),
    suggest changes: different model, higher budget, or prompt review.

    Shape per item::

        {
            "template_name": str,
            "template_id": str,
            "consecutive_failures": int,
            "suggestions": [
                {"type": "switch_model", "value": str, "reason": str},
                {"type": "increase_budget", "value": float, "reason": str},
                {"type": "review_prompt", "reason": str},
            ],
        }
    """
    runs = analyze_runs()
    stats = template_stats()
    out: list[dict] = []

    for s in stats:
        tid = s["template_id"]
        # Get runs for this template, sorted newest first
        template_runs = [
            r for r in runs
            if r.get("template_id") == tid
        ]
        # template_runs is already newest-first from analyze_runs()
        consecutive_fails = 0
        for r in template_runs:
            if r["status"] in ("failed", "abandoned"):
                consecutive_fails += 1
            else:
                break

        if consecutive_fails < 3:
            continue

        suggestions: list[dict] = []

        # 1. Suggest a different model if the current one keeps failing
        by_model = s.get("by_model") or {}
        current_model = template_runs[0].get("model", "sonnet") if template_runs else "sonnet"
        for m, mdata in by_model.items():
            if m != current_model and mdata.get("success_rate", 0) > 0.5:
                suggestions.append({
                    "type": "switch_model",
                    "value": m,
                    "reason": f"{m} has a {int(mdata['success_rate'] * 100)}% success rate for this template.",
                })
                break

        # 2. Suggest a higher budget if runs are hitting the cap
        budget_runs = [r for r in template_runs if r.get("cost") is not None and r.get("budget") and r["budget"] > 0]
        if budget_runs:
            avg_usage = sum(r["cost"] / r["budget"] for r in budget_runs) / len(budget_runs)
            if avg_usage > 0.8:
                max_cost = max(r["cost"] for r in budget_runs)
                suggested_budget = round(max_cost * 2, 2)
                suggestions.append({
                    "type": "increase_budget",
                    "value": suggested_budget,
                    "reason": f"Recent runs used over 80% of the budget on average. Try ${suggested_budget:.2f}.",
                })

        # 3. Always suggest prompt review for 3+ consecutive failures
        suggestions.append({
            "type": "review_prompt",
            "reason": f"{consecutive_fails} failures in a row. The prompt may need to be clearer or simpler.",
        })

        out.append({
            "template_name": s["template_name"],
            "template_id": tid,
            "consecutive_failures": consecutive_fails,
            "suggestions": suggestions,
        })

    return out
