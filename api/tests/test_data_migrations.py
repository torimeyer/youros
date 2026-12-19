"""Legacy saved-data migration and backward-compatibility tests.

Verifies that older user data files in ~/.youros/ and .ostk/needles/ load
cleanly through the real stores without dropping existing user data:
- settings.json (missing newer keys, legacy feature/briefing keys, custom fields)
- issues.jsonl (legacy fields, arrow-prefixed IDs, multiple status lines per task)
- chat_history.json (older message/tab shapes, missing newer fields, extra keys)
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest


# ---------------------------------------------------------------------------
# 1. Legacy settings.json migrations via SettingsStore
# ---------------------------------------------------------------------------


def test_legacy_settings_loads_with_defaults_and_preserves_user_data(tmp_path):
    """Older settings.json missing newer keys and holding legacy keys loads cleanly."""
    from models.schemas import Settings
    from services import settings_store as ss

    sf = tmp_path / "settings.json"
    legacy_payload = {
        "os_name": "toriOS",
        "user_name": "Tori",
        "dark_mode": False,
        "accent_color": "purple",
        "default_model": "@claude",
        # Legacy lowercase + renamed feature keys ("docs" / "Docs" -> "Specs")
        "features": {
            "chat": True,
            "tasks": False,
            "agents": True,
            "projects": True,
            "docs": True,
            "transcripts": False,
        },
        # Legacy briefing keys from pre-briefing rename
        "morning_briefing_enabled": False,
        "dashboard_widgets": ["morning_briefing", "todays_focus", "quick_launch"],
        # Legacy / user-defined extra field that should not be stripped
        "legacy_custom_banner": "keep-me",
    }
    sf.write_text(json.dumps(legacy_payload, indent=2))

    with patch.object(ss, "SETTINGS_PATH", sf):
        store = ss.SettingsStore()
        loaded = store.load()

        # Existing user preferences preserved
        assert loaded["os_name"] == "toriOS"
        assert loaded["user_name"] == "Tori"
        assert loaded["dark_mode"] is False
        assert loaded["accent_color"] == "purple"
        assert loaded["legacy_custom_banner"] == "keep-me"

        # Legacy feature keys normalized without dropping user values
        assert loaded["features"]["Chat"] is True
        assert loaded["features"]["Tasks"] is False
        assert loaded["features"]["Specs"] is True
        assert loaded["features"]["Transcripts"] is False
        # One-shot default-on migration backfills missing canonical features
        assert loaded["features"]["Automations"] is True
        assert loaded["features_default_on_migrated"] is True

        # Legacy briefing keys migrated cleanly
        assert loaded["briefing_enabled"] is False
        assert "morning_briefing_enabled" not in loaded
        assert loaded["dashboard_widgets"] == ["briefing", "todays_focus", "quick_launch"]

        # Newer schema fields missing from old settings.json are backfilled
        defaults = Settings().model_dump()
        for key in ("tour_complete", "plans_become_specs", "adhd_mode", "spec_build_deadline_s"):
            assert loaded[key] == defaults[key]

        # Subsequent partial update does not clobber migrated or legacy fields
        store.update({"features": {"Automations": False}, "compact_mode": True})
        reloaded = store.load()
        assert reloaded["features"]["Automations"] is False
        assert reloaded["features"]["Tasks"] is False
        assert reloaded["legacy_custom_banner"] == "keep-me"
        assert reloaded["briefing_enabled"] is False
        assert reloaded["compact_mode"] is True


def test_legacy_settings_respects_existing_briefing_enabled_on_migration(tmp_path):
    """If both morning_briefing_enabled and briefing_enabled exist, new key wins."""
    from services import settings_store as ss

    sf = tmp_path / "settings.json"
    sf.write_text(json.dumps({
        "morning_briefing_enabled": True,
        "briefing_enabled": False,
        "features_default_on_migrated": True,
    }))

    with patch.object(ss, "SETTINGS_PATH", sf):
        store = ss.SettingsStore()
        loaded = store.load()

    assert loaded["briefing_enabled"] is False
    assert "morning_briefing_enabled" not in loaded


# ---------------------------------------------------------------------------
# 2. Legacy issues.jsonl task files via ostk and tasks helpers
# ---------------------------------------------------------------------------


def test_legacy_issues_jsonl_multiple_status_lines_and_legacy_fields(tmp_path):
    """Multiple status lines per task and legacy fields load cleanly with latest status winning."""
    from routers.tasks import _read_fallback_tasks_from_repo
    from services.ostk import _reconcile_active, _read_active_store_ids, read_rotated_task_statuses

    needles_dir = tmp_path / ".ostk" / "needles"
    needles_dir.mkdir(parents=True, exist_ok=True)

    # Older rotated archive has task 1 open and task 2 closed
    (needles_dir / "issues.jsonl.1").write_text(
        "\n".join([
            json.dumps({"id": "→001", "title": "Archived open", "status": "open", "legacy_owner": "alice"}),
            json.dumps({"id": "→002", "title": "Archived closed", "status": "closed"}),
        ]) + "\n"
    )

    # Active issues.jsonl has multiple lines for task 1 (open then closed) and a legacy task 3
    (needles_dir / "issues.jsonl").write_text(
        "\n".join([
            json.dumps({"id": "→001", "title": "Ship backup", "status": "open", "legacy_tag": "v1"}),
            json.dumps({"id": "→001", "title": "Ship backup", "status": "closed", "legacy_tag": "v1", "closed_reason": "completed"}),
            json.dumps({"id": 3, "title": "Bare int ID task", "status": "in_progress", "custom_meta": {"origin": "slack"}}),
        ]) + "\n"
    )

    statuses = read_rotated_task_statuses(tmp_path)
    assert statuses["1"] == "closed"
    assert statuses["001"] == "closed"
    assert statuses["2"] == "closed"
    assert statuses["3"] == "in_progress"

    fallback = _read_fallback_tasks_from_repo(tmp_path)
    by_id = {str(t["id"]): t for t in fallback}
    assert by_id["→001"]["status"] == "closed"
    assert by_id["→001"]["legacy_tag"] == "v1"
    assert by_id["3"]["custom_meta"] == {"origin": "slack"}

    active_ids = _read_active_store_ids(tmp_path)
    assert active_ids == {"1", "3"}

    # Reconcile keeps active tasks (with legacy fields intact) and drops archive-only closed task 2
    seen = {
        "→001": {"id": "→001", "title": "Ship backup", "status": "closed", "legacy_tag": "v1"},
        "→002": {"id": "→002", "title": "Archived closed", "status": "closed"},
        "→003": {"id": "→003", "title": "Bare int ID task", "status": "in_progress", "custom_meta": {"origin": "slack"}},
    }
    reconciled = _reconcile_active(seen, active_ids)
    reconciled_ids = {t["id"] for t in reconciled}
    assert reconciled_ids == {"→001", "→003"}
    task_1 = next(t for t in reconciled if t["id"] == "→001")
    assert task_1["legacy_tag"] == "v1"


@pytest.mark.asyncio
async def test_legacy_issues_jsonl_dedup_on_close_preserves_legacy_fields(tmp_path):
    """Closing a task in an older append-only issues.jsonl preserves existing fields and keeps latest line."""
    from unittest.mock import AsyncMock
    from services.ostk import OstkService

    needles_dir = tmp_path / ".ostk" / "needles"
    needles_dir.mkdir(parents=True, exist_ok=True)
    issues_path = needles_dir / "issues.jsonl"

    issues_path.write_text(
        "\n".join([
            json.dumps({"id": "→007", "title": "Legacy task", "status": "open", "legacy_note": "important"}),
            json.dumps({"id": "→007", "title": "Legacy task", "status": "closed", "legacy_note": "important"}),
            json.dumps({"id": 8, "title": "Sibling task", "status": "open", "priority": "P0"}),
        ]) + "\n"
    )

    client = OstkService(cwd=str(tmp_path))
    with patch.object(client, "_run", new=AsyncMock(return_value="closed")):
        await client.close_task("→007", closed_reason="completed")

    rows = [json.loads(line) for line in issues_path.read_text().splitlines() if line.strip()]
    assert len(rows) == 2
    by_id = {str(r["id"]): r for r in rows}
    assert by_id["→007"]["status"] == "closed"
    assert by_id["→007"]["closed_reason"] == "completed"
    assert by_id["→007"]["legacy_note"] == "important"
    assert by_id["8"]["priority"] == "P0"

    # Also verify OstkService.list_tasks loads legacy tasks cleanly
    with patch.object(
        client,
        "_run_json",
        new=AsyncMock(
            return_value=[
                {"id": "→007", "title": "Legacy task", "status": "closed", "legacy_note": "important"},
                {"id": "→008", "title": "Sibling task", "status": "open", "priority": "P0"},
            ]
        ),
    ):
        tasks = await client.list_tasks()
    assert {t["id"] for t in tasks} == {"→007", "→008"}
    t7 = next(t for t in tasks if t["id"] == "→007")
    assert t7["legacy_note"] == "important"


# ---------------------------------------------------------------------------
# 3. Legacy chat_history.json via ChatHistoryStore
# ---------------------------------------------------------------------------


def test_legacy_chat_history_loads_and_roundtrips_without_dropping_data(tmp_path):
    """Older chat_history.json files missing newer keys or carrying legacy fields load and save intact."""
    from services.chat_history_store import ChatHistoryStore

    history_path = tmp_path / "chat_history.json"
    # Legacy shape: missing active_tab_id, minimal messages, extra legacy fields
    legacy_history = {
        "tabs": [
            {
                "id": "legacy-tab-1",
                "name": "Old thread",
                "created_at": "2025-11-01T10:00:00Z",
                "legacy_provider": "claude",
                "messages": [
                    {"role": "user", "content": "summarize my notes"},
                    {
                        "role": "assistant",
                        "content": "Here is the summary.",
                        "legacy_tokens": 142,
                    },
                ],
            }
        ]
    }
    history_path.write_text(json.dumps(legacy_history))

    store = ChatHistoryStore(history_path)
    loaded = store.load()

    assert loaded["active_tab_id"] == ""
    assert len(loaded["tabs"]) == 1
    tab = loaded["tabs"][0]
    assert tab["id"] == "legacy-tab-1"
    assert tab["name"] == "Old thread"
    assert tab["created_at"] == "2025-11-01T10:00:00Z"
    assert tab["legacy_provider"] == "claude"
    assert len(tab["messages"]) == 2
    assert tab["messages"][0]["content"] == "summarize my notes"
    assert tab["messages"][1]["legacy_tokens"] == 142

    # Save and reload through a fresh store instance
    store.save({"tabs": loaded["tabs"], "active_tab_id": "legacy-tab-1"})
    reloaded = ChatHistoryStore(history_path).load()
    assert reloaded["active_tab_id"] == "legacy-tab-1"
    assert reloaded["tabs"] == loaded["tabs"]
