"""Tests for Pre-Flight #4: server-saved chat replies and delete-safe multi-device sync."""
from __future__ import annotations

import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Optional
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import WebSocketDisconnect
from starlette.websockets import WebSocketState


class _AsyncFakeWS:
    def __init__(self) -> None:
        self.inbox: asyncio.Queue[Optional[dict[str, Any]]] = asyncio.Queue()
        self.sent: list[dict[str, Any]] = []
        self.client_state = WebSocketState.CONNECTED

    async def accept(self) -> None:
        pass

    async def receive_json(self) -> dict[str, Any]:
        item = await self.inbox.get()
        if item is None:
            self.client_state = WebSocketState.DISCONNECTED
            raise WebSocketDisconnect()
        return item

    async def send_json(self, data: dict[str, Any]) -> None:
        if self.client_state == WebSocketState.DISCONNECTED:
            raise RuntimeError("Cannot call send once a close message has been sent.")
        self.sent.append(data)

    async def close(self) -> None:
        pass


def _router_patches(chat_router, fake_call_model, store):
    return [
        patch.object(chat_router, "call_model", new=fake_call_model),
        patch.object(chat_router, "chat_history_store", store),
        patch("routers.chat._resolve_chat_backend", AsyncMock(return_value="anthropic_api")),
        patch("routers.chat._send_backend_active", AsyncMock()),
        patch("routers.chat._handle_memory_trigger", AsyncMock()),
        patch("routers.chat.build_baseline_context", AsyncMock(return_value="")),
        patch("routers.chat.build_memory_context", AsyncMock(return_value=[])),
        patch("routers.chat.context_provider.build", AsyncMock(return_value="")),
    ]


class TestExistingChatRevisionExports:
    """Existing session-fingerprinting helpers in chat_revision stay intact."""

    def test_fingerprint_helpers_remain_available(self):
        from services import chat_revision

        chat = [
            {"role": "user", "content": "hi"},
            {"role": "assistant", "model": "claude", "content": "hello"},
            {"role": "user", "content": "next"},
        ]
        fp = chat_revision.fingerprint(chat)
        assert isinstance(fp, str) and len(fp) == 64
        assert chat_revision.before_newest(chat) == chat_revision.fingerprint(chat[:-1])
        assert chat_revision.after_reply(chat, "claude", "answer") == chat_revision.fingerprint(
            [*chat, {"role": "assistant", "model": "claude", "content": "answer"}]
        )
        token = chat_revision.current_chat.set(chat)
        try:
            assert chat_revision.current_chat.get() == chat
        finally:
            chat_revision.current_chat.reset(token)


