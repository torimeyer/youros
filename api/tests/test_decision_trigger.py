"""Tests for automatic Project Decision & Reversal Detection (Phase 3)."""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient

import main
from services import atomic_io, decision_trigger, decisions_store, memory_trigger


class _FakeWS:
    def __init__(self) -> None:
        self.frames: list[dict] = []

    async def send_json(self, payload: dict) -> None:
        self.frames.append(payload)


def _setup_repo(tmp_path: Path, monkeypatch) -> Path:
    monkeypatch.setenv("YOUROS_HOME", str(tmp_path / "youros"))
    repo = tmp_path / "proj"
    repo.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr("services.decisions_store.resolve_repo_root", lambda repo_root=None: repo.resolve())
    monkeypatch.setattr("services.decision_trigger.team_sync.load_config", lambda: None)
    return repo


@pytest.mark.parametrize(
    "text",
    [
        "Let's use SQLite for now.",
        "Let's use blue for the button.",
        "let's use that for this",
        "Change the button color to blue",
        "let's switch to SQLite",
        "Should we use SQLite for the database?",
        "Maybe we should use SQLite for the database.",
        "Considering Postgres for the database.",
        'He said "let\'s use SQLite for the database."',
        "Let's use sk-1234567890abcdef1234 for the api_key.",
        "decision: pattern:tier:1 = fast",
        "Let's use SQLite for the database temporarily.",
        "Let's use SQLite for the database just for testing.",
        "x" * 1600,
    ],
)
@pytest.mark.asyncio
async def test_false_positives_and_guards_rejected(tmp_path, monkeypatch, text):
    repo = _setup_repo(tmp_path, monkeypatch)
    ws = _FakeWS()
    handled, remaining = await decision_trigger.handle(text, ws, repo_root=repo)
    assert handled is False
    assert ws.frames == []
    assert decisions_store.resolve_decisions(repo)["active_count"] == 0


@pytest.mark.asyncio
async def test_multi_sentence_reply_header_and_sibling_memory_interaction(tmp_path, monkeypatch):
    repo = _setup_repo(tmp_path, monkeypatch)
    ws = _FakeWS()

    # 1. Reply header with brackets inside quotes + question in second sentence
    msg1 = '[Replying to "Check [v2] plan"]\n\nLet\'s use SQLite for the database. Sound good?'
    handled, rem1 = await decision_trigger.handle(msg1, ws, repo_root=repo, source_provider="claude")
    assert handled is True
    assert "Sound good?" in rem1
    assert len(ws.frames) == 1
    assert ws.frames[0]["type"] == "decision_saved"
    assert ws.frames[0]["decision"]["normalized_key"] == "database"
    assert ws.frames[0]["decision"]["value"] == "SQLite"
    assert ws.frames[0]["decision"]["visibility"] == "private"
    assert ws.frames[0]["superseded_previous"] is False
    assert ws.frames[0]["previous_entry"] is None

    # 2. Decision + sibling memory trigger: remaining text keeps the memory sentence
    ws2 = _FakeWS()
    msg2 = "Let's use Zustand for state management. Also remember I hate emojis."
    handled2, rem2 = await decision_trigger.handle(msg2, ws2, repo_root=repo)
    assert handled2 is True
    assert "Also remember I hate emojis." in rem2
    assert "Zustand" not in rem2
    assert ws2.frames[0]["type"] == "decision_saved"

    # 3. Decision + "Forget about Postgres." -> allow_forget=False suppresses memory forget
    ws3 = _FakeWS()
    msg3 = "Let's use Vitest for test runner. Forget about Postgres."
    handled3, rem3 = await decision_trigger.handle(msg3, ws3, repo_root=repo)
    assert handled3 is True
    assert "Forget about Postgres." in rem3
    with patch.object(memory_trigger, "match_forget_trigger", side_effect=AssertionError("must not run forget")):
        await memory_trigger.handle(rem3, ws3, allow_forget=(not handled3))


