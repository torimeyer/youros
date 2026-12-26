"""Export endpoints.

Download tasks, timeline activity, and labels as plain-text files
(markdown or CSV) so they can live outside myOS.

This is intentionally separate from /api/shares. Shares produce a link
that points back into myOS. Export produces a file that the browser
downloads to disk and can be opened or sent anywhere.

Endpoints:
- GET /api/export/tasks?format={markdown|csv}&status={open|closed|all}
- GET /api/export/timeline?format={markdown}&days={N}
- GET /api/export/labels?format={csv|markdown}
"""

from __future__ import annotations

import csv
import io
import logging
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import Response

from services.labels_store import labels_store
from services.ostk import ostk, OstkError
from services.task_labels_store import task_labels_store

logger = logging.getLogger(__name__)

router = APIRouter(tags=["export"])


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

ALLOWED_TASK_FORMATS = {"markdown", "csv"}
ALLOWED_TIMELINE_FORMATS = {"markdown"}
ALLOWED_LABEL_FORMATS = {"markdown", "csv"}
ALLOWED_USAGE_FORMATS = {"markdown", "csv"}
ALLOWED_TASK_STATUS = {"open", "closed", "all"}
ALLOWED_USAGE_PERIODS = {"today", "week", "month", "all"}
ALLOWED_USAGE_SCOPES = {"all", "youros"}


def _today_stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def _label_name_lookup() -> dict[str, str]:
    """Map label id to display name for use in exports."""
    return {l.get("id", ""): l.get("name", "") for l in labels_store.list_labels()}


def _build_tasks_markdown(tasks: list[dict], status: str) -> str:
    """Render the tasks list as a checkbox markdown document."""
    label_names = _label_name_lookup()
    lines: list[str] = []
    title = {
        "open": "Open tasks",
        "closed": "Closed tasks",
        "all": "All tasks",
    }.get(status, "Tasks")

    lines.append(f"# {title}")
    lines.append("")
    lines.append(f"Exported {_today_stamp()} from myOS")
    lines.append("")

    if not tasks:
        lines.append("_No tasks to export._")
        lines.append("")
        return "\n".join(lines)

    for t in tasks:
        is_closed = (t.get("status") or "").lower() == "closed"
        box = "[x]" if is_closed else "[ ]"
        task_id = t.get("id", "")
        title_text = t.get("title", "") or ""
        priority = t.get("priority", "") or ""

        header = f"- {box} **{task_id}** {title_text}"
        if priority:
            header += f" _({priority})_"
        lines.append(header)

        description = (t.get("description") or "").strip()
        if description:
            for desc_line in description.splitlines():
                lines.append(f"    {desc_line}")

        label_ids = task_labels_store.get_labels_for_task(task_id)
        if label_ids:
            names = [label_names.get(lid, lid) for lid in label_ids if label_names.get(lid, lid)]
            if names:
                lines.append(f"    Labels: {', '.join(names)}")

        created = t.get("created_at") or ""
        if created:
            lines.append(f"    Created: {created}")
        lines.append("")

    return "\n".join(lines)


def _build_tasks_csv(tasks: list[dict]) -> str:
    """Render the tasks list as CSV with the agreed columns."""
    label_names = _label_name_lookup()
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow([
        "id",
        "title",
        "priority",
        "status",
        "description",
        "created_at",
        "labels",
    ])
    for t in tasks:
        task_id = t.get("id", "") or ""
        label_ids = task_labels_store.get_labels_for_task(task_id)
        names = [label_names.get(lid, lid) for lid in label_ids if label_names.get(lid, lid)]
        writer.writerow([
            task_id,
            t.get("title", "") or "",
            t.get("priority", "") or "",
            t.get("status", "") or "",
            (t.get("description") or "").replace("\n", " ").strip(),
            t.get("created_at", "") or "",
            "; ".join(names),
        ])
    return buf.getvalue()