class TestMergeChatHistoryEngine:
    """Unit tests for deterministic delete-safe merge_chat_history."""

    def test_two_devices_adding_different_tabs_preserves_both(self):
        from services.chat_revision import merge_chat_history

        initial = {"tabs": [], "active_tab_id": ""}
        device_a = {
            "tabs": [
                {
                    "id": "tab-mac",
                    "name": "Mac work",
                    "updatedAt": "2026-12-25T10:00:00Z",
                    "messages": [
                        {
                            "message_id": "m-mac-1",
                            "role": "user",
                            "content": "Plan release",
                            "timestamp": "2026-12-25T10:00:00Z",
                        }
                    ],
                }
            ],
            "active_tab_id": "tab-mac",
        }
        after_a = merge_chat_history(initial, device_a)
        assert after_a["revision"] == 1
        assert [t["id"] for t in after_a["tabs"]] == ["tab-mac"]
        assert after_a["tabs"][0]["revision"] == 1

        # Device B did not know about tab-mac yet and saves its own tab.
        device_b = {
            "tabs": [
                {
                    "id": "tab-iphone",
                    "name": "Phone note",
                    "updatedAt": "2026-12-25T10:01:00Z",
                    "messages": [
                        {
                            "message_id": "m-phone-1",
                            "role": "user",
                            "content": "Buy milk",
                            "timestamp": "2026-12-25T10:01:00Z",
                        }
                    ],
                }
            ],
            "active_tab_id": "tab-iphone",
        }
        after_b = merge_chat_history(after_a, device_b)
        tab_ids = {t["id"] for t in after_b["tabs"]}
        assert tab_ids == {"tab-mac", "tab-iphone"}
        assert after_b["revision"] == 2
        assert after_b["active_tab_id"] == "tab-iphone"

    def test_two_devices_messaging_same_tab_merges_and_deduplicates(self):
        from services.chat_revision import merge_chat_history

        base = merge_chat_history(
            {},
            {
                "tabs": [
                    {
                        "id": "tab-shared",
                        "name": "Shared thread",
                        "updatedAt": "2026-12-25T10:00:00Z",
                        "messages": [
                            {
                                "id": "m1",
                                "role": "user",
                                "content": "Hello",
                                "timestamp": "2026-12-25T10:00:00Z",
                            },
                            {
                                "id": "m2",
                                "role": "assistant",
                                "content": "Hi there",
                                "timestamp": "2026-12-25T10:00:05Z",
                            },
                        ],
                    }
                ],
                "active_tab_id": "tab-shared",
            },
        )

        # Device A adds m3 at 10:00:10.
        after_a = merge_chat_history(
            base,
            {
                "tabs": [
                    {
                        "id": "tab-shared",
                        "name": "Shared thread",
                        "updatedAt": "2026-12-25T10:00:10Z",
                        "messages": [
                            {
                                "id": "m1",
                                "role": "user",
                                "content": "Hello",
                                "timestamp": "2026-12-25T10:00:00Z",
                            },
                            {
                                "id": "m2",
                                "role": "assistant",
                                "content": "Hi there",
                                "timestamp": "2026-12-25T10:00:05Z",
                            },
                            {
                                "id": "m3",
                                "role": "user",
                                "content": "From Mac",
                                "timestamp": "2026-12-25T10:00:10Z",
                            },
                        ],
                    }
                ],
                "active_tab_id": "tab-shared",
            },
        )

        # Device B (stale, missing m3) adds m4 at 10:00:08 and retries m2.
        after_b = merge_chat_history(
            after_a,
            {
                "tabs": [
                    {
                        "id": "tab-shared",
                        "name": "Shared thread",
                        "updatedAt": "2026-12-25T10:00:08Z",
                        "messages": [
                            {
                                "id": "m1",
                                "role": "user",
                                "content": "Hello",
                                "timestamp": "2026-12-25T10:00:00Z",
                            },
                            {
                                "id": "m2",
                                "role": "assistant",
                                "content": "Hi there",
                                "timestamp": "2026-12-25T10:00:05Z",
                            },
                            {
                                "id": "m4",
                                "role": "user",
                                "content": "From iPhone",
                                "timestamp": "2026-12-25T10:00:08Z",
                            },
                        ],
                    }
                ],
                "active_tab_id": "tab-shared",
            },
        )

        msgs = after_b["tabs"][0]["messages"]
        assert [m["message_id"] for m in msgs] == ["m1", "m2", "m4", "m3"]
        assert len(msgs) == 4
        assert after_b["tabs"][0]["revision"] > after_a["tabs"][0]["revision"]

        # Saving identical state again does not bump tab revision or duplicate messages.
        rev_before = after_b["tabs"][0]["revision"]
        top_rev_before = after_b["revision"]
        after_retry = merge_chat_history(after_b, after_b)
        assert len(after_retry["tabs"][0]["messages"]) == 4
        assert after_retry["tabs"][0]["revision"] == rev_before
        assert after_retry["revision"] == top_rev_before

    def test_deleted_tab_tombstone_prevents_stale_resurrection(self):
        from services.chat_revision import merge_chat_history

        initial = merge_chat_history(
            {},
            {
                "tabs": [
                    {"id": "tab-1", "name": "Keep me", "messages": [{"id": "m1", "role": "user", "content": "a"}]},
                    {"id": "tab-2", "name": "Delete me", "messages": [{"id": "m2", "role": "user", "content": "b"}]},
                ],
                "active_tab_id": "tab-2",
            },
        )

        # Device A deletes tab-2 with an explicit tombstone.
        after_delete = merge_chat_history(
            initial,
            {
                "tabs": [{"id": "tab-1", "name": "Keep me", "messages": [{"id": "m1", "role": "user", "content": "a"}]}],
                "active_tab_id": "tab-1",
                "deleted_tab_ids": {"tab-2": "2026-12-25T11:00:00Z"},
            },
        )
        assert [t["id"] for t in after_delete["tabs"]] == ["tab-1"]
        assert "tab-2" in after_delete["deleted_tab_ids"]

        # Stale Device B still has tab-2 and tries to save it as active.
        stale_b = {
            "tabs": [
                {"id": "tab-1", "name": "Keep me", "messages": [{"id": "m1", "role": "user", "content": "a"}]},
                {"id": "tab-2", "name": "Delete me", "messages": [{"id": "m2", "role": "user", "content": "b"}]},
            ],
            "active_tab_id": "tab-2",
        }
        after_stale = merge_chat_history(after_delete, stale_b)
        assert [t["id"] for t in after_stale["tabs"]] == ["tab-1"]
        assert "tab-2" in after_stale["deleted_tab_ids"]
        assert after_stale["active_tab_id"] == "tab-1"

    def test_deleted_message_tombstone_prevents_stale_resurrection(self):
        from services.chat_revision import merge_chat_history

        initial = merge_chat_history(
            {},
            {
                "tabs": [
                    {
                        "id": "tab-1",
                        "name": "Chat",
                        "messages": [
                            {"id": "m1", "role": "user", "content": "first"},
                            {"id": "m2", "role": "user", "content": "oops secret"},
                            {"id": "m3", "role": "user", "content": "third"},
                        ],
                    }
                ],
                "active_tab_id": "tab-1",
            },
        )

        # Device A deletes m2 with a per-tab tombstone.
        after_delete = merge_chat_history(
            initial,
            {
                "tabs": [
                    {
                        "id": "tab-1",
                        "name": "Chat",
                        "messages": [
                            {"id": "m1", "role": "user", "content": "first"},
                            {"id": "m3", "role": "user", "content": "third"},
                        ],
                        "deleted_message_ids": {"m2": "2026-12-25T11:05:00Z"},
                    }
                ],
                "active_tab_id": "tab-1",
            },
        )
        assert [m["message_id"] for m in after_delete["tabs"][0]["messages"]] == ["m1", "m3"]

        # Stale Device B still has m2 and uploads its old snapshot.
        after_stale = merge_chat_history(
            after_delete,
            {
                "tabs": [
                    {
                        "id": "tab-1",
                        "name": "Chat",
                        "messages": [
                            {"id": "m1", "role": "user", "content": "first"},
                            {"id": "m2", "role": "user", "content": "oops secret"},
                            {"id": "m3", "role": "user", "content": "third"},
                            {"id": "m4", "role": "user", "content": "fourth"},
                        ],
                    }
                ],
                "active_tab_id": "tab-1",
            },
        )
        assert [m["message_id"] for m in after_stale["tabs"][0]["messages"]] == ["m1", "m3", "m4"]
        assert "m2" in after_stale["tabs"][0]["deleted_message_ids"]

    def test_max_tabs_keeps_most_recent_and_active_tab(self):
        from services.chat_revision import merge_chat_history

        existing_tabs = [
            {
                "id": f"tab-{i}",
                "name": f"Tab {i}",
                "updatedAt": f"2026-12-25T10:{i:02d}:00Z",
                "messages": [{"id": f"m-{i}", "role": "user", "content": f"msg {i}"}],
            }
            for i in range(10)
        ]
        existing = merge_chat_history({}, {"tabs": existing_tabs, "active_tab_id": "tab-9"})

        # Another device creates a new active tab (11th tab total).
        incoming = {
            "tabs": [
                {
                    "id": "tab-mobile-new",
                    "name": "Fresh iPhone chat",
                    "updatedAt": "2026-12-25T10:30:00Z",
                    "messages": [{"id": "m-mob", "role": "user", "content": "hi from phone"}],
                }
            ],
            "active_tab_id": "tab-mobile-new",
        }
        merged = merge_chat_history(existing, incoming, max_tabs=10)
        ids = {t["id"] for t in merged["tabs"]}
        assert len(merged["tabs"]) == 10
        assert "tab-mobile-new" in ids
        assert "tab-0" not in ids  # Oldest tab dropped, not the new active one.
        assert merged["active_tab_id"] == "tab-mobile-new"

    def test_legacy_camel_case_payload_without_ids_or_revisions(self):
        from services.chat_revision import merge_chat_history

        legacy = {
            "tabs": [
                {
                    "id": "legacy-1",
                    "name": "Legacy",
                    "messages": [
                        {"role": "user", "content": "hello"},
                        {"role": "assistant", "content": "world"},
                    ],
                }
            ],
            "activeTabId": "legacy-1",
        }
        merged = merge_chat_history({}, legacy)
        assert merged["active_tab_id"] == "legacy-1"
        assert merged["revision"] >= 1
        msgs = merged["tabs"][0]["messages"]
        assert len(msgs) == 2
        assert msgs[0]["id"] and msgs[0]["message_id"] == msgs[0]["id"]
        assert msgs[1]["id"] and msgs[1]["message_id"] == msgs[1]["id"]
        assert msgs[0]["message_id"] != msgs[1]["message_id"]

        # Re-merging the same legacy payload without IDs deduplicates deterministically.
        merged_again = merge_chat_history(merged, legacy)
        assert len(merged_again["tabs"][0]["messages"]) == 2

    def test_default_max_tabs_is_25_and_preserves_25_sessions(self):
        from services.chat_revision import DEFAULT_MAX_TABS, merge_chat_history

        assert DEFAULT_MAX_TABS == 25

        tabs_25 = [
            {
                "id": f"tab-{i}",
                "name": f"Session {i}",
                "updatedAt": f"2026-12-25T10:{i:02d}:00Z",
                "messages": [{"id": f"m-{i}", "role": "user", "content": f"msg {i}"}],
            }
            for i in range(25)
        ]
        merged_25 = merge_chat_history({}, {"tabs": tabs_25, "active_tab_id": "tab-24"})
        assert len(merged_25["tabs"]) == 25
        assert {t["id"] for t in merged_25["tabs"]} == {f"tab-{i}" for i in range(25)}

        # Adding a 26th tab drops the oldest non-active tab and retains 25.
        merged_26 = merge_chat_history(
            merged_25,
            {
                "tabs": [
                    {
                        "id": "tab-25",
                        "name": "Session 25",
                        "updatedAt": "2026-12-25T10:30:00Z",
                        "messages": [{"id": "m-25", "role": "user", "content": "msg 25"}],
                    }
                ],
                "active_tab_id": "tab-25",
            },
        )
        ids = {t["id"] for t in merged_26["tabs"]}
        assert len(merged_26["tabs"]) == 25
        assert "tab-25" in ids
        assert "tab-0" not in ids

    def test_archived_flag_merge_revision_precedence_and_ties(self):
        from services.chat_revision import merge_chat_history, normalize_tab

        assert normalize_tab({"id": "t-default", "name": "Default"})["archived"] is False
        assert normalize_tab({"id": "t-arch", "name": "Old", "archived": True})["archived"] is True

        existing = {
            "tabs": [
                {
                    "id": "tab-1",
                    "name": "Project",
                    "archived": True,
                    "revision": 3,
                    "messages": [{"id": "m1", "role": "user", "content": "hi"}],
                }
            ],
            "active_tab_id": "tab-1",
            "revision": 3,
        }

        # Stale incoming revision cannot unarchive a newer archived tab.
        stale = merge_chat_history(
            existing,
            {
                "tabs": [
                    {
                        "id": "tab-1",
                        "name": "Project",
                        "archived": False,
                        "revision": 1,
                        "messages": [{"id": "m1", "role": "user", "content": "hi"}],
                    }
                ],
                "active_tab_id": "tab-1",
            },
        )
        assert stale["tabs"][0]["archived"] is True

        # Newer incoming revision wins.
        newer = merge_chat_history(
            existing,
            {
                "tabs": [
                    {
                        "id": "tab-1",
                        "name": "Project",
                        "archived": False,
                        "revision": 5,
                        "messages": [{"id": "m1", "role": "user", "content": "hi"}],
                    }
                ],
                "active_tab_id": "tab-1",
            },
        )
        assert newer["tabs"][0]["archived"] is False

        # Tied revision honors explicit incoming archived boolean.
        tie_unarchive = merge_chat_history(
            existing,
            {
                "tabs": [
                    {
                        "id": "tab-1",
                        "name": "Project",
                        "archived": False,
                        "revision": 3,
                        "messages": [{"id": "m1", "role": "user", "content": "hi"}],
                    }
                ],
                "active_tab_id": "tab-1",
            },
        )
        assert tie_unarchive["tabs"][0]["archived"] is False

        # Tied revision with omitted archived key preserves existing archived=True.
        tie_omitted = merge_chat_history(
            existing,
            {
                "tabs": [
                    {
                        "id": "tab-1",
                        "name": "Project",
                        "revision": 3,
                        "messages": [{"id": "m1", "role": "user", "content": "hi"}],
                    }
                ],
                "active_tab_id": "tab-1",
            },
        )
        assert tie_omitted["tabs"][0]["archived"] is True

    def test_custom_renamed_title_survives_merge_and_new_chat_never_clobbers(self):
        from services.chat_revision import merge_chat_history

        existing = merge_chat_history(
            {},
            {
                "tabs": [
                    {
                        "id": "tab-rename",
                        "name": "Trip Planning",
                        "revision": 3,
                        "messages": [{"id": "m1", "role": "user", "content": "flights"}],
                    }
                ],
                "active_tab_id": "tab-rename",
            },
        )

        # Incoming "New Chat" placeholder must never overwrite a custom renamed title.
        after_placeholder = merge_chat_history(
            existing,
            {
                "tabs": [
                    {
                        "id": "tab-rename",
                        "name": "New Chat",
                        "revision": 4,
                        "messages": [{"id": "m1", "role": "user", "content": "flights"}],
                    }
                ],
                "active_tab_id": "tab-rename",
            },
        )
        assert after_placeholder["tabs"][0]["name"] == "Trip Planning"

        # Older revision snapshot with an old title must not overwrite a newer rename.
        after_stale_title = merge_chat_history(
            existing,
            {
                "tabs": [
                    {
                        "id": "tab-rename",
                        "name": "Old Auto Title",
                        "revision": 1,
                        "messages": [{"id": "m1", "role": "user", "content": "flights"}],
                    }
                ],
                "active_tab_id": "tab-rename",
            },
        )
        assert after_stale_title["tabs"][0]["name"] == "Trip Planning"


