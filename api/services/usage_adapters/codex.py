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

import base64
import json
import sqlite3
from dataclasses import dataclass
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

_PLACEHOLDER_ACCOUNTS = frozenset({"", "default", "unattributed"})


@dataclass(frozen=True)
class CodexAuthIdentity:
    """Non-secret account identity parsed from a local Codex auth.json file."""

    email: str
    account_id: Optional[str] = None
    user_id: Optional[str] = None


def _normalize_email(val: Any) -> Optional[str]:
    if not isinstance(val, str):
        return None
    cleaned = val.strip()
    if not cleaned or "@" not in cleaned or any(ch.isspace() for ch in cleaned):
        return None
    return cleaned.casefold()


def _normalize_id(val: Any) -> Optional[str]:
    if not isinstance(val, str):
        return None
    cleaned = val.strip()
    return cleaned or None


def _decode_jwt_payload(token: Any) -> Optional[dict[str, Any]]:
    """Decode the JSON claims section of a JWT without verifying or logging tokens."""
    if not isinstance(token, str):
        return None
    parts = token.split(".")
    if len(parts) != 3 or not parts[1]:
        return None
    try:
        segment = parts[1]
        padded = segment + ("=" * (-len(segment) % 4))
        raw = base64.urlsafe_b64decode(padded.encode("ascii"))
        parsed = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None
    return parsed if isinstance(parsed, dict) else None


def read_codex_auth_identity(
    codex_dir: Optional[Path] = None,
    *,
    auth_path: Optional[Path] = None,
) -> Optional[CodexAuthIdentity]:
    """Safely parse the signed-in email and account IDs from Codex's local auth.json.

    Never logs tokens or secrets and returns None if the file is missing,
    malformed, or lacks an email address.
    """
    if auth_path is not None:
        target = Path(auth_path)
    elif codex_dir is not None:
        target = Path(codex_dir) / "auth.json"
    else:
        target = Path.home() / ".codex" / "auth.json"

    try:
        if not target.is_file():
            return None
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError, json.JSONDecodeError):
        return None

    if not isinstance(data, dict):
        return None

    tokens = data.get("tokens") if isinstance(data.get("tokens"), dict) else {}
    id_claims = _decode_jwt_payload(tokens.get("id_token")) or {}
    access_claims = _decode_jwt_payload(tokens.get("access_token")) or {}

    id_auth = id_claims.get("https://api.openai.com/auth")
    id_auth = id_auth if isinstance(id_auth, dict) else {}
    id_profile = id_claims.get("https://api.openai.com/profile")
    id_profile = id_profile if isinstance(id_profile, dict) else {}

    access_auth = access_claims.get("https://api.openai.com/auth")
    access_auth = access_auth if isinstance(access_auth, dict) else {}
    access_profile = access_claims.get("https://api.openai.com/profile")
    access_profile = access_profile if isinstance(access_profile, dict) else {}

    email = (
        _normalize_email(data.get("email"))
        or _normalize_email(id_claims.get("email"))
        or _normalize_email(id_profile.get("email"))
        or _normalize_email(access_profile.get("email"))
        or _normalize_email(access_claims.get("email"))
    )
    if not email:
        return None

    account_id = (
        _normalize_id(tokens.get("account_id"))
        or _normalize_id(id_auth.get("chatgpt_account_id"))
        or _normalize_id(access_auth.get("chatgpt_account_id"))
        or _normalize_id(data.get("account_id"))
    )
    user_id = (
        _normalize_id(id_auth.get("chatgpt_user_id"))
        or _normalize_id(id_auth.get("user_id"))
        or _normalize_id(access_auth.get("chatgpt_user_id"))
        or _normalize_id(access_auth.get("user_id"))
    )
    return CodexAuthIdentity(email=email, account_id=account_id, user_id=user_id)


def read_codex_auth_email(
    codex_dir: Optional[Path] = None,
    *,
    auth_path: Optional[Path] = None,
) -> Optional[str]:
    """Return the normalized email from Codex's local auth.json, or None."""
    ident = read_codex_auth_identity(codex_dir, auth_path=auth_path)
    return ident.email if ident is not None else None


def infer_codex_dir_from_rollout(path: Path) -> Optional[Path]:
    """Infer the owning Codex home directory from a rollout file under sessions or archived_sessions."""
    for parent in path.parents:
        if parent.name in ("sessions", "archived_sessions") and parent.parent != parent:
            return parent.parent
    return None


def _read_codex_session_meta_header(path: Path, *, max_lines: int = 16) -> dict[str, Optional[str]]:
    """Read just the opening session_meta fields from a Codex rollout file."""
    info: dict[str, Optional[str]] = {
        "account_email": None,
        "creator_account_id": None,
        "creator_user_id": None,
    }
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            for _ in range(max_lines):
                line = fh.readline()
                if not line:
                    break
                stripped = line.strip()
                if not stripped:
                    continue
                try:
                    rec = json.loads(stripped)
                except (ValueError, json.JSONDecodeError):
                    continue
                if not isinstance(rec, dict) or rec.get("type") != "session_meta":
                    continue
                payload = rec.get("payload")
                if not isinstance(payload, dict):
                    break
                info["account_email"] = _normalize_email(payload.get("account_email"))
                info["creator_account_id"] = _normalize_id(payload.get("creator_account_id"))
                info["creator_user_id"] = _normalize_id(payload.get("creator_user_id"))
                break
    except OSError:
        pass
    return info


