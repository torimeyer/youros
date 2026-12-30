"""Today's chats from Claude Code, Codex, Antigravity, and Gemini CLI (→3287)."""

from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime, timezone
from unittest.mock import AsyncMock, patch

import pytest

from services import live_chats
from services.remote_access import is_remote_http_route_allowed

NOW = datetime(2026, 12, 27, 18, 0, tzinfo=timezone.utc).timestamp()
CLAUDE_ID = "b380fdc2-c7ef-43c9-b7ca-ea36f95fd27b"
CODEX_ID = "01a2b9d6-bc2e-7232-be42-c696b6af2248"
AG_ID = "5c5ba9f6-a914-457d-8630-457bcef4576b"
GEM_ID = "01c7392f-047e-466a-9275-afe41716be01"


@pytest.fixture
def home(tmp_path):
    live_chats.reset_cache()
    with patch.object(live_chats, "_home", return_value=tmp_path):
        yield tmp_path
    live_chats.reset_cache()


def _write(path, records, age=10):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join((r if isinstance(r, str) else json.dumps(r)) + "\n" for r in records), encoding="utf-8")
    os.utime(path, (NOW - age, NOW - age))
    return path


def _claude(home, records=None, chat_id=CLAUDE_ID, age=10, folder="-Users-me-app", entrypoint="cli"):
    base = {"cwd": "/Users/me/app", "entrypoint": entrypoint, "timestamp": "2026-12-27T17:00:00Z"}
    records = records if records is not None else [
        {"type": "user", "message": {"content": "Fix the login page"}},
        {"type": "assistant", "message": {"content": [
            {"type": "thinking", "thinking": "SECRET THOUGHT"},
            {"type": "text", "text": "On it."},
            {"type": "tool_use", "name": "Bash", "input": {"command": "cat SECRET_FILE"}},
        ]}},
        {"type": "user", "message": {"content": [{"type": "tool_result", "content": "SECRET OUTPUT"}]}},
    ]
    return _write(home / ".claude/projects" / folder / f"{chat_id}.jsonl",
                  [r if isinstance(r, str) else {**base, **r} for r in records], age)


def _codex_item(item):
    return {"type": "event_msg", "timestamp": "2026-12-27T17:00:00Z", "payload": {"type": "item_completed", "item": item}}


def _codex(home, extra=(), chat_id=CODEX_ID, age=10, meta=None, day="2026/12/27"):
    records = [
        {"type": "session_meta", "payload": {
            "id": chat_id, "cwd": "/Users/me/app", "source": "vscode", "thread_source": "user", **(meta or {})}},
        {"type": "response_item", "payload": {"type": "message", "role": "developer",
                                              "content": [{"text": "SECRET INSTRUCTIONS"}]}},
        _codex_item({"type": "UserMessage", "content": [{"type": "text", "text": "Review the plan"}]}),
        _codex_item({"type": "Reasoning", "summary_text": ["SECRET THOUGHT"]}),
        _codex_item({"type": "CommandExecution", "command": ["cat", "SECRET_FILE"]}),
        _codex_item({"type": "AgentMessage", "content": [{"type": "Text", "text": "Looks good."}]}),
        *extra,
    ]
    return _write(home / ".codex/sessions" / day / f"rollout-2026-12-27T17-00-00-{chat_id}.jsonl", records, age)