class TestChatHistoryStoreIntegration:
    """Integration tests for ChatHistoryStore merge, locking, tombstones, and append_server_turn."""

    def test_concurrent_saves_do_not_clobber_tabs(self, tmp_path):
        from services.chat_history_store import ChatHistoryStore

        store = ChatHistoryStore(tmp_path / "chat_history.json")

        def save_device(idx: int) -> None:
            store.save(
                {
                    "tabs": [
                        {
                            "id": f"tab-dev-{idx}",
                            "name": f"Device {idx}",
                            "updatedAt": f"2026-12-25T12:{idx:02d}:00Z",
                            "messages": [{"id": f"m-{idx}", "role": "user", "content": f"hello {idx}"}],
                        }
                    ],
                    "active_tab_id": f"tab-dev-{idx}",
                }
            )

        with ThreadPoolExecutor(max_workers=6) as pool:
            futures = [pool.submit(save_device, i) for i in range(6)]
            for f in futures:
                f.result()

        loaded = store.load()
        assert {t["id"] for t in loaded["tabs"]} == {f"tab-dev-{i}" for i in range(6)}

    def test_delete_tab_tombstone_and_stale_save(self, tmp_path):
        from services.chat_history_store import ChatHistoryStore

        store = ChatHistoryStore(tmp_path / "chat_history.json")
        store.save(
            {
                "tabs": [
                    {"id": "tab-a", "name": "A", "messages": [{"id": "m1", "role": "user", "content": "one"}]},
                    {"id": "tab-b", "name": "B", "messages": [{"id": "m2", "role": "user", "content": "two"}]},
                ],
                "active_tab_id": "tab-a",
            }
        )

        after_del = store.delete_tab_tombstone("tab-a")
        assert [t["id"] for t in after_del["tabs"]] == ["tab-b"]
        assert "tab-a" in after_del["deleted_tab_ids"]

        # Stale client saves old two-tab snapshot without tombstones.
        after_stale = store.save(
            {
                "tabs": [
                    {"id": "tab-a", "name": "A", "messages": [{"id": "m1", "role": "user", "content": "one"}]},
                    {"id": "tab-b", "name": "B", "messages": [{"id": "m2", "role": "user", "content": "two"}]},
                ],
                "active_tab_id": "tab-a",
            }
        )
        assert [t["id"] for t in after_stale["tabs"]] == ["tab-b"]
        assert after_stale["active_tab_id"] == "tab-b"

    def test_append_server_turn_creates_tab_deduplicates_and_survives_stale_put(self, tmp_path):
        from services.chat_history_store import ChatHistoryStore

        store = ChatHistoryStore(tmp_path / "chat_history.json")
        saved = store.append_server_turn(
            "tab-srv-1",
            user_message={"id": "u1", "role": "user", "content": "Summarize today"},
            assistant_message={"id": "a1", "role": "assistant", "content": "Here is your summary."},
            model="claude",
            title="Daily summary",
        )
        assert len(saved["tabs"]) == 1
        tab = saved["tabs"][0]
        assert tab["id"] == "tab-srv-1"
        assert tab["name"] == "Daily summary"
        assert tab["revision"] >= 1
        assert [m["id"] for m in tab["messages"]] == ["u1", "a1"]
        assert tab["messages"][1]["model"] == "claude"

        # Retrying the exact same server turn deduplicates cleanly.
        rev_first = tab["revision"]
        retried = store.append_server_turn(
            "tab-srv-1",
            user_message={"id": "u1", "role": "user", "content": "Summarize today"},
            assistant_message={"id": "a1", "role": "assistant", "content": "Here is your summary."},
            model="claude",
        )
        assert len(retried["tabs"][0]["messages"]) == 2
        assert retried["tabs"][0]["revision"] == rev_first

        # A stale client uploads only the user message (never saw the assistant reply).
        after_stale_put = store.save(
            {
                "tabs": [
                    {
                        "id": "tab-srv-1",
                        "name": "Daily summary",
                        "messages": [{"id": "u1", "role": "user", "content": "Summarize today"}],
                    }
                ],
                "active_tab_id": "tab-srv-1",
            }
        )
        msgs = after_stale_put["tabs"][0]["messages"]
        assert [m["id"] for m in msgs] == ["u1", "a1"]
        assert msgs[1]["content"] == "Here is your summary."

    def test_append_server_turn_does_not_resurrect_deleted_tab(self, tmp_path):
        from services.chat_history_store import ChatHistoryStore

        store = ChatHistoryStore(tmp_path / "chat_history.json")
        store.save({"tabs": [{"id": "tab-gone", "name": "Gone", "messages": []}], "active_tab_id": "tab-gone"})
        store.delete_tab_tombstone("tab-gone")

        res = store.append_server_turn(
            "tab-gone",
            user_message={"id": "u1", "role": "user", "content": "hello"},
            assistant_message={"id": "a1", "role": "assistant", "content": "late reply"},
            model="claude",
        )
        assert res["tabs"] == []
        assert "tab-gone" in res["deleted_tab_ids"]

    def test_archived_and_titles_round_trip_through_store_and_server_turns(self, tmp_path):
        from services.chat_history_store import ChatHistoryStore

        path = tmp_path / "chat_history.json"
        store = ChatHistoryStore(path)

        # Save one archived custom-named tab and one "New Chat" tab.
        store.save(
            {
                "tabs": [
                    {
                        "id": "tab-custom",
                        "name": "Q4 Launch Plan",
                        "archived": True,
                        "messages": [{"id": "m1", "role": "user", "content": "kickoff"}],
                    },
                    {
                        "id": "tab-auto",
                        "name": "New Chat",
                        "archived": False,
                        "messages": [],
                    },
                ],
                "active_tab_id": "tab-auto",
            }
        )

        # Reload from a fresh store instance: archived flag and custom title persist.
        reloaded = ChatHistoryStore(path).load()
        by_id = {t["id"]: t for t in reloaded["tabs"]}
        assert by_id["tab-custom"]["archived"] is True
        assert by_id["tab-custom"]["name"] == "Q4 Launch Plan"
        assert by_id["tab-auto"]["archived"] is False
        assert by_id["tab-auto"]["name"] == "New Chat"

        # Server turn on "New Chat" still auto-titles from the user message.
        store.append_server_turn(
            "tab-auto",
            user_message={"id": "u-auto", "role": "user", "content": "Plan weekend hike"},
            assistant_message={"id": "a-auto", "role": "assistant", "content": "Sounds great!"},
            model="claude",
        )
        # Server turn and message tombstone on custom archived tab keep custom title and archived=True.
        store.append_server_turn(
            "tab-custom",
            user_message={"id": "u-c2", "role": "user", "content": "follow up question"},
            assistant_message={"id": "a-c2", "role": "assistant", "content": "Here is the update."},
            model="claude",
        )
        store.delete_message_tombstone("tab-custom", "m1")

        final = ChatHistoryStore(path).load()
        final_by_id = {t["id"]: t for t in final["tabs"]}
        assert final_by_id["tab-auto"]["name"] == "Plan weekend hike"
        assert final_by_id["tab-auto"]["archived"] is False
        assert final_by_id["tab-custom"]["name"] == "Q4 Launch Plan"
        assert final_by_id["tab-custom"]["archived"] is True


