"""Antigravity local compact transcript usage adapter.

Reads compact ``transcript.jsonl`` logs (never ``transcript_full.jsonl``) from
``~/.gemini/antigravity/brain/<uuid>/.system_generated/logs/transcript.jsonl`` and
``~/.gemini/antigravity-cli/brain/<uuid>/.system_generated/logs/transcript.jsonl``.

Antigravity logs do not record underlying model identifiers and run under the
Google / Antigravity plan even when hosting non-Gemini models, so every model
step is normalized to ``provider="gemini"``, ``runtime="antigravity"``,
``billing_method="subscription"``, ``model="antigravity-unreported"``, and
``pricing_status="unpriced"``.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Optional

from services.usage_adapters.models import (
    NormalizedUsageEvent,
    ParseBatchResult,
    parse_timestamp_utc,
)
from services.usage_adapters.projects import resolve_project_from_cwd

_CMD_CWD_RE = re.compile(r"Command Working Directory:\s*(/[^\n\r<\"']+)")
_ACTIVE_WS_RE = re.compile(r"Active Workspaces:\s*\n-\s*(/[^\n\r<\"']+)")


def _safe_int(val: Any) -> int:
    try:
        return max(0, int(val or 0))
    except (TypeError, ValueError):
        return 0


def _infer_conv_uuid_from_path(path: Path) -> str:
    if path.parent.name == "logs" and path.parent.parent.name == ".system_generated":
        candidate = path.parent.parent.parent.name
        if candidate:
            return candidate
    return path.parent.name or path.stem


def _clean_candidate_workspace_path(raw_path: Optional[str]) -> Optional[str]:
    """Return the project folder for a path hint, or None when it names no project."""
    cleaned = (raw_path or "").strip().strip('"').strip("'")
    if not cleaned.startswith("/"):
        return None
    return resolve_project_from_cwd(cleaned)[2]


def _sniff_best_effort_cwd(transcript_path: Path) -> Optional[str]:
    """Inspect the initial lines of ``transcript.jsonl`` for explicit workspace hints."""
    try:
        with open(transcript_path, "rb") as fh:
            head_bytes = fh.read(32_768)
    except OSError:
        return None

    if not head_bytes:
        return None

    text = head_bytes.decode("utf-8", errors="replace")
    for regex in (_CMD_CWD_RE, _ACTIVE_WS_RE):
        for m in regex.finditer(text):
            cand = _clean_candidate_workspace_path(m.group(1))
            if cand:
                return cand

    for raw_line in text.splitlines()[:25]:
        stripped = raw_line.strip()
        if not stripped:
            continue
        try:
            d = json.loads(stripped)
        except (ValueError, json.JSONDecodeError):
            continue
        if not isinstance(d, dict):
            continue
        if isinstance(d.get("cwd"), str):
            cand = _clean_candidate_workspace_path(d["cwd"])
            if cand:
                return cand
        tool_calls = d.get("tool_calls")
        if isinstance(tool_calls, list):
            for tc in tool_calls:
                if not isinstance(tc, dict):
                    continue
                args = tc.get("args") or tc.get("arguments")
                if isinstance(args, str):
                    try:
                        args = json.loads(args)
                    except (ValueError, json.JSONDecodeError):
                        args = None
                if isinstance(args, dict):
                    for key in ("Path", "SearchPath", "DirectoryPath", "TargetFile", "Cwd"):
                        val = args.get(key)
                        if isinstance(val, str):
                            cand = _clean_candidate_workspace_path(val)
                            if cand:
                                return cand
    return None


def discover_antigravity_transcripts(
    home_dir: Optional[Path] = None,
) -> list[tuple[Path, str, Optional[str]]]:
    """Discover compact Antigravity transcripts as ``(transcript_path, conv_uuid, best_effort_cwd)``."""
    base_home = home_dir if home_dir is not None else Path.home()
    results: list[tuple[Path, str, Optional[str]]] = []

    for app_folder in ("antigravity", "antigravity-cli"):
        brain_dir = base_home / ".gemini" / app_folder / "brain"
        if not brain_dir.is_dir():
            continue
        try:
            conv_dirs = sorted(brain_dir.iterdir())
        except OSError:
            continue
        for conv_dir in conv_dirs:
            if not conv_dir.is_dir():
                continue
            transcript = conv_dir / ".system_generated" / "logs" / "transcript.jsonl"
            if not transcript.is_file():
                continue
            conv_uuid = conv_dir.name
            best_cwd = _sniff_best_effort_cwd(transcript)
            results.append((transcript, conv_uuid, best_cwd))

    return results


def parse_antigravity_transcript_batch(
    path: Path,
    offset: int = 0,
    state: Optional[dict[str, Any]] = None,
    *,
    conversation_uuid: Optional[str] = None,
    cwd: Optional[str] = None,
    known_youros_sessions: Optional[set[str]] = None,
    registered_projects: Optional[dict[str, tuple[str, str]]] = None,
) -> ParseBatchResult:
    """Parse complete ``PLANNER_RESPONSE`` lines from compact ``transcript.jsonl`` starting at ``offset``."""
    cur_state: dict[str, Any] = dict(state or {})
    if path.name == "transcript_full.jsonl" or not path.exists():
        return ParseBatchResult(next_offset=offset if path.exists() else 0, state=cur_state)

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

    conv_id = (conversation_uuid or "").strip() or _infer_conv_uuid_from_path(path)
    if cwd:
        cur_state["cwd"] = cwd
    effective_cwd: Optional[str] = cur_state.get("cwd")

    line_seq = _safe_int(cur_state.get("line_seq"))
    youros_set = known_youros_sessions or set()
    origin = "youros" if (conv_id and conv_id in youros_set) else "external"

    events: list[NormalizedUsageEvent] = []
    for raw_line in complete.decode("utf-8", errors="replace").splitlines():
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

        row_cwd = str(d.get("cwd") or "").strip() or None
        if row_cwd and not effective_cwd:
            effective_cwd = row_cwd
            cur_state["cwd"] = row_cwd

        is_model_step = d.get("type") == "PLANNER_RESPONSE" or d.get("source") == "MODEL"
        if not is_model_step:
            continue

        status = str(d.get("status", "DONE") or "DONE").strip().upper()
        if status in ("CANCELED", "CANCELLED"):
            continue

        new_in = _safe_int(d.get("input_tokens"))
        cache_read = _safe_int(d.get("cache_read_tokens"))
        out_tok = _safe_int(d.get("output_tokens"))
        if new_in == 0 and out_tok == 0 and cache_read == 0:
            continue

        raw_step = d.get("step_index")
        step_idx = (
            raw_step
            if (raw_step is not None and str(raw_step).strip() != "")
            else f"line_{line_seq}"
        )
        event_id = f"antigravity:{conv_id}:step:{step_idx}"

        total_in = new_in + cache_read
        total_tok = total_in + out_tok
        tool_calls_list = d.get("tool_calls")
        tool_calls_count = len(tool_calls_list) if isinstance(tool_calls_list, list) else 0

        ts_iso, ts_epoch, local_date = parse_timestamp_utc(d.get("created_at"))
        use_cwd = row_cwd or effective_cwd
        proj_id, proj_label, _ = resolve_project_from_cwd(use_cwd, registered_projects)
        raw_model = str(d.get("model") or "").strip()
        resolved_model = raw_model if raw_model else "antigravity-unreported"

        events.append(
            NormalizedUsageEvent(
                event_id=event_id,
                provider="gemini",
                runtime="antigravity",
                origin=origin,
                event_kind="model_request",
                model=resolved_model,
                ts_iso=ts_iso,
                ts_epoch=ts_epoch,
                local_date=local_date,
                billing_method="subscription",
                auth_evidence="antigravity_local_runtime",
                breakdown_available=True,
                new_input_tokens=new_in,
                cache_read_tokens=cache_read,
                cache_write_5m_tokens=0,
                cache_write_1h_tokens=0,
                tool_input_tokens=0,
                output_tokens=out_tok,
                reasoning_tokens=0,
                total_input_tokens=total_in,
                total_tokens=total_tok,
                tool_calls=tool_calls_count,
                estimated_cost_usd=None,
                pricing_status="unpriced",
                pricing_version="",
                session_id=conv_id,
                turn_id=str(step_idx),
                cwd=use_cwd,
                project_id=proj_id,
                project_label=proj_label,
                source_path=str(path),
            )
        )

    cur_state["line_seq"] = line_seq
    return ParseBatchResult(
        events=events,
        next_offset=next_offset,
        state=cur_state,
    )