def _antigravity(home, rows=None, app="antigravity", age=100):
    root = home / ".gemini" / app
    root.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(root / "conversation_summaries.db")
    conn.execute(
        "CREATE TABLE conversation_summaries (conversation_id text, title text, preview text, workspace_uris text, "
        "status text, last_modified_time datetime, parent_conversation_id text, killed numeric)"
    )
    default = {"id": AG_ID, "title": "Phone app plan", "preview": "", "uris": '["file:///Users/me/app"]',
               "status": "CASCADE_RUN_STATUS_RUNNING", "parent": "", "killed": 0}
    for row in rows if rows is not None else [{}]:
        r = {**default, **row}
        conn.execute("INSERT INTO conversation_summaries VALUES (?,?,?,?,?,?,?,?)",
                     (r["id"], r["title"], r["preview"], r["uris"], r["status"],
                      "2026-12-27 17:58:00+00:00", r["parent"], r["killed"]))
        _write(root / "brain" / r["id"] / ".system_generated/logs/transcript.jsonl", [
            {"type": "USER_INPUT", "created_at": "t1",
             "content": "<USER_REQUEST>\nBuild it\n</USER_REQUEST>\n<ADDITIONAL_METADATA>SECRET</ADDITIONAL_METADATA>"},
            {"type": "SYSTEM_MESSAGE", "content": "SECRET SYSTEM"},
            {"type": "PLANNER_RESPONSE", "created_at": "t2", "thinking": "SECRET THOUGHT", "content": "Building.",
             "tool_calls": [{"name": "run_command", "args": {"CommandLine": "SECRET"}}]},
            {"type": "GENERIC", "content": "SECRET OUTPUT"},
        ], age)
    conn.commit()
    conn.close()


def _gemini_cli(home, suffix=".jsonl", age=10):
    user = {"id": "m1", "timestamp": "t1", "type": "user", "content": [{"text": "Hello"}]}
    reply = {"id": "m2", "timestamp": "t2", "type": "gemini", "content": "Hi there",
             "thoughts": [{"subject": "SECRET THOUGHT"}], "toolCalls": [{"name": "read_file", "args": {"p": "SECRET"}}]}
    path = home / ".gemini/tmp/app/chats" / f"session-2026-12-27T17-00-{GEM_ID[:8]}{suffix}"
    if suffix == ".json":
        return _write(path, [{"sessionId": GEM_ID, "messages": [user, reply]}], age)
    return _write(path, [
        {"sessionId": GEM_ID, "kind": "main"},
        {"$set": {"messages": [user]}},
        {"$set": {"messages": [user, reply]}},
    ], age)


def _by_source(result):
    return {c["source"]: c for c in result["chats"]}


def test_lists_all_three_ais_with_titles_projects_and_state(home):
    _claude(home)
    _codex(home, extra=[{"type": "event_msg", "payload": {"type": "task_started"}}], age=200)
    (home / ".codex/session_index.jsonl").write_text(json.dumps({"id": CODEX_ID, "thread_name": "Plan review"}) + "\n")
    _antigravity(home)
    _gemini_cli(home, age=3 * 3600)

    result = live_chats.list_chats(now=NOW)
    rows = _by_source(result)

    assert result["unavailable"] == []
    assert {c["provider"] for c in result["chats"]} == {"claude", "codex", "gemini"}
    assert (rows["claude"]["title"], rows["claude"]["project"], rows["claude"]["state"]) == (
        "Fix the login page", "app", "working")
    assert (rows["codex"]["title"], rows["codex"]["state"]) == ("Plan review", "working")
    assert (rows["antigravity"]["title"], rows["antigravity"]["state"]) == ("Phone app plan", "working")
    assert (rows["gemini-cli"]["title"], rows["gemini-cli"]["state"]) == ("Hello", "earlier")


@pytest.mark.parametrize("ending,age,state", [
    ("task_started", 10, "working"),
    ("task_started", 20 * 60, "open"),  # Says running, but silent too long: closed mid-way.
    ("task_complete", 10, "open"),
    ("turn_aborted", 10, "open"),
    ("task_complete", 3600, "earlier"),
])
def test_codex_state_follows_start_finish_and_stop(home, ending, age, state):
    _codex(home, extra=[{"type": "event_msg", "payload": {"type": ending}}], age=age)
    assert live_chats.list_chats(now=NOW)["chats"][0]["state"] == state


def test_antigravity_idle_chat_is_not_working(home):
    _antigravity(home, [{"status": "CASCADE_RUN_STATUS_IDLE"}], age=5)
    assert live_chats.list_chats(now=NOW)["chats"][0]["state"] == "open"


