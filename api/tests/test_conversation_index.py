"""The local conversation index: finds words, stays current, stays private."""

import json
import os
import stat

import pytest

from services import conversation_index as idx


def _line(role, text, ts="2026-12-01T10:00:00Z", **extra):
    return json.dumps(
        {"type": role, "timestamp": ts, "message": {"role": role, "content": text}, **extra}
    ) + "\n"


@pytest.fixture
def convo(tmp_path, monkeypatch):
    monkeypatch.setattr(idx, "_db_path", lambda: tmp_path / "cache" / "conversations.db")
    path = tmp_path / "s1.jsonl"
    path.write_text(_line("user", "Please review the coin payouts for hard games"))
    return path


def _write(path, text, bump):
    """Write and move the clock on, so the change is always visible."""
    path.write_text(text)
    now = path.stat().st_mtime_ns + bump * 1_000_000_000
    os.utime(path, ns=(now, now))


@pytest.mark.parametrize("query", ["coin payouts", "COIN", "payouts coin", "ayout", "go", "of"])
def test_finds_words_in_any_order_case_or_length(convo, query):
    hits = idx.search_conversations([convo], query)
    expected = [] if query in ("go", "of") else [str(convo)]
    assert [h["path"] for h in hits] == expected


def test_short_words_and_symbols_are_matched_literally(convo):
    _write(convo, _line("user", 'P1 is "50%" off'), 1)
    assert idx.search_conversations([convo], "p1")
    assert idx.search_conversations([convo], '"50%"')
    assert not idx.search_conversations([convo], "p2")
    assert idx.search_conversations([convo], "  ") == []


def test_snippet_shows_the_matching_part(convo):
    _write(convo, _line("assistant", "filler " * 100 + "the winter festival repeats " + "tail " * 100), 1)
    snippet = idx.search_conversations([convo], "winter festival")[0]["snippet"]
    assert "winter festival repeats" in snippet
    assert len(snippet) < 200


def test_snippet_drops_formatting_marks(convo):
    _write(convo, _line("assistant", "## Plan\n- **Snow** falls in `town` 3 * 2"), 1)
    assert idx.search_conversations([convo], "snow")[0]["snippet"] == "Plan Snow falls in town 3 * 2"


def test_new_messages_are_added_without_duplicates(convo):
    idx.search_conversations([convo], "coin")
    _write(convo, convo.read_text() + _line("assistant", "Snowy sled hill"), 1)
    assert idx.search_conversations([convo], "sled hill")
    assert len(idx.search_conversations([convo], "coin")) == 1


def test_half_written_line_is_picked_up_once_finished(convo):
    full = _line("user", "Quilting station")
    start = convo.read_text()
    _write(convo, start + full[:30], 1)
    assert not idx.search_conversations([convo], "quilting")
    _write(convo, start + full, 2)
    assert idx.search_conversations([convo], "quilting")


def test_replaced_and_deleted_conversations_are_forgotten(convo):
    idx.search_conversations([convo], "coin")
    _write(convo, _line("user", "Short"), 1)
    assert not idx.search_conversations([convo], "coin")
    assert idx.search_conversations([convo], "short")
    assert not idx.search_conversations([], "short")


def test_skips_things_nobody_said(convo):
    _write(
        convo,
        _line("user", "hidden ping", isMeta=True)
        + _line("user", "Real words <system-reminder>secret rules</system-reminder>")
        + "not json\n",
        1,
    )
    assert not idx.search_conversations([convo], "hidden")
    assert not idx.search_conversations([convo], "secret")
    assert idx.search_conversations([convo], "real words")


def test_exact_phrase_first_then_newest(convo, tmp_path):
    old, new = tmp_path / "old.jsonl", tmp_path / "new.jsonl"
    exact = tmp_path / "exact.jsonl"
    old.write_text(_line("user", "sled on the hill", "2026-01-01T00:00:00Z"))
    new.write_text(_line("user", "hill with a sled", "2026-06-01T00:00:00Z"))
    exact.write_text(_line("user", "sled hill", "2025-01-01T00:00:00Z"))
    hits = idx.search_conversations([old, new, exact], "sled hill")
    assert [h["path"] for h in hits] == [str(exact), str(new), str(old)]


@pytest.mark.skipif(os.name == "nt", reason="Windows uses access lists")
def test_index_is_owner_only(convo):
    idx.search_conversations([convo], "coin")
    assert stat.S_IMODE(idx._db_path().stat().st_mode) == 0o600