@pytest.mark.asyncio
async def test_positive_whole_word_old_value_match_and_negation_guard(tmp_path, monkeypatch):
    repo = _setup_repo(tmp_path, monkeypatch)

    # Whole-word check: "Go" must NOT match "MongoDB"
    assert decision_trigger._positive_value_match("Go", "MongoDB") is False
    assert decision_trigger._positive_value_match("Go", "Use Go for services") is True
    # Negation check: "never use PostgreSQL" must NOT match "PostgreSQL"
    assert decision_trigger._positive_value_match("PostgreSQL", "never use PostgreSQL") is False
    assert decision_trigger._positive_value_match("PostgreSQL", "SQLite instead of PostgreSQL") is False
    assert decision_trigger._positive_value_match("PostgreSQL", "PostgreSQL 16") is True

    # Reversal matching an existing active decision MUST ask first (never overwrite automatically)
    decisions_store.record_decision("Database", "PostgreSQL", visibility="shared", repo_root=repo)
    ws = _FakeWS()
    handled, _ = await decision_trigger.handle(
        "Actually, let's switch from PostgreSQL to SQLite because local-first is simpler.",
        ws,
        repo_root=repo,
    )
    assert handled is True
    assert len(ws.frames) == 1
    frame = ws.frames[0]
    assert frame["type"] == "decision_ambiguous"
    assert frame["action"] == "save"
    assert frame["match_count"] == 1
    assert frame["exact_key_match"] is False
    assert frame["matches"][0]["key"] == "Database"
    assert frame["candidate"]["value"] == "SQLite"
    # Existing PostgreSQL decision MUST remain untouched on disk until user confirms Replace!
    assert decisions_store.resolve_decisions(repo)["active"][0]["value"] == "PostgreSQL"

    # Exact-key replacement also asks first with exact_key_match=True and leaves PostgreSQL untouched
    ws_exact = _FakeWS()
    h_exact, _ = await decision_trigger.handle("decision: Database = SQLite", ws_exact, repo_root=repo)
    assert h_exact is True
    assert len(ws_exact.frames) == 1
    assert ws_exact.frames[0]["type"] == "decision_ambiguous"
    assert ws_exact.frames[0]["action"] == "save"
    assert ws_exact.frames[0]["match_count"] == 1
    assert ws_exact.frames[0]["exact_key_match"] is True
    assert decisions_store.resolve_decisions(repo)["active"][0]["value"] == "PostgreSQL"

    # Identical-value no-op writes nothing, emits nothing, and returns handled=False
    ws_noop = _FakeWS()
    handled_noop, _ = await decision_trigger.handle("decision: Database = PostgreSQL", ws_noop, repo_root=repo)
    assert handled_noop is False
    assert ws_noop.frames == []


@pytest.mark.asyncio
async def test_fuzzy_and_multi_match_saves_and_retirements(tmp_path, monkeypatch):
    repo = _setup_repo(tmp_path, monkeypatch)

    # 1. Exact retirement vs 0-match retirement vs fuzzy retirement
    decisions_store.record_decision("Auth flow", "Clerk", repo_root=repo)
    decisions_store.record_decision("Login method", "OAuth", repo_root=repo)

    # 0-match retirement -> no-op, nothing emitted
    ws0 = _FakeWS()
    h0, _ = await decision_trigger.handle("Retire the caching decision.", ws0, repo_root=repo)
    assert h0 is False
    assert ws0.frames == []

    # Fuzzy retirement (2 domain matches: Auth flow + Login method) -> decision_ambiguous, never auto-retires
    ws_fuzz_ret = _FakeWS()
    h_fr, _ = await decision_trigger.handle("Retire the signin decision.", ws_fuzz_ret, repo_root=repo)
    assert h_fr is True
    assert len(ws_fuzz_ret.frames) == 1
    assert ws_fuzz_ret.frames[0]["type"] == "decision_ambiguous"
    assert ws_fuzz_ret.frames[0]["action"] == "retire"
    assert ws_fuzz_ret.frames[0]["match_count"] == 2
    assert decisions_store.resolve_decisions(repo)["active_count"] == 2

    # Exact retirement also asks first (decision_ambiguous, match_count=1) and leaves Auth flow active!
    ws_exact_ret = _FakeWS()
    h_er, _ = await decision_trigger.handle("Retire the Auth flow decision.", ws_exact_ret, repo_root=repo)
    assert h_er is True
    assert len(ws_exact_ret.frames) == 1
    assert ws_exact_ret.frames[0]["type"] == "decision_ambiguous"
    assert ws_exact_ret.frames[0]["action"] == "retire"
    assert ws_exact_ret.frames[0]["match_count"] == 1
    assert ws_exact_ret.frames[0]["exact_key_match"] is True
    assert ws_exact_ret.frames[0]["matches"][0]["normalized_key"] == "auth-flow"
    assert decisions_store.resolve_decisions(repo)["active_count"] == 2

    # 4+ fuzzy matches on save -> emits decision_ambiguous with match_count >= 4 and does NOT auto-save
    for i, name in enumerate(("Primary DB", "Analytics DB", "Backup Storage", "Local SQLite")):
        decisions_store.record_decision(name, f"Engine {i}", repo_root=repo)

    ws_4 = _FakeWS()
    h4, _ = await decision_trigger.handle("Let's use Postgres for the database.", ws_4, repo_root=repo)
    assert h4 is True
    assert len(ws_4.frames) == 1
    assert ws_4.frames[0]["type"] == "decision_ambiguous"
    assert ws_4.frames[0]["action"] == "save"
    assert ws_4.frames[0]["match_count"] >= 4
    # Must NOT have auto-saved a brand-new "database" topic
    assert "database" not in {d["normalized_key"] for d in decisions_store.resolve_decisions(repo)["active"]}


