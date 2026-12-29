"""Tell whether a program's own session still matches the chat, and provide
deterministic delete-safe multi-device history merging.

Claude, Gemini, and others can continue a session they already hold, which is
faster than resending the whole chat. That is only right when nothing changed
since: no other model spoke, and nothing was edited, deleted, or regenerated.
Comparing a fingerprint of the chat catches all of those the same way.

For multi-device chat synchronization, this module also provides stable
message ID assignment, explicit delete tombstones for tabs and messages,
per-tab and top-level monotonic revisions, and deterministic history merging.
"""
from __future__ import annotations

import copy
from datetime import datetime, timezone
import hashlib
import json
from contextvars import ContextVar
from typing import Any, Optional

# The chat as the person sees it, before yourOS adds background information.
# Set once per turn; tasks started for that turn inherit it.
current_chat: ContextVar[Optional[list[dict]]] = ContextVar("current_chat", default=None)

DEFAULT_MAX_TABS = 25


def fingerprint(messages: list[dict]) -> str:
    rows = [
        (m.get("role", ""), m.get("model") or "", m.get("content", ""))
        for m in messages
    ]
    return hashlib.sha256(json.dumps(rows, sort_keys=True, default=str).encode()).hexdigest()


def before_newest(chat: list[dict]) -> str:
    """Fingerprint of everything before the message being answered."""
    return fingerprint(chat[:-1])


def after_reply(chat: list[dict], model: str, reply: str) -> str:
    """Fingerprint the chat will have once this reply is part of it."""
    return fingerprint([*chat, {"role": "assistant", "model": model, "content": reply}])


# ---------------------------------------------------------------------------
# Deterministic delete-safe multi-device merge engine
# ---------------------------------------------------------------------------


def utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format ending with Z."""
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _parse_iso_ts(value: Any) -> float:
    """Parse an ISO-8601 timestamp into POSIX seconds, returning 0.0 on failure."""
    if not isinstance(value, str) or not value.strip():
        return 0.0
    raw = value.strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except (ValueError, TypeError):
        return 0.0


def _pick_newer_iso(ts_a: Any, ts_b: Any) -> str:
    """Return the newer of two ISO timestamp strings, or empty string if neither is valid."""
    a_str = ts_a.strip() if isinstance(ts_a, str) else ""
    b_str = ts_b.strip() if isinstance(ts_b, str) else ""
    if not a_str:
        return b_str
    if not b_str:
        return a_str
    a_val = _parse_iso_ts(a_str)
    b_val = _parse_iso_ts(b_str)
    if b_val > a_val:
        return b_str
    if a_val > b_val:
        return a_str
    return max(a_str, b_str)


def _message_content_signature(msg: dict[str, Any]) -> tuple[str, str, str]:
    """Build a stable signature tuple for deterministic fallback message IDs."""
    role = str(msg.get("role") or "")
    model = str(msg.get("model") or "")
    content = msg.get("content", "")
    if isinstance(content, str):
        content_norm = content
    else:
        content_norm = json.dumps(content, sort_keys=True, default=str)
    return (role, model, content_norm)


def deterministic_message_id(msg: dict[str, Any], occurrence: int = 0) -> str:
    """Compute a deterministic stable message_id for a message missing an ID."""
    role, model, content_norm = _message_content_signature(msg)
    payload = json.dumps([role, model, content_norm, occurrence], separators=(",", ":"))
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]
    return f"msg-{digest}"


def _extract_explicit_message_id(msg: dict[str, Any]) -> str:
    """Return an explicit non-empty message_id or id if present on a message."""
    for key in ("message_id", "id"):
        val = msg.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return ""


def normalize_message(msg: dict[str, Any], *, occurrence: int = 0) -> dict[str, Any]:
    """Return a normalized copy of a message dict with synchronized id and message_id."""
    out = copy.deepcopy(msg)
    msg_id = _extract_explicit_message_id(out)
    if not msg_id:
        msg_id = deterministic_message_id(out, occurrence=occurrence)
    out["id"] = msg_id
    out["message_id"] = msg_id
    return out


def normalize_tombstones(raw: Any, *, default_ts: str = "") -> dict[str, str]:
    """Normalize a tombstone collection (dict or list of IDs) into {id: iso_ts}."""
    ts_fallback = default_ts or utc_now_iso()
    result: dict[str, str] = {}
    if isinstance(raw, dict):
        for k, v in raw.items():
            if not isinstance(k, str) or not k.strip():
                continue
            key = k.strip()
            val = v.strip() if isinstance(v, str) and v.strip() else ts_fallback
            result[key] = _pick_newer_iso(result.get(key, ""), val)
    elif isinstance(raw, (list, tuple, set)):
        for item in raw:
            if isinstance(item, str) and item.strip():
                key = item.strip()
                result[key] = _pick_newer_iso(result.get(key, ""), ts_fallback)
    return result


def merge_tombstones(a: dict[str, str], b: dict[str, str]) -> dict[str, str]:
    """Return the union of two tombstone dicts, keeping the newer timestamp per ID."""
    merged = dict(a)
    for k, v in b.items():
        if k in merged:
            merged[k] = _pick_newer_iso(merged[k], v)
        else:
            merged[k] = v
    return merged


def _content_is_nonempty(content: Any) -> bool:
    if isinstance(content, str):
        return bool(content.strip())
    if isinstance(content, list):
        return len(content) > 0
    return content is not None


def _merge_single_message(existing: dict[str, Any], incoming: dict[str, Any]) -> dict[str, Any]:
    """Merge two versions of the same message_id without losing content or metadata."""
    merged = copy.deepcopy(existing)
    existing_content = existing.get("content", "")

    # The computer's own copy of a finished reply is the real one. A phone that
    # lost its connection may still hold "Connection error" or a stopped state
    # for the same reply, and must never replace it.
    saved_reply = bool(
        existing.get("server_saved")
        and existing.get("role") == "assistant"
        and not existing.get("isError")
        and _content_is_nonempty(existing_content)
    )
    if saved_reply and (incoming.get("isError") or not incoming.get("server_saved")):
        longer = (
            not incoming.get("isError")
            and isinstance(existing_content, str)
            and isinstance(incoming.get("content"), str)
            and incoming["content"].startswith(existing_content)
        )
        # Only the computer knows whether a reply was really stopped, and it
        # saved every word written until then.
        if existing.get("cancelled"):
            longer = False
        skip = {"isError", "cancelled"} if longer else {"isError", "cancelled", "content"}
        incoming = {k: v for k, v in incoming.items() if k not in skip}
    elif incoming.get("server_saved") and not incoming.get("isError") and _content_is_nonempty(incoming.get("content")):
        # The finished reply arrived after the phone had already given up.
        merged.pop("isError", None)
        if not incoming.get("cancelled"):
            merged.pop("cancelled", None)

    for k, v in incoming.items():
        if k in ("id", "message_id"):
            continue
        if k == "content":
            # Never erase non-empty content with empty content.
            if not _content_is_nonempty(v) and _content_is_nonempty(existing_content):
                continue
            # Never let a stale shorter prefix truncate a server-saved assistant reply.
            if (
                existing.get("server_saved")
                and isinstance(existing_content, str)
                and isinstance(v, str)
                and existing_content.startswith(v)
                and len(existing_content) > len(v)
            ):
                continue
            merged["content"] = copy.deepcopy(v)
        elif k == "timestamp":
            if isinstance(v, str) and v.strip():
                if not (isinstance(merged.get("timestamp"), str) and merged["timestamp"].strip()):
                    merged["timestamp"] = v
        elif k == "model":
            if isinstance(v, str) and v.strip():
                merged["model"] = v
        elif k == "server_saved":
            merged["server_saved"] = bool(existing.get("server_saved") or v)
        elif v is not None:
            merged[k] = copy.deepcopy(v)

    msg_id = _extract_explicit_message_id(existing) or _extract_explicit_message_id(incoming)
    merged["id"] = msg_id
    merged["message_id"] = msg_id
    return merged


def _normalize_message_list(raw_messages: Any) -> list[dict[str, Any]]:
    """Normalize and deduplicate a list of messages while preserving order."""
    if not isinstance(raw_messages, list):
        return []
    occ_counts: dict[tuple[str, str, str], int] = {}
    by_id: dict[str, int] = {}
    result: list[dict[str, Any]] = []

    for item in raw_messages:
        if not isinstance(item, dict):
            continue
        sig = _message_content_signature(item)
        explicit = _extract_explicit_message_id(item)
        if explicit:
            norm = normalize_message(item)
        else:
            occ = occ_counts.get(sig, 0)
            occ_counts[sig] = occ + 1
            norm = normalize_message(item, occurrence=occ)
        mid = norm["message_id"]
        if mid in by_id:
            idx = by_id[mid]
            result[idx] = _merge_single_message(result[idx], norm)
        else:
            by_id[mid] = len(result)
            result.append(norm)
    return result


def normalize_tab(tab: dict[str, Any], *, default_ts: str = "") -> dict[str, Any]:
    """Return a normalized copy of a chat tab preserving all legacy fields."""
    out = copy.deepcopy(tab)
    raw_id = out.get("id")
    tab_id = raw_id.strip() if isinstance(raw_id, str) and raw_id.strip() else ""
    if not tab_id:
        digest = hashlib.sha256(
            json.dumps(out, sort_keys=True, default=str).encode("utf-8")
        ).hexdigest()[:16]
        tab_id = f"tab-{digest}"
    out["id"] = tab_id

    raw_name = out.get("name")
    if not isinstance(raw_name, str) or not raw_name.strip():
        alt = out.get("title")
        out["name"] = alt.strip() if isinstance(alt, str) and alt.strip() else "New Chat"

    out["archived"] = bool(out.get("archived", False))

    raw_deleted = out.get("deleted_message_ids")
    if raw_deleted is None:
        raw_deleted = out.get("deletedMessageIds")
    deleted_msgs = normalize_tombstones(raw_deleted, default_ts=default_ts)
    out.pop("deletedMessageIds", None)
    out["deleted_message_ids"] = deleted_msgs

    msgs = _normalize_message_list(out.get("messages"))
    if deleted_msgs:
        msgs = [m for m in msgs if m["message_id"] not in deleted_msgs]
    out["messages"] = msgs

    try:
        rev = int(out.get("revision") or 0)
    except (TypeError, ValueError):
        rev = 0
    out["revision"] = max(0, rev)
    return out


def _effective_timestamps(messages: list[dict[str, Any]]) -> dict[str, float]:
    """Assign a monotonic effective timestamp per message for chronological sorting.

    Messages with explicit timestamps use their own timestamp. Untimestamped
    messages inherit the previous message's effective timestamp so they are
    never pulled backward before an earlier timestamped message.
    """
    eff: dict[str, float] = {}
    last_ts = 0.0
    for msg in messages:
        ts = _parse_iso_ts(msg.get("timestamp") or msg.get("created_at"))
        if ts > 0.0:
            last_ts = ts
            eff[msg["message_id"]] = ts
        else:
            eff[msg["message_id"]] = last_ts
    return eff


def _merge_messages(
    existing_msgs: list[dict[str, Any]],
    incoming_msgs: list[dict[str, Any]],
    deleted_message_ids: dict[str, str],
) -> list[dict[str, Any]]:
    """Deterministically merge two normalized message lists honoring tombstones."""
    ex_filtered = [m for m in existing_msgs if m["message_id"] not in deleted_message_ids]
    in_filtered = [m for m in incoming_msgs if m["message_id"] not in deleted_message_ids]

    ex_eff = _effective_timestamps(ex_filtered)
    in_eff = _effective_timestamps(in_filtered)

    merged_by_id: dict[str, dict[str, Any]] = {}
    order: list[str] = []

    for msg in ex_filtered:
        mid = msg["message_id"]
        merged_by_id[mid] = copy.deepcopy(msg)
        order.append(mid)

    for msg in in_filtered:
        mid = msg["message_id"]
        if mid in merged_by_id:
            merged_by_id[mid] = _merge_single_message(merged_by_id[mid], msg)
        else:
            merged_by_id[mid] = copy.deepcopy(msg)
            order.append(mid)

    # Sort chronologically when timestamps exist while keeping exact insertion order
    # as tie-breaker so untimestamped conversations stay in stable relative order.
    has_any_ts = any(
        _parse_iso_ts(merged_by_id[mid].get("timestamp") or merged_by_id[mid].get("created_at")) > 0.0
        for mid in order
    )
    if not has_any_ts:
        return [merged_by_id[mid] for mid in order]

    def _sort_key(pair: tuple[int, str]) -> tuple[float, int]:
        idx, mid = pair
        msg = merged_by_id[mid]
        direct_ts = _parse_iso_ts(msg.get("timestamp") or msg.get("created_at"))
        if direct_ts > 0.0:
            eff_ts = direct_ts
        else:
            eff_ts = max(ex_eff.get(mid, 0.0), in_eff.get(mid, 0.0))
        return (eff_ts, idx)

    sorted_pairs = sorted(enumerate(order), key=_sort_key)
    return [merged_by_id[mid] for _, mid in sorted_pairs]


def _tab_updated_iso(tab: dict[str, Any]) -> str:
    return _pick_newer_iso(tab.get("updatedAt"), tab.get("updated_at"))


def _tab_recency_score(tab: dict[str, Any], index: int) -> tuple[float, int, int]:
    """Compute a recency tuple used when enforcing max_tabs."""
    tab_ts = max(
        _parse_iso_ts(tab.get("updatedAt")),
        _parse_iso_ts(tab.get("updated_at")),
        _parse_iso_ts(tab.get("created_at")),
    )
    msg_ts = max(
        (
            _parse_iso_ts(m.get("timestamp") or m.get("created_at"))
            for m in tab.get("messages", [])
        ),
        default=0.0,
    )
    best_ts = max(tab_ts, msg_ts)
    try:
        rev = int(tab.get("revision") or 0)
    except (TypeError, ValueError):
        rev = 0
    return (best_ts, rev, index)


def _tab_semantic_snapshot(tab: dict[str, Any]) -> dict[str, Any]:
    """Return tab dict excluding volatile revision and timestamp metadata for change detection."""
    return {
        k: v
        for k, v in tab.items()
        if k not in ("revision", "updatedAt", "updated_at")
    }


def _merge_single_tab(
    existing_tab: dict[str, Any],
    incoming_tab: dict[str, Any],
    *,
    now_iso: str,
    incoming_archived_explicit: bool = True,
    incoming_revision_explicit: bool = False,
) -> tuple[dict[str, Any], bool]:
    """Merge an incoming tab into an existing tab. Returns (merged_tab, changed)."""
    merged_deleted_msgs = merge_tombstones(
        existing_tab.get("deleted_message_ids", {}),
        incoming_tab.get("deleted_message_ids", {}),
    )
    merged_messages = _merge_messages(
        existing_tab.get("messages", []),
        incoming_tab.get("messages", []),
        merged_deleted_msgs,
    )

    merged = copy.deepcopy(existing_tab)
    for k, v in incoming_tab.items():
        if k in ("id", "messages", "deleted_message_ids", "revision", "name", "archived", "updatedAt", "updated_at"):
            continue
        if v is not None:
            merged[k] = copy.deepcopy(v)

    ex_rev = int(existing_tab.get("revision") or 0)
    in_rev = int(incoming_tab.get("revision") or 0)

    # Merge archived flag: newer revision wins; on tie (or omitted revision),
    # honor an explicit incoming boolean while preserving existing state otherwise.
    ex_archived = bool(existing_tab.get("archived", False))
    in_archived = bool(incoming_tab.get("archived", False))
    if incoming_revision_explicit:
        if in_rev >= ex_rev:
            merged["archived"] = in_archived if incoming_archived_explicit else ex_archived
        else:
            merged["archived"] = ex_archived
    else:
        merged["archived"] = in_archived if incoming_archived_explicit else ex_archived

    # Merge tab name without clobbering a real title with a generic placeholder
    # or letting an older-revision snapshot overwrite a newer rename.
    ex_name = str(existing_tab.get("name") or "").strip()
    in_name = str(incoming_tab.get("name") or "").strip()
    if in_name and in_name != ex_name:
        if not ex_name or ex_name == "New Chat":
            merged["name"] = in_name
        elif in_name != "New Chat" and (not incoming_revision_explicit or in_rev >= ex_rev):
            merged["name"] = in_name

    merged["messages"] = merged_messages
    merged["deleted_message_ids"] = merged_deleted_msgs

    changed = _tab_semantic_snapshot(merged) != _tab_semantic_snapshot(existing_tab)
    if changed:
        merged["revision"] = max(ex_rev, in_rev) + 1
        ex_updated = _tab_updated_iso(existing_tab)
        in_updated = _tab_updated_iso(incoming_tab)
        best_updated = _pick_newer_iso(ex_updated, in_updated) or now_iso
        if "updatedAt" in existing_tab or "updatedAt" in incoming_tab:
            merged["updatedAt"] = best_updated
        if "updated_at" in existing_tab or "updated_at" in incoming_tab:
            merged["updated_at"] = best_updated
    else:
        merged["revision"] = ex_rev
    return merged, changed


def _extract_active_tab_id(payload: dict[str, Any]) -> str:
    for key in ("active_tab_id", "activeTabId"):
        val = payload.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return ""


def _extract_deleted_tab_ids(payload: dict[str, Any], *, default_ts: str) -> dict[str, str]:
    raw = payload.get("deleted_tab_ids")
    if raw is None:
        raw = payload.get("deletedTabIds")
    return normalize_tombstones(raw, default_ts=default_ts)


def merge_chat_history(
    existing: Optional[dict[str, Any]],
    incoming: Optional[dict[str, Any]],
    *,
    max_tabs: int = DEFAULT_MAX_TABS,
) -> dict[str, Any]:
    """Deterministically merge incoming chat history into existing store state.

    Guarantees:
      - Tabs created on another device are preserved instead of overwritten.
      - Explicit deleted_tab_ids and per-tab deleted_message_ids tombstones
        prevent stale clients from resurrecting deleted tabs or messages.
      - Messages within the same tab merge deterministically by message_id.
      - max_tabs keeps the most recently updated tabs plus the active tab.
      - Per-tab revision and top-level revision increment monotonically when
        changes occur, and stay stable on identical retries.
      - Legacy callers sending {"tabs": [...], "activeTabId": "..."} without
        revisions or tombstones remain fully supported.
    """
    now_iso = utc_now_iso()
    ex = existing if isinstance(existing, dict) else {}
    inc = incoming if isinstance(incoming, dict) else {}

    ex_deleted_tabs = _extract_deleted_tab_ids(ex, default_ts=now_iso)
    in_deleted_tabs = _extract_deleted_tab_ids(inc, default_ts=now_iso)
    deleted_tab_ids = merge_tombstones(ex_deleted_tabs, in_deleted_tabs)

    raw_ex_tabs = ex.get("tabs") if isinstance(ex.get("tabs"), list) else []
    raw_in_tabs = inc.get("tabs") if isinstance(inc.get("tabs"), list) else []

    ex_tabs_norm: list[dict[str, Any]] = []
    ex_by_id: dict[str, dict[str, Any]] = {}
    for raw_t in raw_ex_tabs:
        if not isinstance(raw_t, dict):
            continue
        t = normalize_tab(raw_t, default_ts=now_iso)
        if t["id"] in deleted_tab_ids:
            continue
        if t["id"] not in ex_by_id:
            ex_by_id[t["id"]] = t
            ex_tabs_norm.append(t)

    in_tabs_norm: list[dict[str, Any]] = []
    in_by_id: dict[str, dict[str, Any]] = {}
    in_meta_by_id: dict[str, tuple[bool, bool]] = {}
    for raw_t in raw_in_tabs:
        if not isinstance(raw_t, dict):
            continue
        has_archived = "archived" in raw_t and raw_t.get("archived") is not None
        has_rev = "revision" in raw_t and raw_t.get("revision") is not None
        t = normalize_tab(raw_t, default_ts=now_iso)
        if t["id"] in deleted_tab_ids:
            continue
        if t["id"] in in_by_id:
            merged_dup, _ = _merge_single_tab(
                in_by_id[t["id"]],
                t,
                now_iso=now_iso,
                incoming_archived_explicit=has_archived,
                incoming_revision_explicit=has_rev,
            )
            in_by_id[t["id"]] = merged_dup
            prev_arch, prev_rev = in_meta_by_id[t["id"]]
            in_meta_by_id[t["id"]] = (prev_arch or has_archived, prev_rev or has_rev)
        else:
            in_by_id[t["id"]] = t
            in_meta_by_id[t["id"]] = (has_archived, has_rev)
            in_tabs_norm.append(t)

    merged_tabs: list[dict[str, Any]] = []
    any_tab_changed = False

    # Preserve all surviving existing tabs in order, merging incoming updates.
    for ex_tab in ex_tabs_norm:
        tid = ex_tab["id"]
        if tid in in_by_id:
            has_archived, has_rev = in_meta_by_id[tid]
            merged_tab, changed = _merge_single_tab(
                ex_tab,
                in_by_id[tid],
                now_iso=now_iso,
                incoming_archived_explicit=has_archived,
                incoming_revision_explicit=has_rev,
            )
            if changed:
                any_tab_changed = True
            merged_tabs.append(merged_tab)
        else:
            merged_tabs.append(ex_tab)

    # Append brand-new non-deleted tabs from incoming.
    for in_tab in in_tabs_norm:
        tid = in_tab["id"]
        if tid in ex_by_id:
            continue
        new_tab = copy.deepcopy(in_by_id[tid])
        new_tab["revision"] = max(1, int(new_tab.get("revision") or 0))
        merged_tabs.append(new_tab)
        any_tab_changed = True

    # Detect tabs removed by newly added tombstones.
    ex_surviving_before_tombstones = [
        t for t in raw_ex_tabs if isinstance(t, dict) and isinstance(t.get("id"), str) and t["id"].strip()
    ]
    if any(t["id"].strip() in deleted_tab_ids for t in ex_surviving_before_tombstones):
        any_tab_changed = True

    # Resolve active_tab_id before max_tabs trimming so the active tab is protected.
    surviving_ids = {t["id"] for t in merged_tabs}
    in_active = _extract_active_tab_id(inc)
    ex_active = _extract_active_tab_id(ex)

    if in_active and in_active in surviving_ids and in_active not in deleted_tab_ids:
        active_tab_id = in_active
    elif ex_active and ex_active in surviving_ids and ex_active not in deleted_tab_ids:
        active_tab_id = ex_active
    elif merged_tabs:
        active_tab_id = merged_tabs[0]["id"]
    else:
        active_tab_id = ""

    # Gracefully enforce max_tabs by keeping the most recently updated tabs plus active_tab_id.
    if max_tabs and max_tabs > 0 and len(merged_tabs) > max_tabs:
        scored = [
            (_tab_recency_score(tab, idx), idx, tab)
            for idx, tab in enumerate(merged_tabs)
        ]
        scored.sort(key=lambda item: item[0], reverse=True)
        kept = scored[:max_tabs]
        kept_ids = {item[2]["id"] for item in kept}
        if active_tab_id and active_tab_id not in kept_ids:
            active_entry = next((item for item in scored if item[2]["id"] == active_tab_id), None)
            if active_entry is not None:
                kept[-1] = active_entry
                kept_ids = {item[2]["id"] for item in kept}
        # Preserve original relative order among kept tabs for deterministic display.
        kept.sort(key=lambda item: item[1])
        merged_tabs = [item[2] for item in kept]
        any_tab_changed = True

    try:
        ex_rev = max(0, int(ex.get("revision") or 0))
    except (TypeError, ValueError):
        ex_rev = 0
    try:
        in_rev = max(0, int(inc.get("revision") or 0))
    except (TypeError, ValueError):
        in_rev = 0

    top_changed = (
        any_tab_changed
        or active_tab_id != ex_active
        or deleted_tab_ids != ex_deleted_tabs
    )
    revision = (max(ex_rev, in_rev) + 1) if top_changed else max(ex_rev, in_rev)

    return {
        "tabs": merged_tabs,
        "active_tab_id": active_tab_id,
        "revision": revision,
        "deleted_tab_ids": deleted_tab_ids,
    }