def resolve_codex_rollout_account(
    path: Path,
    *,
    explicit_email: Optional[str] = None,
    creator_account_id: Optional[str] = None,
    creator_user_id: Optional[str] = None,
    fallback_account_key: str = "default",
    auth_identity: Optional[CodexAuthIdentity] = None,
    auth_path: Optional[Path] = None,
    allow_auth_lookup: bool = True,
) -> str:
    """Resolve the quota account key for a Codex rollout without conflating different accounts."""
    clean_explicit = _normalize_email(explicit_email)
    if clean_explicit:
        return clean_explicit

    if fallback_account_key not in _PLACEHOLDER_ACCOUNTS:
        return fallback_account_key

    identity = auth_identity
    if identity is None and auth_path is not None:
        identity = read_codex_auth_identity(auth_path=auth_path)
    elif identity is None and allow_auth_lookup:
        codex_dir = infer_codex_dir_from_rollout(path)
        if codex_dir is not None:
            identity = read_codex_auth_identity(codex_dir)

    if identity is None or not identity.email:
        return fallback_account_key

    clean_ca = _normalize_id(creator_account_id)
    clean_cu = _normalize_id(creator_user_id)
    if clean_ca and identity.account_id and clean_ca != identity.account_id:
        return fallback_account_key
    if clean_cu and identity.user_id and clean_cu != identity.user_id:
        return fallback_account_key

    return identity.email


def resolve_codex_rollout_file_account(
    path: Path,
    *,
    fallback_account_key: str = "unattributed",
    auth_path: Optional[Path] = None,
) -> str:
    """Resolve the account key for an existing Codex rollout file on disk."""
    if auth_path is None and infer_codex_dir_from_rollout(path) is None:
        return fallback_account_key
    if not path.is_file():
        return fallback_account_key
    header = _read_codex_session_meta_header(path)
    return resolve_codex_rollout_account(
        path,
        explicit_email=header["account_email"],
        creator_account_id=header["creator_account_id"],
        creator_user_id=header["creator_user_id"],
        fallback_account_key=fallback_account_key,
        auth_path=auth_path,
    )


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
    auth_path: Optional[Path] = None,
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

    auth_loaded = False
    cached_auth_identity: Optional[CodexAuthIdentity] = None

    def _get_auth_identity() -> Optional[CodexAuthIdentity]:
        nonlocal auth_loaded, cached_auth_identity
        if not auth_loaded:
            auth_loaded = True
            if auth_path is not None:
                cached_auth_identity = read_codex_auth_identity(auth_path=auth_path)
            else:
                codex_dir = infer_codex_dir_from_rollout(path)
                if codex_dir is not None:
                    cached_auth_identity = read_codex_auth_identity(codex_dir)
        return cached_auth_identity

    def _resolve_current_quota_account() -> str:
        cur_acct = cur_state.get("quota_account")
        if isinstance(cur_acct, str) and cur_acct not in _PLACEHOLDER_ACCOUNTS:
            return cur_acct
        if offset > 0 and not cur_state.get("session_meta_checked"):
            header = _read_codex_session_meta_header(path)
            cur_state["explicit_account_email"] = header["account_email"]
            cur_state["creator_account_id"] = header["creator_account_id"]
            cur_state["creator_user_id"] = header["creator_user_id"]
            cur_state["session_meta_checked"] = True
        resolved = resolve_codex_rollout_account(
            path,
            explicit_email=cur_state.get("explicit_account_email"),
            creator_account_id=cur_state.get("creator_account_id"),
            creator_user_id=cur_state.get("creator_user_id"),
            fallback_account_key=account_key,
            auth_identity=_get_auth_identity(),
            allow_auth_lookup=False,
        )
        cur_state["quota_account"] = resolved
        return resolved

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
            cur_state["session_meta_checked"] = True
            cur_state["explicit_account_email"] = _normalize_email(payload.get("account_email"))
            cur_state["creator_account_id"] = _normalize_id(payload.get("creator_account_id"))
            cur_state["creator_user_id"] = _normalize_id(payload.get("creator_user_id"))
            cur_state["quota_account"] = resolve_codex_rollout_account(
                path,
                explicit_email=cur_state["explicit_account_email"],
                creator_account_id=cur_state["creator_account_id"],
                creator_user_id=cur_state["creator_user_id"],
                fallback_account_key=account_key,
                auth_identity=_get_auth_identity(),
                allow_auth_lookup=False,
            )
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
            effective_account = _resolve_current_quota_account()

            for field_name in ("primary", "secondary"):
                win = rate_limits.get(field_name)
                if isinstance(win, dict):
                    win_key = classify_codex_rate_limit_window(field_name, win)
                    quotas.append(
                        QuotaSnapshotRecord(
                            provider="codex",
                            account_key=effective_account,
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
