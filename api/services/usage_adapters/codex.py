"""Codex CLI session JSONL and archived SQLite usage and quota adapter.

Normalizes Codex CLI session transcripts (``~/.codex/sessions/**/*.jsonl``)
and archived-only SQLite thread summaries (``~/.codex/state_*.sqlite``):
- Seeks in binary mode to ``offset`` and stops at the last complete ``\\n`` so
  partial trailing lines wait safely for the next pass.
- Carries ``session_id``, ``cwd``, ``model``, and ``watermark_total_tokens`` in
  checkpoint ``state`` across incremental reads, skipping duplicate status
  pings where ``total_token_usage.total_tokens`` has not changed and handling
  session counter resets cleanly.
- Subtracts ``cached_input_tokens`` from ``input_tokens`` (Codex ``input_tokens``
  already includes cached prompt tokens) when split fields are present, and
  emits ``breakdown_available=False`` with ``None`` split fields on total-only
  records so input counts are never fabricated.
- Extracts account-scoped ``five_hour`` and ``seven_day`` ``QuotaSnapshotRecord``
  entries from ``rate_limits``.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from services.usage_adapters.models import (
    NormalizedUsageEvent,
    ParseBatchResult,
    QuotaSnapshotRecord,
    parse_epoch_timestamp,
    parse_timestamp_utc,
)
from services.usage_adapters.projects import resolve_project_from_cwd
from services.usage_pricing import PRICING_VERSION, calculate_token_cost_usd


def _safe_int(val: Any) -> int:
    try:
        return max(0, int(val or 0))
    except (TypeError, ValueError):
        return 0


def _safe_opt_float(val: Any) -> Optional[float]:
    if val is None:
        return None
    try:
        return float(val)
    except (TypeError, ValueError):
        return None


def _safe_opt_int(val: Any) -> Optional[int]:
    if isinstance(val, bool) or val is None:
        return None
    try:
        return int(val)
    except (TypeError, ValueError):
        return None


def classify_codex_rate_limit_window(field_name: str, win: dict[str, Any]) -> str:
    """Classify a Codex rate-limit window by its actual reported duration when present.

    Falls back to ``primary -> five_hour``, ``secondary -> seven_day`` only when
    no positive window duration is reported.
    """
    raw_mins = None
    for key in ("windowDurationMins", "window_minutes", "windowMinutes", "window_duration_mins"):
        if win.get(key) is not None:
            raw_mins = win.get(key)
            break
    duration_mins = _safe_opt_int(raw_mins)
    if duration_mins is not None and duration_mins > 0:
        if duration_mins <= 360:
            return "five_hour"
        if duration_mins >= 1440:
            return "seven_day"
        if duration_mins % 60 == 0:
            return f"{duration_mins // 60}h"
        return f"{duration_mins}m"
    return "five_hour" if field_name == "primary" else "seven_day"


def discover_codex_session_files(codex_dir: Optional[Path] = None) -> list[Path]:
    """Discover Codex session JSONL files under ``~/.codex/sessions`` and ``archived_sessions``."""
    base = codex_dir if codex_dir is not None else (Path.home() / ".codex")
    if not base.is_dir():
        return []
    found: list[Path] = []
    seen: set[Path] = set()
    for subdir_name in ("sessions", "archived_sessions"):
        subdir = base / subdir_name
        if not subdir.is_dir():
            continue
        try:
            for p in sorted(subdir.rglob("*.jsonl")):
                if p.is_file() and p not in seen:
                    seen.add(p)
                    found.append(p)
        except OSError:
            continue
    return found


def parse_codex_session_batch(
    path: Path,
    offset: int = 0,
    state: Optional[dict[str, Any]] = None,
    *,
    account_key: str = "default",
    known_youros_sessions: Optional[set[str]] = None,
    registered_projects: Optional[dict[str, tuple[str, str]]] = None,
) -> ParseBatchResult:
    """Parse complete JSONL lines from a Codex rollout file starting at ``offset``."""
    cur_state: dict[str, Any] = dict(state or {})
    if not path.exists():
        return ParseBatchResult(next_offset=0, state=cur_state)

    try:
        st = path.stat()
        file_mtime = float(st.st_mtime)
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

    events: list[NormalizedUsageEvent] = []
    quotas: list[QuotaSnapshotRecord] = []
    youros_set = known_youros_sessions or set()

    for raw_line in complete.decode("utf-8", errors="replace").splitlines():
        stripped = raw_line.strip()
        if not stripped:
            continue
        try:
            d = json.loads(stripped)
        except (ValueError, json.JSONDecodeError):
            continue
        if not isinstance(d, dict):
            continue

        rec_type = d.get("type")
        payload = d.get("payload")
        if not isinstance(payload, dict):
            continue

        if rec_type == "session_meta":
            email = payload.get("account_email")
            cur_state["quota_account"] = email.strip().casefold() if isinstance(email, str) and email.strip() else account_key
            sid = str(payload.get("id") or payload.get("session_id") or "").strip()
            if sid:
                cur_state["session_id"] = sid
            cwd_val = str(payload.get("cwd") or "").strip()
            if cwd_val:
                cur_state["cwd"] = cwd_val
            auth_raw = str(
                payload.get("auth_mode")
                or payload.get("auth")
                or payload.get("env_auth")
                or ""
            ).strip().lower()
            if auth_raw in ("api_key", "api-key", "apikey", "openai_api_key"):
                cur_state["billing_method"] = "metered_api"
                cur_state["auth_evidence"] = "api_key_explicit"
            continue

        if rec_type == "turn_context":
            model_val = str(payload.get("model") or "").strip()
            if model_val:
                cur_state["model"] = model_val
            cwd_val = str(payload.get("cwd") or "").strip()
            if cwd_val:
                cur_state["cwd"] = cwd_val
            turn_val = str(payload.get("turn_id") or "").strip()
            if turn_val:
                cur_state["turn_id"] = turn_val
            continue

        if rec_type != "event_msg" or payload.get("type") != "token_count":
            continue

        ts_iso, ts_epoch, local_date = parse_timestamp_utc(d.get("timestamp"))
        observed_at = ts_epoch if ts_epoch is not None else file_mtime
        if not ts_iso and observed_at > 0:
            ts_iso, ts_epoch, local_date = parse_epoch_timestamp(observed_at)

        rate_limits = payload.get("rate_limits")
        if isinstance(rate_limits, dict):
            raw_plan = rate_limits.get("plan_type")
            plan_tier = str(raw_plan).strip() if raw_plan is not None and str(raw_plan).strip() else None
            if plan_tier:
                cur_state["plan_type"] = plan_tier
            effective_plan = plan_tier or cur_state.get("plan_type")

            for field_name in ("primary", "secondary"):
                win = rate_limits.get(field_name)
                if isinstance(win, dict):
                    win_key = classify_codex_rate_limit_window(field_name, win)
                    quotas.append(
                        QuotaSnapshotRecord(
                            provider="codex",
                            account_key=cur_state.get("quota_account", account_key),
                            window_key=win_key,
                            status="ok",
                            observed_at_epoch=float(observed_at),
                            used_percent=_safe_opt_float(win.get("used_percent")),
                            resets_at_epoch=_safe_opt_int(win.get("resets_at")),
                            plan_tier=effective_plan,
                            source_path=str(path),
                        )
                    )

        info = payload.get("info")
        if not isinstance(info, dict):
            continue

        tot = info.get("total_token_usage") if isinstance(info.get("total_token_usage"), dict) else {}
        last = info.get("last_token_usage") if isinstance(info.get("last_token_usage"), dict) else {}

        prev_total = _safe_int(cur_state.get("watermark_total_tokens"))
        cur_total = _safe_int(tot.get("total_tokens"))

        if cur_total > 0 and cur_total == prev_total:
            # Duplicate status ping with unchanged cumulative total: skip emitting an event.
            continue

        last_has_values = any(
            _safe_int(last.get(k)) > 0
            for k in (
                "input_tokens",
                "cached_input_tokens",
                "cache_write_input_tokens",
                "output_tokens",
                "reasoning_output_tokens",
                "total_tokens",
            )
        )
        src_usage = last if (last_has_values or (prev_total > 0 and cur_total >= prev_total)) else tot

        raw_in = _safe_int(src_usage.get("input_tokens"))
        cached_in = _safe_int(src_usage.get("cached_input_tokens"))
        cache_write = _safe_int(src_usage.get("cache_write_input_tokens"))
        out_tok = _safe_int(src_usage.get("output_tokens"))
        reason_tok = _safe_int(src_usage.get("reasoning_output_tokens"))
        last_total = _safe_int(src_usage.get("total_tokens"))

        if (
            raw_in == 0
            and cached_in == 0
            and cache_write == 0
            and out_tok == 0
            and reason_tok == 0
            and last_total == 0
        ):
            if cur_total > prev_total:
                last_total = cur_total - prev_total
            else:
                continue

        if cur_total <= 0:
            derived = last_total if last_total > 0 else (raw_in + cache_write + out_tok)
            if derived <= 0:
                continue
            cur_total = prev_total + derived

        cur_state["watermark_total_tokens"] = cur_total
        turn_seq = _safe_int(cur_state.get("turn_seq")) + 1
        cur_state["turn_seq"] = turn_seq

        session_id: Optional[str] = cur_state.get("session_id")
        cwd: Optional[str] = cur_state.get("cwd")
        model_str = str(cur_state.get("model") or "codex-unreported").strip() or "codex-unreported"
        proj_id, proj_label, _ = resolve_project_from_cwd(cwd, registered_projects)

        if (
            raw_in == 0
            and out_tok == 0
            and cached_in == 0
            and cache_write == 0
            and reason_tok == 0
            and last_total > 0
        ):
            breakdown_available = False
            new_in_opt: Optional[int] = None
            cached_opt: Optional[int] = None
            cw_5m_opt: Optional[int] = None
            cw_1h_opt: Optional[int] = None
            tool_in_opt: Optional[int] = None
            out_opt: Optional[int] = None
            reason_opt: Optional[int] = None
            total_in_opt: Optional[int] = None
            total_tok = last_total
            est_cost: Optional[float] = None
            pricing_status = "unpriced"
            pricing_ver = ""
        else:
            breakdown_available = True
            new_in_val = max(0, raw_in - cached_in)
            total_in_val = raw_in + cache_write
            total_tok = last_total if last_total > 0 else (total_in_val + out_tok)

            as_of_date = (
                datetime.fromtimestamp(ts_epoch, tz=timezone.utc).date()
                if ts_epoch is not None
                else None
            )
            est_cost = calculate_token_cost_usd(
                model_str,
                new_input_tokens=new_in_val,
                output_tokens=out_tok,
                cache_write_5m_tokens=cache_write,
                cache_read_tokens=cached_in,
                # Codex counts reasoning inside output_tokens (input + output == total).
                reasoning_tokens=0,
                as_of=as_of_date,
            )
            pricing_status = "priced" if est_cost is not None else "unpriced"
            pricing_ver = PRICING_VERSION if est_cost is not None else ""

            new_in_opt = new_in_val
            cached_opt = cached_in
            cw_5m_opt = cache_write
            cw_1h_opt = 0
            tool_in_opt = 0
            out_opt = out_tok
            reason_opt = reason_tok
            total_in_opt = total_in_val

        billing_method = str(cur_state.get("billing_method") or "subscription")
        auth_evidence = str(cur_state.get("auth_evidence") or "codex_session_log")
        origin = "youros" if (session_id and session_id in youros_set) else "external"
        event_id = f"codex:{session_id or path.stem}:turn:{turn_seq}:{cur_total}"

        events.append(
            NormalizedUsageEvent(
                event_id=event_id,
                provider="codex",
                runtime="codex_cli",
                origin=origin,
                event_kind="model_request",
                model=model_str,
                ts_iso=ts_iso,
                ts_epoch=ts_epoch,
                local_date=local_date,
                billing_method=billing_method,
                auth_evidence=auth_evidence,
                breakdown_available=breakdown_available,
                new_input_tokens=new_in_opt,
                cache_read_tokens=cached_opt,
                cache_write_5m_tokens=cw_5m_opt,
                cache_write_1h_tokens=cw_1h_opt,
                tool_input_tokens=tool_in_opt,
                output_tokens=out_opt,
                reasoning_tokens=reason_opt,
                total_input_tokens=total_in_opt,
                total_tokens=total_tok,
                tool_calls=0,
                estimated_cost_usd=est_cost,
                pricing_status=pricing_status,
                pricing_version=pricing_ver,
                session_id=session_id,
                turn_id=cur_state.get("turn_id"),
                cwd=cwd,
                project_id=proj_id,
                project_label=proj_label,
                source_path=str(path),
            )
        )

    return ParseBatchResult(
        events=events,
        quotas=quotas,
        next_offset=next_offset,
        state=cur_state,
    )


def read_archived_codex_sqlite_events(
    sqlite_path: Path,
    *,
    existing_rollout_paths: Optional[set[str]] = None,
    known_youros_sessions: Optional[set[str]] = None,
    registered_projects: Optional[dict[str, tuple[str, str]]] = None,
) -> list[NormalizedUsageEvent]:
    """Read total-only archived Codex sessions from ``state_*.sqlite`` without double-counting JSONL rollouts."""
    if not sqlite_path.exists():
        return []

    known_paths = existing_rollout_paths or set()
    youros_set = known_youros_sessions or set()
    desired_cols = (
        "id",
        "title",
        "cwd",
        "model",
        "tokens_used",
        "created_at",
        "updated_at",
        "rollout_path",
    )

    uri = f"file:{sqlite_path}?mode=ro"
    events: list[NormalizedUsageEvent] = []
    conn: Optional[sqlite3.Connection] = None
    try:
        conn = sqlite3.connect(uri, uri=True, timeout=2.0)
        col_rows = conn.execute("PRAGMA table_info(threads)").fetchall()
        if not col_rows:
            return []
        existing_cols = {str(r[1]) for r in col_rows}
        if "id" not in existing_cols or "tokens_used" not in existing_cols:
            return []

        select_cols = [c for c in desired_cols if c in existing_cols]
        sql = f"SELECT {', '.join(select_cols)} FROM threads"
        rows = conn.execute(sql).fetchall()
    except sqlite3.Error:
        return []
    finally:
        if conn is not None:
            try:
                conn.close()
            except sqlite3.Error:
                pass

    for raw_row in rows:
        row_map = dict(zip(select_cols, raw_row))
        tokens_used = _safe_int(row_map.get("tokens_used"))
        if tokens_used <= 0:
            continue

        thread_id = str(row_map.get("id") or "").strip()
        if not thread_id:
            continue

        rollout_raw = str(row_map.get("rollout_path") or "").strip()
        if rollout_raw:
            if rollout_raw in known_paths:
                continue
            try:
                if Path(rollout_raw).exists():
                    continue
            except OSError:
                pass

        ts_raw = row_map.get("updated_at")
        if ts_raw is None or str(ts_raw).strip() == "":
            ts_raw = row_map.get("created_at")

        if isinstance(ts_raw, (int, float)):
            ts_iso, ts_epoch, local_date = parse_epoch_timestamp(ts_raw)
        elif isinstance(ts_raw, str) and ts_raw.strip().isdigit():
            ts_iso, ts_epoch, local_date = parse_epoch_timestamp(int(ts_raw.strip()))
        else:
            ts_iso, ts_epoch, local_date = parse_timestamp_utc(str(ts_raw or ""))

        cwd = str(row_map.get("cwd") or "").strip() or None
        proj_id, proj_label, _ = resolve_project_from_cwd(cwd, registered_projects)
        model_str = str(row_map.get("model") or "codex-unreported").strip() or "codex-unreported"
        origin = "youros" if thread_id in youros_set else "external"

        events.append(
            NormalizedUsageEvent(
                event_id=f"codex_sqlite:{thread_id}",
                provider="codex",
                runtime="codex_cli",
                origin=origin,
                event_kind="model_request",
                model=model_str,
                ts_iso=ts_iso,
                ts_epoch=ts_epoch,
                local_date=local_date,
                billing_method="subscription",
                auth_evidence="codex_sqlite_archive",
                breakdown_available=False,
                new_input_tokens=None,
                cache_read_tokens=None,
                cache_write_5m_tokens=None,
                cache_write_1h_tokens=None,
                tool_input_tokens=None,
                output_tokens=None,
                reasoning_tokens=None,
                total_input_tokens=None,
                total_tokens=tokens_used,
                tool_calls=0,
                estimated_cost_usd=None,
                pricing_status="unpriced",
                pricing_version="",
                session_id=thread_id,
                cwd=cwd,
                project_id=proj_id,
                project_label=proj_label,
                source_path=str(sqlite_path),
            )
        )

    return events