def _build_timeline_markdown(events: list[dict], days: int) -> str:
    """Render activity events as a plain-text markdown report."""
    lines: list[str] = []
    lines.append(f"# Activity timeline (last {days} day{'s' if days != 1 else ''})")
    lines.append("")
    lines.append(f"Exported {_today_stamp()} from myOS")
    lines.append("")

    if not events:
        lines.append("_No activity in this period._")
        lines.append("")
        return "\n".join(lines)

    for ev in events:
        ts = ev.get("timestamp", "") or ""
        event_type = ev.get("event", "") or ""
        detail = ev.get("detail", "") or ""
        line = f"- `{ts}` **{event_type}**"
        if detail:
            line += f" {detail}"
        lines.append(line)
    lines.append("")
    return "\n".join(lines)


def _filter_events_by_days(events: list[dict], days: int) -> list[dict]:
    """Keep only events whose timestamp is within the last `days` days."""
    if days <= 0:
        return []
    cutoff_seconds = days * 24 * 60 * 60
    now = datetime.now(timezone.utc)
    keep: list[dict] = []
    for ev in events:
        ts = ev.get("timestamp", "")
        if not ts:
            continue
        try:
            event_dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        except ValueError:
            continue
        if event_dt.tzinfo is None:
            event_dt = event_dt.replace(tzinfo=timezone.utc)
        delta = (now - event_dt).total_seconds()
        if 0 <= delta <= cutoff_seconds:
            keep.append(ev)
    return keep


def _count_tasks_per_label() -> dict[str, int]:
    counts: dict[str, int] = {}
    for label_ids in task_labels_store.get_all_assignments().values():
        for lid in label_ids:
            counts[lid] = counts.get(lid, 0) + 1
    return counts


def _build_labels_markdown(labels: list[dict], counts: dict[str, int]) -> str:
    lines: list[str] = []
    lines.append("# Labels")
    lines.append("")
    lines.append(f"Exported {_today_stamp()} from myOS")
    lines.append("")
    if not labels:
        lines.append("_No labels yet._")
        lines.append("")
        return "\n".join(lines)
    for label in labels:
        name = label.get("name", "") or ""
        lid = label.get("id", "") or ""
        color = label.get("color", "") or ""
        count = counts.get(lid, 0)
        lines.append(f"- **{name}** ({count} task{'s' if count != 1 else ''}) `{color}`")
    lines.append("")
    return "\n".join(lines)


def _build_labels_csv(labels: list[dict], counts: dict[str, int]) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["id", "name", "color", "task_count"])
    for label in labels:
        lid = label.get("id", "") or ""
        writer.writerow([
            lid,
            label.get("name", "") or "",
            label.get("color", "") or "",
            counts.get(lid, 0),
        ])
    return buf.getvalue()


def _attachment_response(
    body: str,
    filename: str,
    media_type: str,
    extra_headers: Optional[dict[str, str]] = None,
) -> Response:
    headers = {
        "Content-Disposition": f'attachment; filename="{filename}"',
    }
    if extra_headers:
        headers.update(extra_headers)
    return Response(
        content=body,
        media_type=media_type,
        headers=headers,
    )


def _infer_usage_entry_provider(entry: dict) -> str:
    if entry.get("provider"):
        return str(entry["provider"])
    runtime = str(entry.get("runtime") or "").lower()
    if runtime in ("antigravity", "gemini_cli"):
        return "gemini"
    if runtime == "codex_cli":
        return "codex"
    if runtime == "claude_cli":
        return "claude"
    model = str(entry.get("model") or "").lower()
    if model.startswith(("antigravity", "gemini")) or model == "google-plan":
        return "gemini"
    if model.startswith(("codex", "gpt-", "o1", "o3", "o4")) or model == "chatgpt-plan":
        return "codex"
    if model.startswith("claude"):
        return "claude"
    return "other"


