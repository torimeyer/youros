"""Persistent storage for chat tabs and messages.

Stores the user's chat tabs (each with its name, revision, and message list)
on disk so they survive browser localStorage clears, hard refreshes, and
multi-device synchronization. Saves perform an atomic read-merge-write under a
lock so concurrent devices and server-saved replies never clobber each other
and deleted tabs or messages never resurrect.

File format (JSON at ~/.youros/chat_history.json):

    {
      "tabs": [
        {
          "id": "abc-123",
          "name": "First chat",
          "archived": false,
          "revision": 2,
          "deleted_message_ids": {},
          "messages": [
            {"id": "...", "message_id": "...", "role": "user", "content": "hi"},
            ...
          ]
        }
      ],
      "active_tab_id": "abc-123",
      "revision": 2,
      "deleted_tab_ids": {}
    }
"""

from __future__ import annotations

import copy
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import threading
from typing import Any, Optional
import uuid

from services.atomic_io import atomic_write_json
from services.chat_revision import (
    DEFAULT_MAX_TABS,
    deterministic_message_id,
    merge_chat_history,
    normalize_tab,
    normalize_tombstones,
    utc_now_iso,
)
from services.youros_paths import youros_home

CHAT_HISTORY_PATH = youros_home() / "chat_history.json"


def _default_state() -> dict[str, Any]:
    return {"tabs": [], "active_tab_id": ""}


def _derive_tab_title(user_message: Optional[dict[str, Any]]) -> str:
    if not isinstance(user_message, dict):
        return "New Chat"
    content = user_message.get("content", "")
    if not isinstance(content, str):
        return "New Chat"
    text = content.strip()
    if not text:
        return "New Chat"
    return (text[:24] + "...") if len(text) > 24 else text


def _message_has_content(msg: Any) -> bool:
    if not isinstance(msg, dict):
        return False
    content = msg.get("content", "")
    if isinstance(content, str):
        return bool(content.strip())
    if isinstance(content, list):
        return len(content) > 0
    return False


def _normalize_message_model_metadata(msg: dict[str, Any]) -> dict[str, Any]:
    """Normalize and preserve model_id, model_label, and execution_providers on a message."""
    raw_model_id = msg.get("model_id")
    if raw_model_id is None:
        raw_model_id = msg.get("modelId")
    msg.pop("modelId", None)
    if isinstance(raw_model_id, str) and raw_model_id.strip():
        msg["model_id"] = raw_model_id.strip()
    elif "model_id" in msg and not (isinstance(msg["model_id"], str) and msg["model_id"].strip()):
        msg.pop("model_id", None)

    raw_model_label = msg.get("model_label")
    if raw_model_label is None:
        raw_model_label = msg.get("modelLabel")
    msg.pop("modelLabel", None)
    if isinstance(raw_model_label, str) and raw_model_label.strip():
        msg["model_label"] = raw_model_label.strip()
    elif "model_label" in msg and not (isinstance(msg["model_label"], str) and msg["model_label"].strip()):
        msg.pop("model_label", None)

    raw_exec = msg.get("execution_providers")
    if raw_exec is None:
        raw_exec = msg.get("executionProviders")
    msg.pop("executionProviders", None)
    if isinstance(raw_exec, list):
        cleaned_exec = list(
            dict.fromkeys(
                item.strip().lower()
                for item in raw_exec
                if isinstance(item, str) and item.strip()
            )
        )
        if cleaned_exec:
            msg["execution_providers"] = cleaned_exec
        else:
            msg.pop("execution_providers", None)
    elif "execution_providers" in msg:
        msg.pop("execution_providers", None)
    return msg


def _is_bulky_inline_image(val: Any) -> bool:
    if not isinstance(val, str):
        return False
    stripped = val.strip()
    return stripped.startswith("data:") or len(stripped) > 4096