def test_leaves_out_helpers_own_chats_copies_and_old_chats(home):
    _claude(home, chat_id="bfa62139-00de-595f-8053-0e1959a3be58", entrypoint="sdk-cli")  # yourOS's own
    _claude(home, chat_id="11111111-1111-4111-8111-111111111111", folder="-x-worktrees-agent-fix")
    _claude(home, chat_id="22222222-2222-4222-8222-222222222222", age=2 * 86400)
    _codex(home, chat_id="33333333-3333-7333-8333-333333333333", meta={"source": {"subagent": "review"}})
    _codex(home, chat_id="44444444-4444-7444-8444-444444444444", meta={"cwd": "/Users/me/.youros/codex-chat"})
    _codex(home, chat_id="55555555-5555-7555-8555-555555555555", extra=[
        {"type": "event_msg", "payload": {"type": "agent_message", "message": "<EXTERNAL SESSION IMPORTED>"}}])
    _antigravity(home, [
        {"id": "helper-chat-1", "parent": AG_ID},
        {"id": "killed-chat-1", "killed": 1},
        {"id": "youros-chat-1", "uris": '["file:///Users/me/.youros/cache/antigravity-chat"]'},
    ])
    assert live_chats.list_chats(now=NOW)["chats"] == []


def test_copied_codex_chat_shows_once_someone_continues_it(home):
    _codex(home, extra=[
        {"type": "event_msg", "payload": {"type": "agent_message", "message": "<EXTERNAL SESSION IMPORTED>"}},
        _codex_item({"type": "UserMessage", "content": [{"type": "text", "text": "Keep going"}]}),
    ])
    assert len(live_chats.list_chats(now=NOW)["chats"]) == 1
    assert "IMPORTED" not in json.dumps(live_chats.read_chat("codex", CODEX_ID))


def test_one_broken_app_does_not_hide_the_others(home):
    _claude(home)
    (home / ".gemini/antigravity").mkdir(parents=True)
    (home / ".gemini/antigravity/conversation_summaries.db").write_text("not a database")
    result = live_chats.list_chats(now=NOW)
    assert [c["source"] for c in result["chats"]] == ["claude"]
    assert result["unavailable"] == ["Antigravity"]


@pytest.mark.parametrize("source,chat_id,make,texts,step", [
    ("claude", CLAUDE_ID, _claude, ["Fix the login page", "On it."], "Ran a command"),
    ("codex", CODEX_ID, _codex, ["Review the plan", "Looks good."], "Ran a command"),
    ("antigravity", AG_ID, _antigravity, ["Build it", "Building."], "Ran a command"),
    ("gemini-cli", GEM_ID, _gemini_cli, ["Hello", "Hi there"], "Read a file"),
])
def test_every_listed_chat_opens_and_hides_private_parts(home, source, chat_id, make, texts, step):
    make(home)
    listed = live_chats.list_chats(now=NOW)["chats"][0]
    assert (listed["source"], listed["id"]) == (source, chat_id)

    chat = live_chats.read_chat(source, chat_id)
    assert [m["text"] for m in chat["messages"] if m["text"]] == texts
    assert [m["role"] for m in chat["messages"] if m["text"]] == ["user", "assistant"]
    assert step in [s for m in chat["messages"] for s in m["steps"]]
    assert chat["earlier"] is None
    assert "SECRET" not in json.dumps(chat)


def test_older_gemini_json_chat_opens(home):
    _gemini_cli(home, suffix=".json")
    assert live_chats.list_chats(now=NOW)["chats"][0]["id"] == GEM_ID
    assert [m["text"] for m in live_chats.read_chat("gemini-cli", GEM_ID)["messages"]] == ["Hello", "Hi there"]


def test_paging_back_returns_every_message_once_in_order(home, monkeypatch):
    monkeypatch.setattr(live_chats, "CHUNK_BYTES", 700)
    turns = [{"type": "user", "message": {"content": f"message {i} " + "x" * (i * 7 % 300)}} for i in range(60)]
    turns.insert(30, '{"broken')
    _claude(home, turns)

    texts, before, pages = [], None, 0
    while True:
        page = live_chats.read_chat("claude", CLAUDE_ID, before=before, limit=7)
        texts = [m["text"].split(" x")[0].strip() for m in page["messages"]] + texts
        before, pages = page["earlier"], pages + 1
        if before is None:
            break
    assert [t.split()[1] for t in texts] == [str(i) for i in range(60)]
    assert pages >= 8