@pytest.mark.asyncio
async def test_lock_timeout_fails_open_and_never_writes_later(tmp_path, monkeypatch):
    repo = _setup_repo(tmp_path, monkeypatch)
    monkeypatch.setattr(decision_trigger, "LOCK_TIMEOUT_SECONDS", 0.1)

    target_path = decisions_store.primary_decisions_path(repo)
    lock_path = target_path.with_suffix(".jsonl.lock")

    acquired = threading.Event()
    release = threading.Event()

    def hold_lock():
        with atomic_io.exclusive_file_lock(lock_path):
            acquired.set()
            release.wait(timeout=5.0)

    t = threading.Thread(target=hold_lock)
    t.start()
    assert acquired.wait(timeout=2.0)
    try:
        ws = _FakeWS()
        handled, _ = await decision_trigger.handle("Let's use SQLite for the database.", ws, repo_root=repo)
        assert handled is False
        assert ws.frames == []
    finally:
        release.set()
        t.join(timeout=2.0)

    # Confirm nothing landed silently after lock was released
    assert decisions_store.resolve_decisions(repo)["active_count"] == 0


def test_chat_ws_normal_message_zero_decision_frames_and_follow_up_skips(tmp_path, monkeypatch):
    repo = _setup_repo(tmp_path, monkeypatch)

    async def fake_stream_anthropic(self, messages, websocket, **kwargs):
        await websocket.send_json({"type": "token", "data": "Hello!"})
        await websocket.send_json({"type": "done", "usage": {"input_tokens": 1, "output_tokens": 1}})
        return "Hello!"

    monkeypatch.setattr("services.chat_providers.ChatService.stream_anthropic", fake_stream_anthropic)
    monkeypatch.setattr("services.chat_providers.ChatService.agent_anthropic", fake_stream_anthropic)

    client = TestClient(main.app)
    with client.websocket_connect("/ws/chat") as ws:
        # 1. Normal chat message -> zero decision_* frames
        ws.send_json({
            "messages": [{"role": "user", "content": "How does the layout grid work?"}],
            "model": "claude",
            "tools": False,
        })
        frames_normal = []
        while True:
            msg = ws.receive_json()
            frames_normal.append(msg)
            if msg.get("type") == "done":
                break
        assert not any(str(f.get("type", "")).startswith("decision_") for f in frames_normal)

        # 2. follow_up_of skips decision detection even on an explicit decision phrase
        ws.send_json({
            "messages": [{"role": "user", "content": "Let's use SQLite for the database."}],
            "model": "claude",
            "tools": False,
            "follow_up_of": "msg-prev-1",
        })
        frames_followup = []
        while True:
            msg = ws.receive_json()
            frames_followup.append(msg)
            if msg.get("type") == "done":
                break
        assert not any(str(f.get("type", "")).startswith("decision_") for f in frames_followup)
        assert decisions_store.resolve_decisions(repo)["active_count"] == 0