class TestWebSocketServerSavedRepliesAndApi:
    """End-to-end tests for /ws/chat server-side reply saving and PUT /api/chat/history."""

    @pytest.mark.asyncio
    async def test_ws_reply_persists_even_when_client_disconnects_mid_turn(self, tmp_path, client):
        import routers.chat as chat_router
        from services.chat_history_store import ChatHistoryStore

        store = ChatHistoryStore(tmp_path / "chat_history.json")
        started = asyncio.Event()
        release = asyncio.Event()

        async def fake_call_model(provider, messages, websocket, *args, **kwargs):
            started.set()
            await websocket.send_json({"type": "token", "data": "Part 1. "})
            await release.wait()
            await websocket.send_json({"type": "token", "data": "Part 2 complete."})
            await websocket.send_json({"type": "done"})
            return "Part 1. Part 2 complete."

        ws = _AsyncFakeWS()
        await ws.inbox.put(
            {
                "model": "@claude",
                "tab_id": "tab-phone-lock",
                "messages": [
                    {
                        "id": "u-lock-1",
                        "role": "user",
                        "content": "Write my standup notes",
                        "timestamp": "2026-12-25T14:00:00Z",
                    }
                ],
            }
        )

        patches = _router_patches(chat_router, fake_call_model, store)
        for p in patches:
            p.start()
        try:
            ws_task = asyncio.create_task(chat_router.chat_websocket(ws))
            await asyncio.wait_for(started.wait(), timeout=2.0)
            # Phone locks / drawer closes mid-stream before reply completes.
            await ws.inbox.put(None)
            await asyncio.sleep(0.05)
            release.set()
            await asyncio.wait_for(ws_task, timeout=2.0)
        finally:
            for p in patches:
                p.stop()

        # Client never called PUT /api/chat/history, yet server persisted the full reply.
        loaded = store.load()
        assert len(loaded["tabs"]) == 1
        tab = loaded["tabs"][0]
        assert tab["id"] == "tab-phone-lock"
        assert len(tab["messages"]) == 2
        assert tab["messages"][0]["role"] == "user"
        assert tab["messages"][0]["content"] == "Write my standup notes"
        assert tab["messages"][1]["role"] == "assistant"
        assert tab["messages"][1]["content"] == "Part 1. Part 2 complete."
        assert tab["messages"][1]["model"] == "claude"

        # Now the stale phone reconnects and PUTs only its local user message.
        with patch("routers.chat.chat_history_store", store):
            put_resp = await client.put(
                "/api/chat/history",
                json={
                    "tabs": [
                        {
                            "id": "tab-phone-lock",
                            "name": "Standup",
                            "messages": [
                                {
                                    "id": "u-lock-1",
                                    "role": "user",
                                    "content": "Write my standup notes",
                                    "timestamp": "2026-12-25T14:00:00Z",
                                }
                            ],
                        }
                    ],
                    "active_tab_id": "tab-phone-lock",
                },
            )
            assert put_resp.status_code == 200
            body = put_resp.json()
            assert body["result"] == "saved"
            assert body["revision"] >= 1
            merged_msgs = body["data"]["tabs"][0]["messages"]
            assert len(merged_msgs) == 2
            assert merged_msgs[1]["content"] == "Part 1. Part 2 complete."

    @pytest.mark.asyncio
    async def test_ws_cancelled_turn_with_partial_tokens_persists_partial_reply(self, tmp_path):
        import routers.chat as chat_router
        from services.chat_history_store import ChatHistoryStore

        store = ChatHistoryStore(tmp_path / "chat_history.json")
        started = asyncio.Event()

        async def fake_call_model(provider, messages, websocket, *args, **kwargs):
            await websocket.send_json({"type": "token", "data": "Partial answer so far"})
            started.set()
            await asyncio.sleep(30.0)
            return "never reached"

        ws = _AsyncFakeWS()
        await ws.inbox.put(
            {
                "model": "@claude",
                "tab_id": "tab-cancel-save",
                "messages": [{"id": "u-c1", "role": "user", "content": "Long essay"}],
            }
        )

        patches = _router_patches(chat_router, fake_call_model, store)
        for p in patches:
            p.start()
        try:
            ws_task = asyncio.create_task(chat_router.chat_websocket(ws))
            await asyncio.wait_for(started.wait(), timeout=2.0)
            await ws.inbox.put({"type": "cancel", "tab_id": "tab-cancel-save"})
            for _ in range(50):
                if any(m.get("type") == "done" and m.get("cancelled") for m in ws.sent):
                    break
                await asyncio.sleep(0.01)
            await ws.inbox.put(None)
            await asyncio.wait_for(ws_task, timeout=2.0)
        finally:
            for p in patches:
                p.stop()

        loaded = store.load()
        assert len(loaded["tabs"]) == 1
        msgs = loaded["tabs"][0]["messages"]
        assert len(msgs) == 2
        assert msgs[1]["role"] == "assistant"
        assert msgs[1]["content"] == "Partial answer so far"

    @pytest.mark.asyncio
    async def test_put_chat_history_api_legacy_backward_compat(self, tmp_path, client):
        from services.chat_history_store import ChatHistoryStore

        store = ChatHistoryStore(tmp_path / "chat_history.json")
        with patch("routers.chat.chat_history_store", store):
            resp = await client.put(
                "/api/chat/history",
                json={
                    "tabs": [
                        {
                            "id": "legacy-tab",
                            "name": "Old client",
                            "messages": [{"role": "user", "content": "ping"}],
                        }
                    ],
                    "activeTabId": "legacy-tab",
                },
            )
            assert resp.status_code == 200
            data = resp.json()
            assert data["result"] == "saved"
            assert data["data"]["active_tab_id"] == "legacy-tab"
            assert len(data["data"]["tabs"]) == 1
            assert data["data"]["tabs"][0]["messages"][0]["content"] == "ping"