def _strip_inline_base64_images(msg: dict[str, Any]) -> dict[str, Any]:
    """Remove inline base64 image blobs while preserving lightweight image URLs."""
    for single_key in ("imageUrl", "image"):
        val = msg.get(single_key)
        if _is_bulky_inline_image(val):
            msg.pop(single_key, None)
    for list_key in ("images", "imageUrls"):
        raw = msg.get(list_key)
        if isinstance(raw, list):
            kept = [item for item in raw if isinstance(item, str) and item.strip() and not _is_bulky_inline_image(item)]
            if kept:
                msg[list_key] = kept
            else:
                msg.pop(list_key, None)
    return msg


def _normalize_payload_metadata(data: dict[str, Any]) -> dict[str, Any]:
    """Return a shallow copy of history payload with message model metadata normalized."""
    if not isinstance(data, dict) or not isinstance(data.get("tabs"), list):
        return data
    out = copy.deepcopy(data)
    for tab in out.get("tabs", []):
        if not isinstance(tab, dict) or not isinstance(tab.get("messages"), list):
            continue
        for msg in tab["messages"]:
            if isinstance(msg, dict):
                _normalize_message_model_metadata(msg)
                _strip_inline_base64_images(msg)
    return out


def _bump_iso_one_ms(iso_ts: str) -> str:
    """Return an ISO timestamp at least 1ms after iso_ts for deterministic ordering."""
    raw = iso_ts.strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        now_dt = datetime.now(timezone.utc)
        target = max(now_dt, dt + timedelta(milliseconds=1))
        return target.isoformat().replace("+00:00", "Z")
    except (ValueError, TypeError):
        return utc_now_iso()


def _format_state(state: dict[str, Any]) -> dict[str, Any]:
    """Preserve minimal shape on a virgin empty store while returning full sync metadata otherwise."""
    tabs = state.get("tabs") if isinstance(state.get("tabs"), list) else []
    active = state.get("active_tab_id") if isinstance(state.get("active_tab_id"), str) else ""
    try:
        revision = max(0, int(state.get("revision") or 0))
    except (TypeError, ValueError):
        revision = 0
    deleted_tabs = state.get("deleted_tab_ids") if isinstance(state.get("deleted_tab_ids"), dict) else {}
    raw_cleared_at = state.get("cleared_at")
    cleared_at = raw_cleared_at.strip() if isinstance(raw_cleared_at, str) and raw_cleared_at.strip() else ""
    if not tabs and not active and revision == 0 and not deleted_tabs and not cleared_at:
        return {"tabs": [], "active_tab_id": ""}
    out: dict[str, Any] = {
        "tabs": tabs,
        "active_tab_id": active,
        "revision": revision,
        "deleted_tab_ids": deleted_tabs,
    }
    if cleared_at:
        out["cleared_at"] = cleared_at
    return out