def _filter_usage_entries(
    entries: list[dict],
    *,
    scope: str,
    provider: str,
    entry_type: str,
    project: str,
    search: str,
) -> list[dict]:
    needle = search.strip().lower()
    out: list[dict] = []
    for entry in entries:
        if scope == "youros" and entry.get("origin") == "external":
            continue
        prov = _infer_usage_entry_provider(entry)
        if provider and provider != "all" and prov != provider:
            continue
        is_agent = entry.get("event") == "agent.spawned" or bool(entry.get("agent_name"))
        if entry_type == "agents" and not is_agent:
            continue
        if entry_type == "chat" and is_agent:
            continue
        proj_id = str(entry.get("project_id") or "unattributed")
        if project and project != "all" and proj_id != project:
            continue
        if needle:
            haystack = " ".join(
                [
                    str(entry.get("name") or ""),
                    str(entry.get("agent_name") or ""),
                    str(entry.get("model") or ""),
                    str(entry.get("project_label") or ""),
                    proj_id,
                    str(entry.get("runtime") or ""),
                    prov,
                ]
            ).lower()
            if needle not in haystack:
                continue
        out.append(entry)
    return out


def _entry_total_tokens(entry: dict) -> int:
    if entry.get("total_tokens") is not None:
        return int(entry["total_tokens"] or 0)
    return (
        int(entry.get("input_tokens", 0) or 0)
        + int(entry.get("cache_creation_input_tokens", 0) or 0)
        + int(entry.get("cache_read_input_tokens", 0) or 0)
        + int(entry.get("output_tokens", 0) or 0)
    )


def _build_usage_csv(
    entries: list[dict],
    *,
    period: str,
    scope: str,
    ledger_revision: int,
    pricing_version: str,
) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(
        [
            "timestamp",
            "name",
            "event_type",
            "provider",
            "runtime",
            "origin",
            "model",
            "project_id",
            "project_label",
            "billing_method",
            "pricing_status",
            "requests",
            "new_input_tokens",
            "cache_creation_input_tokens",
            "cache_read_input_tokens",
            "output_tokens",
            "reasoning_tokens",
            "total_tokens",
            "breakdown_available",
            "period",
            "scope",
            "ledger_revision",
            "pricing_version",
        ]
    )
    for e in entries:
        is_agent = e.get("event") == "agent.spawned" or bool(e.get("agent_name"))
        writer.writerow(
            [
                e.get("timestamp") or "",
                e.get("name") or "",
                "agent" if is_agent else "chat",
                _infer_usage_entry_provider(e),
                e.get("runtime") or "",
                e.get("origin") or "youros",
                e.get("model") or "",
                e.get("project_id") or "unattributed",
                e.get("project_label") or "Unattributed",
                e.get("billing_method") or "unknown",
                e.get("pricing_status") or "unpriced",
                int(e.get("message_count", 1) or 1),
                int(e.get("input_tokens", 0) or 0),
                int(e.get("cache_creation_input_tokens", 0) or 0),
                int(e.get("cache_read_input_tokens", 0) or 0),
                int(e.get("output_tokens", 0) or 0),
                int(e.get("reasoning_tokens", 0) or 0),
                _entry_total_tokens(e),
                "true" if e.get("breakdown_available", True) else "false",
                period,
                scope,
                ledger_revision,
                pricing_version,
            ]
        )
    return buf.getvalue()


