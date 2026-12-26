"""Gemini CLI local session JSONL and JSON usage adapter.

Parses both append-only ``session-*.jsonl`` files (from a byte ``offset`` up to
the final complete ``\\n``) and full ``session-*.json`` documents under
``~/.gemini/tmp/*/chats/``.

Verified Gemini CLI token accounting:
- ``tokens.input`` already includes ``tokens.cached``, so
  ``new_input_tokens = max(0, input - cached)``.
- ``tokens.tool`` is prompt-side tool input (``tool_input_tokens``), included in
  ``total_input_tokens = input + tool`` and never added to ``output_tokens``.
- ``tokens.thoughts`` is separate model reasoning output stored in
  ``reasoning_tokens``.
- Repeated ``"type": "gemini"`` message ``"id"`` entries are deduplicated and
  reconciled monotonically per field.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from services.usage_adapters.models import (
    NormalizedUsageEvent,
    ParseBatchResult,
    parse_timestamp_utc,
)
from services.usage_adapters.projects import resolve_project_from_cwd
from services.usage_pricing import PRICING_VERSION, calculate_token_cost_usd


def _safe_int(val: Any) -> int:
    try:
        return max(0, int(val or 0))
    except (TypeError, ValueError):
        return 0


def _infer_gemini_cli_project_root(session_path: Path) -> Optional[str]:
    """Read sibling ``.project_root`` when ``session_path`` lives in ``~/.gemini/tmp/<hash>/chats/``."""
    try:
        proj_root_file = session_path.parent.parent / ".project_root"
        if not proj_root_file.is_file():
            return None
        raw = proj_root_file.read_text(encoding="utf-8", errors="replace").strip()
        if not raw or raw in ("/", str(Path.home())):
            return None
        return raw
    except OSError:
        return None


def discover_gemini_cli_sessions(home_dir: Optional[Path] = None) -> list[Path]:
    """Discover ``~/.gemini/tmp/*/chats/session-*.jsonl`` and ``session-*.json`` files."""
    base_home = home_dir if home_dir is not None else Path.home()
    tmp_root = base_home / ".gemini" / "tmp"
    if not tmp_root.is_dir():
        return []

    found: list[Path] = []
    try:
        proj_dirs = sorted(tmp_root.iterdir())
    except OSError:
        return []

    for proj_dir in proj_dirs:
        chats_dir = proj_dir / "chats"
        if not chats_dir.is_dir():
            continue
        try:
            jsonl_files = sorted(chats_dir.glob("session-*.jsonl"))
            jsonl_stems = {p.stem for p in jsonl_files}
            dir_sessions = list(jsonl_files)
            for json_file in sorted(chats_dir.glob("session-*.json")):
                if json_file.stem not in jsonl_stems:
                    dir_sessions.append(json_file)
            found.extend(sorted(dir_sessions))
        except OSError:
            continue
    return found


def _extract_gemini_messages_from_record(rec: dict[str, Any]) -> list[dict[str, Any]]:
    """Extract ``type == 'gemini'`` message dicts from top-level, ``messages``, or ``$set`` records."""
    out: list[dict[str, Any]] = []
    if rec.get("type") == "gemini":
        out.append(rec)
        return out

    msgs = rec.get("messages")
    if isinstance(msgs, list):
        for item in msgs:
            if isinstance(item, dict) and item.get("type") == "gemini":
                out.append(item)

    patch_set = rec.get("$set")
    if isinstance(patch_set, dict):
        for val in patch_set.values():
            if isinstance(val, dict) and val.get("type") == "gemini":
                out.append(val)
            elif isinstance(val, list):
                for item in val:
                    if isinstance(item, dict) and item.get("type") == "gemini":
                        out.append(item)
    return out


def parse_gemini_cli_session(
    path: Path,
    offset: int = 0,
    state: Optional[dict[str, Any]] = None,
    *,
    cwd: Optional[str] = None,
    known_youros_sessions: Optional[set[str]] = None,
    registered_projects: Optional[dict[str, tuple[str, str]]] = None,
) -> ParseBatchResult:
    """Parse Gemini CLI ``session-*.jsonl`` or ``session-*.json`` into normalized usage events."""
    cur_state: dict[str, Any] = dict(state or {})
    if not path.exists():
        return ParseBatchResult(next_offset=0, state=cur_state)

    is_full_json = path.suffix.lower() == ".json"
    records: list[dict[str, Any]] = []

    if is_full_json:
        try:
            raw_bytes = path.read_bytes()
        except OSError:
            return ParseBatchResult(next_offset=offset, state=cur_state)
        if not raw_bytes:
            return ParseBatchResult(next_offset=0, state=cur_state)
        try:
            doc = json.loads(raw_bytes.decode("utf-8", errors="replace"))
        except (ValueError, json.JSONDecodeError):
            return ParseBatchResult(next_offset=offset, state=cur_state)
        if not isinstance(doc, dict):
            return ParseBatchResult(next_offset=len(raw_bytes), state=cur_state)
        records.append(doc)
        next_offset = len(raw_bytes)
    else:
        try:
            with open(path, "rb") as fh:
                fh.seek(offset)
                chunk = fh.read()
        except OSError:
            return ParseBatchResult(next_offset=offset, state=cur_state)

        if not chunk:
            return ParseBatchResult(next_offset=offset, state=cur_state)

        last_nl = chunk.rfind(b"\n")
        if last_nl == -1:
            return ParseBatchResult(next_offset=offset, state=cur_state)

        complete = chunk[: last_nl + 1]
        next_offset = offset + len(complete)

        for raw_line in complete.decode("utf-8", errors="replace").splitlines():
            stripped = raw_line.strip()
            if not stripped:
                continue
            try:
                rec = json.loads(stripped)
            except (ValueError, json.JSONDecodeError):
                continue
            if isinstance(rec, dict):
                records.append(rec)

    if cwd:
        cur_state["cwd"] = cwd
    elif not cur_state.get("cwd"):
        inferred_root = _infer_gemini_cli_project_root(path)
        if inferred_root:
            cur_state["cwd"] = inferred_root

    seen_msgs: dict[str, list[int]] = {
        str(k): [int(x) for x in v]
        for k, v in (cur_state.get("seen_msgs") or {}).items()
        if isinstance(v, list) and len(v) == 6
    }
    msg_seq = _safe_int(cur_state.get("msg_seq"))
    youros_set = known_youros_sessions or set()
    batch_events_by_id: dict[str, NormalizedUsageEvent] = {}

    for rec in records:
        rec_sid = str(rec.get("sessionId") or "").strip()
        if rec_sid:
            cur_state["session_id"] = rec_sid
        rec_start = str(rec.get("startTime") or "").strip()
        if rec_start and not cur_state.get("start_time"):
            cur_state["start_time"] = rec_start
        rec_cwd = str(rec.get("cwd") or "").strip()
        if rec_cwd:
            cur_state["cwd"] = rec_cwd

        for msg in _extract_gemini_messages_from_record(rec):
            tok = msg.get("tokens")
            if not isinstance(tok, dict) or not tok:
                continue

            raw_in = _safe_int(tok.get("input"))
            cached_in = _safe_int(tok.get("cached"))
            tool_in = _safe_int(tok.get("tool"))
            out_tok = _safe_int(tok.get("output"))
            thoughts_tok = _safe_int(tok.get("thoughts"))
            raw_total = _safe_int(tok.get("total"))

            if (
                raw_total <= 0
                and raw_in <= 0
                and out_tok <= 0
                and cached_in <= 0
                and thoughts_tok <= 0
                and tool_in <= 0
            ):
                continue

            msg_seq += 1
            msg_id = str(msg.get("id") or "").strip() or f"seq_{msg_seq}"
            cur_counts = [raw_in, cached_in, tool_in, out_tok, thoughts_tok, raw_total]

            if msg_id in seen_msgs:
                prev_counts = seen_msgs[msg_id]
                merged_counts = [max(a, b) for a, b in zip(prev_counts, cur_counts)]
                if merged_counts == prev_counts and msg_id not in batch_events_by_id:
                    # Exact duplicate of an already-emitted message from an earlier batch.
                    continue
                seen_msgs[msg_id] = merged_counts
                m_raw_in, m_cached, m_tool, m_out, m_thoughts, m_raw_total = merged_counts
            else:
                seen_msgs[msg_id] = cur_counts
                m_raw_in, m_cached, m_tool, m_out, m_thoughts, m_raw_total = cur_counts

            new_in = max(0, m_raw_in - m_cached)
            total_in = m_raw_in + m_tool
            derived_total = total_in + m_out + m_thoughts
            total_tok = m_raw_total if m_raw_total >= derived_total and m_raw_total > 0 else derived_total

            session_id = (
                str(msg.get("sessionId") or cur_state.get("session_id") or "").strip()
                or path.stem
            )
            event_id = f"gemini_cli:{session_id}:{msg_id}"
            origin = "youros" if (session_id and session_id in youros_set) else "external"
            model_str = str(msg.get("model") or "gemini-cli-unreported").strip() or "gemini-cli-unreported"

            ts_iso, ts_epoch, local_date = parse_timestamp_utc(
                msg.get("timestamp") or cur_state.get("start_time")
            )
            as_of_date = (
                datetime.fromtimestamp(ts_epoch, tz=timezone.utc).date()
                if ts_epoch is not None
                else None
            )
            est_cost = calculate_token_cost_usd(
                model_str,
                new_input_tokens=new_in + m_tool,
                cache_read_tokens=m_cached,
                output_tokens=m_out,
                reasoning_tokens=m_thoughts,
                as_of=as_of_date,
            )
            pricing_status = "priced" if est_cost is not None else "unpriced"
            pricing_ver = PRICING_VERSION if est_cost is not None else ""

            effective_cwd: Optional[str] = cur_state.get("cwd")
            proj_id, proj_label, _ = resolve_project_from_cwd(effective_cwd, registered_projects)

            tool_calls_raw = msg.get("toolCalls")
            tool_calls_count = len(tool_calls_raw) if isinstance(tool_calls_raw, list) else 0

            batch_events_by_id[msg_id] = NormalizedUsageEvent(
                event_id=event_id,
                provider="gemini",
                runtime="gemini_cli",
                origin=origin,
                event_kind="model_request",
                model=model_str,
                ts_iso=ts_iso,
                ts_epoch=ts_epoch,
                local_date=local_date,
                billing_method="subscription",
                auth_evidence="gemini_cli_local_session",
                breakdown_available=True,
                new_input_tokens=new_in,
                cache_read_tokens=m_cached,
                cache_write_5m_tokens=0,
                cache_write_1h_tokens=0,
                tool_input_tokens=m_tool,
                output_tokens=m_out,
                reasoning_tokens=m_thoughts,
                total_input_tokens=total_in,
                total_tokens=total_tok,
                tool_calls=tool_calls_count,
                estimated_cost_usd=est_cost,
                pricing_status=pricing_status,
                pricing_version=pricing_ver,
                session_id=session_id,
                request_id=msg_id,
                cwd=effective_cwd,
                project_id=proj_id,
                project_label=proj_label,
                source_path=str(path),
            )

    cur_state["msg_seq"] = msg_seq
    cur_state["seen_msgs"] = seen_msgs
    return ParseBatchResult(
        events=list(batch_events_by_id.values()),
        next_offset=next_offset,
        state=cur_state,
    )