class ChatHistoryStore:
    def __init__(self, path: Path = CHAT_HISTORY_PATH):
        self._path = path
        self._lock = threading.RLock()
        self._ensure_exists()

    def _ensure_exists(self):
        self._path.parent.mkdir(parents=True, exist_ok=True)
        if not self._path.exists():
            atomic_write_json(self._path, _default_state())

    def _read_normalized_unlocked(self) -> dict[str, Any]:
        try:
            data = json.loads(self._path.read_text())
        except (json.JSONDecodeError, OSError):
            return {"tabs": [], "active_tab_id": "", "revision": 0, "deleted_tab_ids": {}}
        if not isinstance(data, dict):
            return {"tabs": [], "active_tab_id": "", "revision": 0, "deleted_tab_ids": {}}

        deleted_tabs = normalize_tombstones(
            data.get("deleted_tab_ids") if data.get("deleted_tab_ids") is not None else data.get("deletedTabIds")
        )
        raw_tabs = data.get("tabs")
        tabs: list[dict[str, Any]] = []
        if isinstance(raw_tabs, list):
            for raw_t in raw_tabs:
                if not isinstance(raw_t, dict):
                    continue
                norm = normalize_tab(raw_t)
                if norm["id"] in deleted_tabs:
                    continue
                for msg in norm.get("messages", []):
                    if isinstance(msg, dict):
                        _normalize_message_model_metadata(msg)
                tabs.append(norm)

        active = data.get("active_tab_id")
        if not isinstance(active, str):
            alt_active = data.get("activeTabId")
            active = alt_active if isinstance(alt_active, str) else ""
        if active in deleted_tabs:
            active = tabs[0]["id"] if tabs else ""

        try:
            revision = max(0, int(data.get("revision") or 0))
        except (TypeError, ValueError):
            revision = 0

        raw_cleared_at = data.get("cleared_at")
        if not isinstance(raw_cleared_at, str) or not raw_cleared_at.strip():
            alt_cleared_at = data.get("clearedAt")
            raw_cleared_at = alt_cleared_at if isinstance(alt_cleared_at, str) else ""
        cleared_at = raw_cleared_at.strip() if isinstance(raw_cleared_at, str) and raw_cleared_at.strip() else ""

        state: dict[str, Any] = {
            "tabs": tabs,
            "active_tab_id": active,
            "revision": revision,
            "deleted_tab_ids": deleted_tabs,
        }
        if cleared_at:
            state["cleared_at"] = cleared_at
        return state

    def load(self) -> dict[str, Any]:
        with self._lock:
            state = self._read_normalized_unlocked()
            return _format_state(state)

    def save(self, data: dict[str, Any], *, max_tabs: int = DEFAULT_MAX_TABS) -> dict[str, Any]:
        with self._lock:
            existing = _normalize_payload_metadata(self._read_normalized_unlocked())
            normalized_in = _normalize_payload_metadata(data)
            merged = merge_chat_history(existing, normalized_in, max_tabs=max_tabs)
            if existing.get("cleared_at"):
                merged["cleared_at"] = existing["cleared_at"]
            payload = _format_state(merged)
            atomic_write_json(self._path, payload)
            return payload

    def save_chat_history(self, data: dict[str, Any], *, max_tabs: int = DEFAULT_MAX_TABS) -> dict[str, Any]:
        return self.save(data, max_tabs=max_tabs)

    def append_server_turn(
        self,
        tab_id: str,
        user_message: Optional[dict[str, Any]],
        assistant_message: dict[str, Any],
        *,
        model: Optional[str] = None,
        title: Optional[str] = None,
        max_tabs: int = DEFAULT_MAX_TABS,
    ) -> dict[str, Any]:
        """Atomically persist a completed or partial server-side turn for tab_id.

        Creates the tab when it does not yet exist, deduplicates retries by
        message_id, bumps the tab revision on change, and honors delete
        tombstones so a deleted tab is never resurrected by a late reply.
        """
        effective_tab_id = (tab_id or "").strip() or "default"
        with self._lock:
            existing = self._read_normalized_unlocked()
            if effective_tab_id in existing.get("deleted_tab_ids", {}):
                return _format_state(existing)

            if not _message_has_content(assistant_message):
                return _format_state(existing)

            existing_tab = next(
                (t for t in existing.get("tabs", []) if t.get("id") == effective_tab_id),
                None,
            )
            existing_msgs = existing_tab.get("messages", []) if existing_tab else []
            now_iso = utc_now_iso()
            turn_messages: list[dict[str, Any]] = []
            user_ts = ""

            if _message_has_content(user_message):
                u_copy = copy.deepcopy(user_message)
                u_copy["role"] = u_copy.get("role") or "user"
                # Drop bulky inline base64 images before persisting to history.
                u_copy.pop("imageUrl", None)
                u_copy.pop("image", None)
                _strip_inline_base64_images(u_copy)
                explicit_uid = ""
                for key in ("message_id", "id"):
                    val = u_copy.get(key)
                    if isinstance(val, str) and val.strip():
                        explicit_uid = val.strip()
                        break
                if not explicit_uid:
                    # Reuse the ID of an identical trailing user message if already stored,
                    # otherwise derive a deterministic ID for this occurrence.
                    if (
                        existing_msgs
                        and existing_msgs[-1].get("role") == "user"
                        and existing_msgs[-1].get("content") == u_copy.get("content")
                    ):
                        explicit_uid = existing_msgs[-1]["message_id"]
                    else:
                        same_count = sum(
                            1
                            for m in existing_msgs
                            if m.get("role") == u_copy["role"] and m.get("content") == u_copy.get("content")
                        )
                        explicit_uid = deterministic_message_id(u_copy, occurrence=same_count)
                u_copy["id"] = explicit_uid
                u_copy["message_id"] = explicit_uid
                if not (isinstance(u_copy.get("timestamp"), str) and u_copy["timestamp"].strip()):
                    u_copy["timestamp"] = now_iso
                user_ts = u_copy["timestamp"]
                turn_messages.append(u_copy)

            a_copy = copy.deepcopy(assistant_message)
            a_copy["role"] = "assistant"
            a_copy["server_saved"] = True
            if model and not a_copy.get("model"):
                a_copy["model"] = model
            _normalize_message_model_metadata(a_copy)
            explicit_aid = ""
            for key in ("message_id", "id"):
                val = a_copy.get(key)
                if isinstance(val, str) and val.strip():
                    explicit_aid = val.strip()
                    break
            if not explicit_aid:
                turn_id = a_copy.get("turn_id")
                if isinstance(turn_id, str) and turn_id.strip():
                    explicit_aid = f"srv-{turn_id.strip()}"
                else:
                    explicit_aid = f"srv-{uuid.uuid4().hex[:16]}"
            a_copy["id"] = explicit_aid
            a_copy["message_id"] = explicit_aid
            if not (isinstance(a_copy.get("timestamp"), str) and a_copy["timestamp"].strip()):
                a_copy["timestamp"] = _bump_iso_one_ms(user_ts) if user_ts else now_iso
            turn_messages.append(a_copy)

            resolved_name = ""
            if isinstance(title, str) and title.strip():
                resolved_name = title.strip()
            elif existing_tab and existing_tab.get("name") and existing_tab["name"] != "New Chat":
                resolved_name = existing_tab["name"]
            else:
                resolved_name = _derive_tab_title(user_message)

            tab_patch: dict[str, Any] = {
                "id": effective_tab_id,
                "name": resolved_name,
                "archived": bool(existing_tab.get("archived", False)) if existing_tab else False,
                "updatedAt": a_copy["timestamp"],
                "messages": turn_messages,
            }
            active_id = existing.get("active_tab_id") or effective_tab_id
            merged = merge_chat_history(
                existing,
                {"tabs": [tab_patch], "active_tab_id": active_id},
                max_tabs=max_tabs,
            )
            if existing.get("cleared_at"):
                merged["cleared_at"] = existing["cleared_at"]
            payload = _format_state(merged)
            atomic_write_json(self._path, payload)
            return payload

    def delete_tab_tombstone(
        self,
        tab_id: str,
        *,
        deleted_at: Optional[str] = None,
        max_tabs: int = DEFAULT_MAX_TABS,
    ) -> dict[str, Any]:
        """Record an explicit tombstone for a deleted tab so stale clients cannot resurrect it."""
        tid = (tab_id or "").strip()
        if not tid:
            return self.load()
        ts = deleted_at or utc_now_iso()
        with self._lock:
            existing = self._read_normalized_unlocked()
            merged = merge_chat_history(
                existing,
                {"tabs": [], "deleted_tab_ids": {tid: ts}},
                max_tabs=max_tabs,
            )
            if existing.get("cleared_at"):
                merged["cleared_at"] = existing["cleared_at"]
            payload = _format_state(merged)
            atomic_write_json(self._path, payload)
            return payload

    def delete_message_tombstone(
        self,
        tab_id: str,
        message_id: str,
        *,
        deleted_at: Optional[str] = None,
        max_tabs: int = DEFAULT_MAX_TABS,
    ) -> dict[str, Any]:
        """Record an explicit per-tab message tombstone so stale clients cannot resurrect it."""
        tid = (tab_id or "").strip()
        mid = (message_id or "").strip()
        if not tid or not mid:
            return self.load()
        ts = deleted_at or utc_now_iso()
        with self._lock:
            existing = self._read_normalized_unlocked()
            if tid in existing.get("deleted_tab_ids", {}):
                return _format_state(existing)
            existing_tab = next((t for t in existing.get("tabs", []) if t.get("id") == tid), None)
            if existing_tab is None:
                return _format_state(existing)
            tab_patch = {
                "id": tid,
                "name": existing_tab.get("name", "New Chat"),
                "archived": bool(existing_tab.get("archived", False)),
                "messages": [],
                "deleted_message_ids": {mid: ts},
            }
            merged = merge_chat_history(
                existing,
                {"tabs": [tab_patch]},
                max_tabs=max_tabs,
            )
            if existing.get("cleared_at"):
                merged["cleared_at"] = existing["cleared_at"]
            payload = _format_state(merged)
            atomic_write_json(self._path, payload)
            return payload

    def get_prior_messages(self, current_tab_id: str = "", limit: int = 10) -> list[dict[str, str]]:
        """Each chat tab is fully isolated with no cross-tab context injection.

        Tabs behave like separate sessions with no shared state and no leakage.
        Always returns [] so build_memory_context is a no-op and a new tab
        never sees messages from a different tab.
        """
        return []

    def clear(self) -> dict[str, Any]:
        """Clear all saved tabs and tombstone every cleared tab so stale devices cannot resurrect them."""
        with self._lock:
            existing = self._read_normalized_unlocked()
            now_iso = _bump_iso_one_ms(existing["cleared_at"]) if existing.get("cleared_at") else utc_now_iso()
            new_tombstones: dict[str, str] = {}
            for tab in existing.get("tabs", []):
                tid = tab.get("id") if isinstance(tab, dict) else None
                if isinstance(tid, str) and tid.strip():
                    new_tombstones[tid.strip()] = now_iso
            merged = merge_chat_history(
                existing,
                {"tabs": [], "active_tab_id": "", "deleted_tab_ids": new_tombstones},
            )
            merged["cleared_at"] = now_iso
            payload = _format_state(merged)
            atomic_write_json(self._path, payload)
            return payload