def _build_usage_markdown(
    entries: list[dict],
    costs_data: dict,
    *,
    period: str,
    scope: str,
    ledger_revision: int,
    pricing_version: str,
    as_of_revision: Optional[int],
    provider: str = "all",
    entry_type: str = "all",
    project: str = "all",
    search: str = "",
) -> str:
    period_labels = {
        "today": "Today (local midnight through now)",
        "week": "Last 7 days (local calendar)",
        "month": "Last 30 days (local calendar)",
        "all": "All time",
    }
    scope_labels = {
        "all": "All local usage",
        "youros": "yourOS only",
    }
    active_filters: list[str] = []
    if provider and provider != "all":
        active_filters.append(f"provider={provider}")
    if entry_type and entry_type != "all":
        active_filters.append(f"type={entry_type}")
    if project and project != "all":
        active_filters.append(f"project={project}")
    if search.strip():
        active_filters.append(f'search="{search.strip()}"')
    filter_summary = ", ".join(active_filters) if active_filters else "none (all rows in period and scope)"

    bd = costs_data.get("billing_breakdown") or {}
    ce = costs_data.get("cost_estimates") or {}
    total_tokens = sum(_entry_total_tokens(e) for e in entries)

    lines: list[str] = [
        "# AI Usage Report",
        "",
        f"Exported {_today_stamp()} from yourOS",
        f"- Time range: {period_labels.get(period, period)}",
        f"- Scope: {scope_labels.get(scope, scope)}",
        f"- Row filters: {filter_summary}",
        f"- Ledger revision: `{ledger_revision}`"
        + (
            f" (requested snapshot `{as_of_revision}`)"
            if as_of_revision is not None and as_of_revision != ledger_revision
            else ""
        ),
        f"- Pricing version: `{pricing_version}`",
        f"- Exported entries (filtered rows): {len(entries)} ({total_tokens:,} total tokens)",
        "",
        "## Billing definitions and full-period breakdown",
        "Billing totals below cover the entire selected period and scope (unfiltered), before applying row filters.",
        f"- **Included in subscription**: {bd.get('subscription_pct', 0.0)}% ({int(bd.get('subscription_tokens', 0)):,} tokens across {int(bd.get('subscription_requests', 0)):,} requests). Usage authenticated through a flat-rate subscription plan.",
        f"- **Metered API usage**: {bd.get('metered_api_pct', 0.0)}% ({int(bd.get('metered_api_tokens', 0)):,} tokens across {int(bd.get('metered_api_requests', 0)):,} requests). Usage authenticated with a direct paid API key.",
        f"- **Unknown billing method**: {bd.get('unknown_pct', 0.0)}% ({int(bd.get('unknown_tokens', 0)):,} tokens across {int(bd.get('unknown_requests', 0)):,} requests). Historical records without positive authentication evidence.",
        f"- **Estimated API charges**: ${float(ce.get('estimated_api_charges_usd', 0.0)):.4f} (priced metered requests: {int(ce.get('priced_metered_requests', 0))}, unpriced metered requests: {int(ce.get('unpriced_metered_requests', 0))}).",
        f"- **Subscription API equivalent**: ${float(ce.get('subscription_api_equivalent_usd', 0.0)):.4f} (estimated metered equivalent for priced subscription turns, not actual money billed or saved).",
        "",
        "## Sessions and agent runs",
        "",
    ]

    if not entries:
        lines.append("_No usage entries matched the selected filters._")
        lines.append("")
        return "\n".join(lines)

    for e in entries:
        prov = _infer_usage_entry_provider(e)
        tot = _entry_total_tokens(e)
        proj = e.get("project_label") or "Unattributed"
        b_method = e.get("billing_method") or "unknown"
        ts = e.get("timestamp") or ""
        name = e.get("name") or "Chat"
        model = e.get("model") or "unknown"
        lines.append(
            f"- `{ts}` **{name}** ({prov}, `{model}`, project: {proj}, billing: {b_method}): {tot:,} tokens"
        )
    lines.append("")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------

@router.get("/export/tasks")
async def export_tasks(
    format: str = Query(default="markdown"),
    status: str = Query(default="open"),
):
    """Download tasks as a markdown or CSV file."""
    if format not in ALLOWED_TASK_FORMATS:
        raise HTTPException(
            status_code=400,
            detail="format must be 'markdown' or 'csv'",
        )
    if status not in ALLOWED_TASK_STATUS:
        raise HTTPException(
            status_code=400,
            detail="status must be 'open', 'closed', or 'all'",
        )

    try:
        all_tasks = await ostk.list_tasks()
    except OstkError as e:
        logger.warning("Could not load tasks for export: %s", e)
        all_tasks = []

    if status == "all":
        tasks = all_tasks
    else:
        tasks = [t for t in all_tasks if (t.get("status") or "").lower() == status]

    stamp = _today_stamp()
    if format == "markdown":
        body = _build_tasks_markdown(tasks, status)
        filename = f"tasks-{status}-{stamp}.md"
        return _attachment_response(body, filename, "text/markdown; charset=utf-8")

    body = _build_tasks_csv(tasks)
    filename = f"tasks-{status}-{stamp}.csv"
    return _attachment_response(body, filename, "text/csv; charset=utf-8")