@pytest.mark.asyncio
async def test_reply_header_with_sender_attached_block_dotted_identifiers_and_mentions(tmp_path, monkeypatch):
    repo = _setup_repo(tmp_path, monkeypatch)

    # 1. Exact ChatPanel.tsx [Replying to Claude: "..."]\n\n format must NOT save MongoDB
    ws_reply = _FakeWS()
    h_reply, _ = await decision_trigger.handle(
        '[Replying to Claude: "Let\'s use MongoDB for the database."]\n\nno, explain why',
        ws_reply,
        repo_root=repo,
    )
    assert h_reply is False
    assert ws_reply.frames == []
    assert decisions_store.resolve_decisions(repo)["active_count"] == 0

    # 2. [Attached: name - path] stripped cleanly
    ws_att = _FakeWS()
    h_att, _ = await decision_trigger.handle(
        "[Attached: notes.md - /tmp/notes.md]\nLet's use Next.js for the frontend.",
        ws_att,
        repo_root=repo,
    )
    assert h_att is True
    assert ws_att.frames[0]["type"] == "decision_saved"
    assert ws_att.frames[0]["decision"]["key"] == "frontend"
    assert ws_att.frames[0]["decision"]["value"] == "Next.js"

    # 3. Dotted identifiers and versions: "decision: frontend = Next.js", "Python 3.13", "Auth.js"
    c_struct = decision_trigger.extract_decision_candidate("decision: frontend = Next.js")
    assert c_struct is not None and c_struct.value == "Next.js"

    ws_py = _FakeWS()
    h_py, _ = await decision_trigger.handle("let's use Python 3.13 for the backend", ws_py, repo_root=repo)
    assert h_py is True
    assert ws_py.frames[0]["decision"]["value"] == "Python 3.13"

    # Switch auth from Clerk to Auth.js
    decisions_store.record_decision("auth", "Clerk", repo_root=repo)
    ws_auth = _FakeWS()
    h_auth, _ = await decision_trigger.handle("switch auth from Clerk to Auth.js", ws_auth, repo_root=repo)
    assert h_auth is True
    assert ws_auth.frames[0]["type"] == "decision_ambiguous"
    assert ws_auth.frames[0]["candidate"]["value"] == "Auth.js"
    assert ws_auth.frames[0]["exact_key_match"] is True

    # 4. Leading @mention stripped cleanly
    ws_mention = _FakeWS()
    h_m, _ = await decision_trigger.handle("@gemini let's use SQLite for the database", ws_mention, repo_root=repo)
    assert h_m is True
    assert ws_mention.frames[0]["type"] == "decision_saved"
    assert ws_mention.frames[0]["decision"]["normalized_key"] == "database"
    assert ws_mention.frames[0]["decision"]["value"] == "SQLite"


@pytest.mark.asyncio
async def test_expect_absent_race_emits_decision_ambiguous_instead_of_overwriting(tmp_path, monkeypatch):
    repo = _setup_repo(tmp_path, monkeypatch)

    real_record = decisions_store.record_decision
    raced = {"done": False}

    def racing_record(*args, **kwargs):
        if not raced["done"] and kwargs.get("expect_absent"):
            raced["done"] = True
            # Simulate a concurrent writer saving "cache" right before our lock acquisition
            real_record("cache", "Valkey", repo_root=repo)
        return real_record(*args, **kwargs)

    monkeypatch.setattr(decisions_store, "record_decision", racing_record)

    ws = _FakeWS()
    handled, _ = await decision_trigger.handle("Let's use Redis for cache.", ws, repo_root=repo)
    assert handled is True
    assert len(ws.frames) == 1
    assert ws.frames[0]["type"] == "decision_ambiguous"
    assert ws.frames[0]["action"] == "save"
    assert ws.frames[0]["exact_key_match"] is True
    assert ws.frames[0]["match_count"] == 1
    assert ws.frames[0]["matches"][0]["value"] == "Valkey"
    # Existing Valkey decision was NOT overwritten!
    assert decisions_store.resolve_decisions(repo)["active"][0]["value"] == "Valkey"