chat_history_store = ChatHistoryStore()


def save_chat_history(data: dict[str, Any], *, max_tabs: int = DEFAULT_MAX_TABS) -> dict[str, Any]:
    """Merge and persist chat history via the module-level store."""
    return chat_history_store.save(data, max_tabs=max_tabs)


def append_server_turn(
    tab_id: str,
    user_message: Optional[dict[str, Any]],
    assistant_message: dict[str, Any],
    *,
    model: Optional[str] = None,
    title: Optional[str] = None,
    max_tabs: int = DEFAULT_MAX_TABS,
) -> dict[str, Any]:
    """Atomically append a server-saved turn via the module-level store."""
    return chat_history_store.append_server_turn(
        tab_id,
        user_message,
        assistant_message,
        model=model,
        title=title,
        max_tabs=max_tabs,
    )


def delete_tab_tombstone(
    tab_id: str,
    *,
    deleted_at: Optional[str] = None,
    max_tabs: int = DEFAULT_MAX_TABS,
) -> dict[str, Any]:
    """Record a deleted-tab tombstone via the module-level store."""
    return chat_history_store.delete_tab_tombstone(
        tab_id,
        deleted_at=deleted_at,
        max_tabs=max_tabs,
    )


def delete_message_tombstone(
    tab_id: str,
    message_id: str,
    *,
    deleted_at: Optional[str] = None,
    max_tabs: int = DEFAULT_MAX_TABS,
) -> dict[str, Any]:
    """Record a deleted-message tombstone via the module-level store."""
    return chat_history_store.delete_message_tombstone(
        tab_id,
        message_id,
        deleted_at=deleted_at,
        max_tabs=max_tabs,
    )

