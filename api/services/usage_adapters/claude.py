"""Claude Code local transcript usage and quota-cooldown adapter.

Scans both top-level ``~/.claude/projects/*/*.jsonl`` and nested subagent
``~/.claude/projects/*/*/subagents/*.jsonl`` files from a byte offset, stopping
at the final complete ``\\n`` so partial trailing lines are safely retried on
the next pass.

Deduplicates repeated ``message.id`` rows across multi-block streaming turns
and forked sessions using monotonic per-field ``MAX()`` reconciliation, derives
project attribution from the JSON ``cwd`` field (stripping ``/.claude/worktrees/``
back to parent repository), tracks positive ``api-request-route`` credential
evidence per session file, and records ``quotaLimits`` rejection cooldowns.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from services.usage_adapters.models import (
    NormalizedUsageEvent,
    ParseBatchResult,
    QuotaSnapshotRecord,
    parse_timestamp_utc,
)
from services.usage_adapters.projects import resolve_project_from_cwd
from services.usage_pricing import PRICING_VERSION, calculate_token_cost_usd


def discover_claude_transcript_files(projects_dir: Path) -> list[tuple[Path, bool]]:
    """Return ``(jsonl_path, is_top_level)`` across top-level and nested subagent logs."""
    if not projects_dir.is_dir():
        return []
    found: list[tuple[Path, bool]] = []
    try:
        for proj in sorted(projects_dir.iterdir()):
            if not proj.is_dir():
                continue
            for top_jsonl in sorted(proj.glob("*.jsonl")):
                found.append((top_jsonl, True))
            for sub_jsonl in sorted(proj.glob("*/subagents/*.jsonl")):
                found.append((sub_jsonl, False))
    except OSError:
        pass
    return found


def _resolve_claude_credential(cred_raw: Optional[str]) -> tuple[str, str]:
    cred = (cred_raw or "").strip().lower()
    if cred in ("login", "oauth", "subscription", "claude.ai", "max", "pro", "team"):
        return ("subscription", f"transcript_credential:{cred}")
    if cred in ("api_key", "apikey", "api", "console", "metered"):
        return ("metered_api", f"transcript_credential:{cred}")
    return ("unknown", "unverified_historical_transcript")


def parse_claude_transcript_batch(
    path: Path,
    offset: int = 0,
    state: Optional[dict[str, Any]] = None,
    *,
    account_key: str = "default",
    known_youros_sessions: Optional[set[str]] = None,
    registered_projects: Optional[dict[str, tuple[str, str]]] = None,
) -> ParseBatchResult:
    """Parse complete JSONL lines from ``path`` starting at ``offset``."""
    cur_state = dict(state or {})
    if not path.exists():
        return ParseBatchResult(next_offset=0, state=cur_state)

    try:
        st = path.stat()
        with open(path, "rb") as fh:
            fh.seek(offset)
            chunk = fh.read()
    except OSError:
        return ParseBatchResult(next_offset=offset, state=cur_state)

    if not chunk:
        return ParseBatchResult(next_offset=offset, state=cur_state)

    last_nl = chunk.rfind(b"\n")
    if last_nl == -1:
        # Incomplete first/trailing line with no newline yet: do not advance offset.
        return ParseBatchResult(next_offset=offset, state=cur_state)

    complete_bytes = chunk[: last_nl + 1]
    next_offset = offset + len(complete_bytes)

    file_cred: Optional[str] = cur_state.get("file_credential")
    file_cwd: Optional[str] = cur_state.get("file_cwd")
    file_session_id: Optional[str] = cur_state.get("file_session_id")
    line_seq = int(cur_state.get("line_seq", 0) or 0)

    is_subagent = path.parent.name == "subagents"
    parent_session_id = path.parent.parent.name if is_subagent else None

    # Deduplicate repeated message.id lines within this batch using per-field MAX()
    by_event_id: dict[str, dict[str, Any]] = {}
    quotas: list[QuotaSnapshotRecord] = []
    diagnostics: list[str] = []

    for raw_line in complete_bytes.decode("utf-8", errors="replace").splitlines():
        line_seq += 1
        stripped = raw_line.strip()
        if not stripped:
            continue
        try:
            d = json.loads(stripped)
        except (ValueError, json.JSONDecodeError):
            continue
        if not isinstance(d, dict):
            continue

        # Capture session-level credential route evidence (e.g. type="api-request-route", credential="login")
        if isinstance(d.get("credential"), str) and d["credential"].strip():
            file_cred = d["credential"].strip()
        if isinstance(d.get("cwd"), str) and d["cwd"].strip():
            file_cwd = d["cwd"].strip()
        if isinstance(d.get("sessionId"), str) and d["sessionId"].strip():
            file_session_id = d["sessionId"].strip()

        ts_raw = d.get("timestamp") or d.get("ts") or ""
        ts_iso, ts_epoch, local_date = parse_timestamp_utc(ts_raw)
        obs_epoch = ts_epoch if ts_epoch is not None else float(st.st_mtime)

        # Extract quotaLimits rejection cooldowns (Claude transcripts never emit % used on normal turns)
        ql = d.get("quotaLimits")
        if isinstance(ql, dict) and str(ql.get("status") or "").lower() == "rejected":
            w_type = str(ql.get("rateLimitType") or "").strip()
            if w_type in ("five_hour", "seven_day"):
                resets_at: Optional[int] = None
                if ql.get("resetsAt") is not None:
                    try:
                        resets_at = int(float(ql["resetsAt"]))
                    except (TypeError, ValueError):
                        resets_at = None
                quotas.append(
                    QuotaSnapshotRecord(
                        provider="claude",
                        account_key=account_key,
                        window_key=w_type,
                        status="cooldown_rejected",
                        observed_at_epoch=obs_epoch,
                        used_percent=None,
                        resets_at_epoch=resets_at,
                        plan_tier=None,
                        source_path=str(path),
                    )
                )

        msg = d.get("message")
        if not isinstance(msg, dict):
            continue
        usage = msg.get("usage")
        if not isinstance(usage, dict):
            continue

        def _int(val: Any) -> int:
            try:
                return max(0, int(val or 0))
            except (TypeError, ValueError):
                return 0

        new_in = _int(usage.get("input_tokens"))
        out_tok = _int(usage.get("output_tokens"))
        cache_read = _int(usage.get("cache_read_input_tokens"))

        cc_dict = usage.get("cache_creation") if isinstance(usage.get("cache_creation"), dict) else {}
        cc_1h = _int(cc_dict.get("ephemeral_1h_input_tokens"))
        cc_5m = _int(cc_dict.get("ephemeral_5m_input_tokens"))
        cc_total = _int(usage.get("cache_creation_input_tokens"))
        if cc_1h == 0 and cc_5m == 0 and cc_total > 0:
            cc_5m = cc_total
        elif cc_total > (cc_1h + cc_5m):
            cc_5m += cc_total - (cc_1h + cc_5m)

        details = usage.get("output_tokens_details") if isinstance(usage.get("output_tokens_details"), dict) else {}
        thinking_tok = _int(details.get("thinking_tokens"))

        # Count tool_use content blocks on this line
        tool_blocks = 0
        content_list = msg.get("content")
        if isinstance(content_list, list):
            tool_blocks = sum(
                1 for item in content_list if isinstance(item, dict) and item.get("type") == "tool_use"
            )

        if new_in == 0 and out_tok == 0 and cache_read == 0 and cc_1h == 0 and cc_5m == 0:
            continue

        msg_id = str(msg.get("id") or "").strip()
        if msg_id:
            event_id = f"claude:{msg_id}"
        else:
            fallback_sig = f"{path}:{line_seq}:{ts_iso}:{new_in}:{out_tok}:{cache_read}"
            event_id = f"claude_noid:{hashlib.sha1(fallback_sig.encode('utf-8')).hexdigest()[:16]}"

        eff_cred = d.get("credential") if isinstance(d.get("credential"), str) else file_cred
        eff_cwd = (d.get("cwd") if isinstance(d.get("cwd"), str) else None) or file_cwd
        eff_sess = (
            (d.get("sessionId") if isinstance(d.get("sessionId"), str) else None)
            or file_session_id
            or (path.stem if not is_subagent else parent_session_id)
        )
        model = str(msg.get("model") or "claude-code").strip() or "claude-code"

        existing = by_event_id.get(event_id)
        if existing is None:
            by_event_id[event_id] = {
                "event_id": event_id,
                "msg_id": msg_id or None,
                "model": model,
                "ts_iso": ts_iso,
                "ts_epoch": ts_epoch,
                "local_date": local_date,
                "cred": eff_cred,
                "cwd": eff_cwd,
                "session_id": eff_sess,
                "new_in": new_in,
                "cache_read": cache_read,
                "cc_5m": cc_5m,
                "cc_1h": cc_1h,
                "out_tok": out_tok,
                "thinking_tok": thinking_tok,
                "tool_calls": tool_blocks,
                "decreased": False,
            }
        else:
            # Check whether any previously positive field unexpectedly decreased
            for field_key, incoming_val in (
                ("new_in", new_in),
                ("cache_read", cache_read),
                ("cc_5m", cc_5m),
                ("cc_1h", cc_1h),
                ("out_tok", out_tok),
            ):
                prev_val = existing[field_key]
                if prev_val > 0 and incoming_val > 0 and incoming_val < prev_val:
                    existing["decreased"] = True
                    diagnostics.append(f"non_monotonic_revision:{event_id}:{field_key}:{prev_val}->{incoming_val}")
                existing[field_key] = max(prev_val, incoming_val)
            existing["thinking_tok"] = max(existing["thinking_tok"], thinking_tok)
            existing["tool_calls"] += tool_blocks
            if not existing["cred"] and eff_cred:
                existing["cred"] = eff_cred
            if not existing["cwd"] and eff_cwd:
                existing["cwd"] = eff_cwd
            if not existing["ts_iso"] and ts_iso:
                existing["ts_iso"] = ts_iso
                existing["ts_epoch"] = ts_epoch
                existing["local_date"] = local_date

    known_sessions = known_youros_sessions or set()
    events: list[NormalizedUsageEvent] = []
    for rec in by_event_id.values():
        billing_method, auth_evidence = _resolve_claude_credential(rec["cred"])
        proj_id, proj_label, _ = resolve_project_from_cwd(rec["cwd"], registered_projects)

        total_in = rec["new_in"] + rec["cc_5m"] + rec["cc_1h"] + rec["cache_read"]
        total_tok = total_in + rec["out_tok"]

        as_of_date = None
        if rec["ts_epoch"] is not None:
            as_of_date = datetime.fromtimestamp(rec["ts_epoch"], tz=timezone.utc).date()

        # Note: in Anthropic API usage, output_tokens already includes thinking_tokens when present.
        est_cost = calculate_token_cost_usd(
            rec["model"],
            new_input_tokens=rec["new_in"],
            output_tokens=rec["out_tok"],
            cache_write_5m_tokens=rec["cc_5m"],
            cache_write_1h_tokens=rec["cc_1h"],
            cache_read_tokens=rec["cache_read"],
            reasoning_tokens=0,
            as_of=as_of_date,
        )
        pricing_status = "priced" if est_cost is not None else "unpriced"

        sess = rec["session_id"]
        is_youros = bool(
            (sess and sess in known_sessions)
            or (parent_session_id and parent_session_id in known_sessions)
        )

        events.append(
            NormalizedUsageEvent(
                event_id=rec["event_id"],
                provider="claude",
                runtime="claude_cli",
                origin="youros" if is_youros else "external",
                event_kind="model_request",
                model=rec["model"],
                ts_iso=rec["ts_iso"],
                ts_epoch=rec["ts_epoch"],
                local_date=rec["local_date"],
                billing_method=billing_method,
                auth_evidence=auth_evidence,
                breakdown_available=True,
                new_input_tokens=rec["new_in"],
                cache_read_tokens=rec["cache_read"],
                cache_write_5m_tokens=rec["cc_5m"],
                cache_write_1h_tokens=rec["cc_1h"],
                tool_input_tokens=0,
                output_tokens=rec["out_tok"],
                reasoning_tokens=rec["thinking_tok"],
                total_input_tokens=total_in,
                total_tokens=total_tok,
                tool_calls=rec["tool_calls"],
                budget_cap_usd=0.0,
                reported_cost_usd=None,
                estimated_cost_usd=est_cost,
                pricing_status=pricing_status,
                pricing_version=PRICING_VERSION if est_cost is not None else "",
                session_id=sess,
                turn_id=rec["msg_id"],
                request_id=rec["msg_id"],
                agent_name=path.stem if is_subagent else None,
                parent_agent_id=parent_session_id,
                cwd=rec["cwd"],
                project_id=proj_id,
                project_label=proj_label,
                source_path=str(path),
                confidence="high",
                diagnostic_note="non_monotonic_revision" if rec["decreased"] else None,
            )
        )

    cur_state["file_credential"] = file_cred
    cur_state["file_cwd"] = file_cwd
    cur_state["file_session_id"] = file_session_id
    cur_state["line_seq"] = line_seq

    return ParseBatchResult(
        events=events,
        quotas=quotas,
        next_offset=next_offset,
        state=cur_state,
        diagnostics=diagnostics,
    )
