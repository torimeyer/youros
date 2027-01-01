"""Chat row and chat detail fields that let yourOS reply inside the same native chat."""

from __future__ import annotations

from tests.test_live_chats import (
    AG_ID,
    CLAUDE_ID,
    CODEX_ID,
    GEM_ID,
    NOW,
    _antigravity,
    _by_source,
    _claude,
    _codex,
    _gemini_cli,
    home,  # noqa: F401 - pytest fixture
)

from services import live_chats


def test_rows_carry_project_folder_store_and_reply_flags(home):  # noqa: F811
    _claude(home)
    _codex(home)
    _antigravity(home)
    _gemini_cli(home)
    rows = _by_source(live_chats.list_chats(now=NOW))

    assert rows["claude"]["cwd"] == "/Users/me/app"
    assert rows["codex"]["cwd"] == "/Users/me/app"
    assert rows["antigravity"]["cwd"] == "/Users/me/app"

    assert rows["antigravity"]["antigravity_store"] == "antigravity"
    for source in ("claude", "codex", "gemini-cli"):
        assert rows[source]["antigravity_store"] is None

    assert {s: rows[s]["resumable_in_place"] for s in rows} == {
        "claude": True, "codex": True, "antigravity": False, "gemini-cli": False,
    }
    assert {s: rows[s]["can_reply"] for s in rows} == {
        "claude": True, "codex": True, "antigravity": True, "gemini-cli": False,
    }
    assert all(rows[s]["open_in_app"] is False for s in rows)


def test_antigravity_cli_store_chats_resume_in_place(home):  # noqa: F811
    _antigravity(home, app="antigravity-cli")
    row = live_chats.list_chats(now=NOW)["chats"][0]
    assert row["antigravity_store"] == "antigravity-cli"
    assert row["resumable_in_place"] is True


def test_read_chat_reports_folder_store_state_and_flags(home):  # noqa: F811
    _claude(home, age=600)
    _codex(home, extra=[{"type": "event_msg", "payload": {"type": "task_started"}}])
    _antigravity(home, app="antigravity-cli")
    _gemini_cli(home)

    claude = live_chats.read_chat("claude", CLAUDE_ID)
    assert claude["cwd"] == "/Users/me/app"
    assert claude["antigravity_store"] is None
    assert claude["resumable_in_place"] is True
    assert claude["can_reply"] is True
    assert claude["open_in_app"] is False
    assert claude["state"] in ("open", "earlier")

    codex = live_chats.read_chat("codex", CODEX_ID)
    assert codex["cwd"] == "/Users/me/app"
    assert codex["running"] is True

    ag = live_chats.read_chat("antigravity", AG_ID)
    assert ag["antigravity_store"] == "antigravity-cli"
    assert ag["cwd"] == "/Users/me/app"
    assert ag["running"] is True
    assert ag["resumable_in_place"] is True

    gem = live_chats.read_chat("gemini-cli", GEM_ID)
    assert gem["can_reply"] is False


def test_chat_context_points_at_desktop_store_for_desktop_chats(home):  # noqa: F811
    _antigravity(home, [{"status": "CASCADE_RUN_STATUS_IDLE"}])
    ctx = live_chats.chat_context("antigravity", AG_ID)
    assert ctx["antigravity_store"] == "antigravity"
    assert ctx["running"] is False
    assert ctx["brain_dir"].endswith(f"/.gemini/antigravity/brain/{AG_ID}")
    assert ctx["title"] == "Phone app plan"


def test_idle_live_claude_chat_drops_working_right_away(home):  # noqa: F811
    _claude(home, age=5)
    result = live_chats.list_chats(now=NOW)
    assert result["chats"][0]["state"] == "working"  # fresh write, nothing else known
    live = [{"session_id": CLAUDE_ID, "runtime": "claude", "pid": 42, "status": "idle", "kind": "interactive"}]
    row = live_chats.with_live_claude(result, live)["chats"][0]
    assert row["state"] == "open"
    assert row["open_in_app"] is True


def test_background_claude_process_is_not_marked_open_in_app(home):  # noqa: F811
    _claude(home, age=600)
    result = live_chats.list_chats(now=NOW)
    live = [{"session_id": CLAUDE_ID, "runtime": "claude", "pid": 42, "status": "active", "kind": "background"}]
    row = live_chats.with_live_claude(result, live)["chats"][0]
    assert row["state"] == "working"
    assert row["open_in_app"] is False
    assert row["owned_by_process"] is True


def test_apply_live_claude_to_one_chat(home):  # noqa: F811
    _claude(home, age=5)
    chat = live_chats.read_chat("claude", CLAUDE_ID)
    live = [{"session_id": CLAUDE_ID, "runtime": "claude", "pid": 7, "status": "idle", "kind": "interactive"}]
    updated = live_chats.apply_live_claude(chat, live_chats.live_claude_owners(live))
    assert updated["state"] == "open"
    assert updated["open_in_app"] is True
    untouched = live_chats.apply_live_claude(chat, {})
    assert untouched["open_in_app"] is False