@router.get("/export/timeline")
async def export_timeline(
    format: str = Query(default="markdown"),
    days: int = Query(default=7, ge=1, le=365),
):
    """Download the activity timeline as a markdown report."""
    if format not in ALLOWED_TIMELINE_FORMATS:
        raise HTTPException(
            status_code=400,
            detail="format must be 'markdown'",
        )

    try:
        raw_events = await ostk.get_history(last=500)
    except OstkError as e:
        logger.warning("Could not load timeline for export: %s", e)
        raw_events = []

    events = _filter_events_by_days(raw_events, days)
    # newest first
    events.sort(key=lambda e: e.get("timestamp", ""), reverse=True)

    body = _build_timeline_markdown(events, days)
    filename = f"timeline-{days}d-{_today_stamp()}.md"
    return _attachment_response(body, filename, "text/markdown; charset=utf-8")


@router.get("/export/labels")
async def export_labels(format: str = Query(default="markdown")):
    """Download all labels with their task counts."""
    if format not in ALLOWED_LABEL_FORMATS:
        raise HTTPException(
            status_code=400,
            detail="format must be 'markdown' or 'csv'",
        )

    labels = labels_store.list_labels()
    counts = _count_tasks_per_label()

    stamp = _today_stamp()
    if format == "markdown":
        body = _build_labels_markdown(labels, counts)
        filename = f"labels-{stamp}.md"
        return _attachment_response(body, filename, "text/markdown; charset=utf-8")

    body = _build_labels_csv(labels, counts)
    filename = f"labels-{stamp}.csv"
    return _attachment_response(body, filename, "text/csv; charset=utf-8")


@router.get("/export/usage")
async def export_usage(
    format: str = Query(default="csv"),
    period: str = Query(default="all"),
    scope: str = Query(default="all"),
    provider: str = Query(default="all"),
    type: str = Query(default="all"),
    project: str = Query(default="all"),
    search: str = Query(default=""),
    as_of_revision: Optional[int] = Query(default=None),
):
    """Download filtered normalized usage entries as CSV or Markdown stamped with ledger_revision."""
    import asyncio
    from routers.costs import _get_costs_cached
    from services.usage_pricing import PRICING_VERSION

    if format not in ALLOWED_USAGE_FORMATS:
        raise HTTPException(
            status_code=400,
            detail="format must be 'markdown' or 'csv'",
        )
    norm_period = period if period in ALLOWED_USAGE_PERIODS else "all"
    norm_scope = scope if scope in ALLOWED_USAGE_SCOPES else "all"

    costs_data = await asyncio.to_thread(_get_costs_cached, norm_period, scope=norm_scope)
    rev = int(costs_data.get("ledger_revision") or 0)
    pricing_ver = str(costs_data.get("pricing_version") or PRICING_VERSION)

    raw_entries = list(costs_data.get("agents") or [])
    filtered = _filter_usage_entries(
        raw_entries,
        scope=norm_scope,
        provider=provider,
        entry_type=type,
        project=project,
        search=search,
    )
    filtered.sort(key=lambda e: str(e.get("timestamp") or ""), reverse=True)

    extra_headers = {
        "X-Ledger-Revision": str(rev),
        "X-Pricing-Version": pricing_ver,
    }
    stamp = _today_stamp()
    if format == "markdown":
        body = _build_usage_markdown(
            filtered,
            costs_data,
            period=norm_period,
            scope=norm_scope,
            ledger_revision=rev,
            pricing_version=pricing_ver,
            as_of_revision=as_of_revision,
            provider=provider,
            entry_type=type,
            project=project,
            search=search,
        )
        filename = f"usage-{norm_period}-{norm_scope}-rev{rev}-{stamp}.md"
        return _attachment_response(
            body,
            filename,
            "text/markdown; charset=utf-8",
            extra_headers=extra_headers,
        )

    body = _build_usage_csv(
        filtered,
        period=norm_period,
        scope=norm_scope,
        ledger_revision=rev,
        pricing_version=pricing_ver,
    )
    filename = f"usage-{norm_period}-{norm_scope}-rev{rev}-{stamp}.csv"
    return _attachment_response(
        body,
        filename,
        "text/csv; charset=utf-8",
        extra_headers=extra_headers,
    )