def test_one_giant_line_is_skipped_without_reading_the_whole_file(home, monkeypatch):
    monkeypatch.setattr(live_chats, "CHUNK_BYTES", 1000)
    monkeypatch.setattr(live_chats, "MAX_READ_BYTES", 4000)
    _claude(home, [
        {"type": "user", "message": {"content": "before the picture"}},
        {"type": "user", "message": {"content": "P" * 20_000}},
        {"type": "user", "message": {"content": "after the picture"}},
    ])
    texts, before = [], None
    for _ in range(40):
        page = live_chats.read_chat("claude", CLAUDE_ID, before=before)
        texts = [m["text"] for m in page["messages"]] + texts
        before = page["earlier"]
        if before is None:
            break
    assert before is None
    assert texts == ["before the picture", "after the picture"]


@pytest.mark.parametrize("source,chat_id", [
    ("claude", "../../../etc/passwd"),
    ("antigravity", ".."),
    ("codex", "*"),
    ("claude", "00000000-0000-4000-8000-000000000000"),
    ("other", CLAUDE_ID),
])
def test_unknown_or_unsafe_ids_are_refused(home, source, chat_id):
    _claude(home)
    with pytest.raises(live_chats.ChatNotFound):
        live_chats.read_chat(source, chat_id)


def test_a_link_pointing_outside_the_chat_folder_is_refused(home):
    outside = _write(home / "private.jsonl", [{"type": "user", "message": {"content": "private"}}])
    link = home / ".claude/projects/-Users-me-app" / f"{CLAUDE_ID}.jsonl"
    link.parent.mkdir(parents=True)
    link.symlink_to(outside)
    with pytest.raises(live_chats.ChatNotFound):
        live_chats.read_chat("claude", CLAUDE_ID)


def test_busy_claude_chat_counts_as_working_during_a_long_command(home):
    _claude(home, age=600)
    result = live_chats.list_chats(now=NOW)
    assert result["chats"][0]["state"] == "open"
    live = [{"session_id": CLAUDE_ID, "runtime": "claude", "pid": 42, "status": "active"}]
    assert live_chats.with_live_claude(result, live)["chats"][0]["state"] == "working"


@pytest.mark.asyncio
async def test_endpoints_list_open_and_refuse(home, client):
    _codex(home)
    os.utime(next((home / ".codex/sessions").rglob("*.jsonl")))
    with patch("routers.sessions.discover_external_runtime_sessions", AsyncMock(return_value=[])):
        listed = await client.get("/api/sessions/chats")
    assert listed.status_code == 200
    row = listed.json()["chats"][0]
    opened = await client.get(f"/api/sessions/chats/{row['source']}/{row['id']}")
    assert opened.json()["messages"][0]["text"] == "Review the plan"
    missing = await client.get("/api/sessions/chats/codex/00000000-0000-4000-8000-000000000000")
    assert missing.status_code == 404


@pytest.mark.parametrize("permission,allowed", [("view", False), ("interact", False), ("control", True)])
def test_only_full_control_phones_can_read_chats(permission, allowed):
    for path in ("/api/sessions/chats", f"/api/sessions/chats/claude/{CLAUDE_ID}"):
        assert is_remote_http_route_allowed("GET", path, permission) is allowed


def test_older_chats_show_only_when_asked_for(home):
    """The everyday list is one day. A longer time reaches every app."""
    week = 6 * 86400
    _claude(home, age=week)
    _codex(home, age=week, day="2026/12/21")
    assert live_chats.list_chats(NOW)["chats"] == []
    found = live_chats.list_chats(NOW, window=7 * 86400)["chats"]
    assert {c["app"] for c in found} == {"Claude Code", "Codex"}
    assert live_chats.list_chats(NOW, window=5 * 86400)["chats"] == []


def test_a_longer_list_never_replaces_the_everyday_one(home):
    path = _claude(home)
    week_ago = __import__("time").time() - 6 * 86400
    os.utime(path, (week_ago, week_ago))
    assert live_chats.list_chats()["chats"] == []
    assert len(live_chats.list_chats(window=30 * 86400)["chats"]) == 1
    assert live_chats.list_chats()["chats"] == []
