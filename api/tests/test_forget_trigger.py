"""Tests for F2 forget trigger (→1538).

Covers:
- 6+ natural phrasings that fire the forget trigger
- 2 false-positive guards (forget when / forget to <verb>)
- match_forget_trigger returns None for non-forget messages
- remove_bullet: single match removes + returns text
- remove_bullet: multiple matches returns candidate list
- remove_bullet: no match returns None
- handle() emits memory_removed on successful removal
- handle() emits memory_remove_ambiguous on multiple matches
- handle() emits memory_remove_failed on no match
- Undo: restore_undo() restores pre-removal content
"""

from __future__ import annotations

import pytest
from unittest.mock import AsyncMock, patch

import services.user_memory_store as store
from services.memory_trigger import match_forget_trigger, handle as trigger_handle


@pytest.fixture(autouse=True)
def tmp_memory_path(tmp_path, monkeypatch):
    mem_file = tmp_path / "MEMORY.md"
    monkeypatch.setattr(store, "_MEMORY_PATH", mem_file)
    store._cached_mtime = -1.0
    store._cached_content = ""
    yield mem_file
    store._cached_mtime = -1.0
    store._cached_content = ""


class TestMatchForgetTrigger:
    """match_forget_trigger returns extracted text or None."""

    def test_bare_forget(self):
        assert match_forget_trigger("forget I prefer plain language") == "I prefer plain language"

    def test_forget_with_comma(self):
        assert match_forget_trigger("forget, I hate jargon") == "I hate jargon"

    def test_forget_with_colon(self):
        assert match_forget_trigger("forget: plain language preference") == "plain language preference"

    def test_stop_remembering(self):
        assert match_forget_trigger("stop remembering that I like bullet points") is not None

    def test_never_mind(self):
        assert match_forget_trigger("never mind about plain language") is not None

    def test_please_forget_prefix(self):
        assert match_forget_trigger("please forget I prefer plain language") is not None

    def test_can_you_forget(self):
        assert match_forget_trigger("can you forget that I hate jargon") is not None

    def test_returns_none_for_unrelated(self):
        assert match_forget_trigger("what do you remember about me") is None

    # False-positive guards
    def test_forget_when_is_excluded(self):
        assert match_forget_trigger("forget when we talked about this") is None

    def test_forget_to_verb_is_excluded(self):
        assert match_forget_trigger("forget to send that email") is None

    def test_mid_message_bare_forget_is_excluded(self):
        assert (
            match_forget_trigger(
                "The layout is off. Forget the sidebar. Fix the header instead."
            )
            is None
        )

    def test_multi_sentence_leading_bare_forget_is_excluded(self):
        assert (
            match_forget_trigger("Forget the sidebar. Fix the header instead.")
            is None
        )

    def test_multi_sentence_never_mind_is_excluded(self):
        assert (
            match_forget_trigger("Never mind the sidebar. Fix the header instead.")
            is None
        )

    def test_mid_message_explicit_memory_phrases_still_match(self):
        assert (
            match_forget_trigger(
                "The layout is off. Stop remembering my default browser. Fix the header instead."
            )
            == "my default browser"
        )
        assert (
            match_forget_trigger("By the way, don't remember my timezone.")
            == "my timezone"
        )
        assert (
            match_forget_trigger("Fix the header. Also, remove em-dashes from your memory.")
            == "em-dashes"
        )
        assert (
            match_forget_trigger("Fix the header. Also, remove em-dashes from saved memory.")
            == "em-dashes"
        )
        assert (
            match_forget_trigger("Fix the header. Also, remove em-dashes from chat memory.")
            == "em-dashes"
        )
        assert (
            match_forget_trigger("Quick note. Delete plain language from my memory.")
            == "plain language"
        )
        explicit_forget = match_forget_trigger(
            "By the way, forget that I hate em-dashes. Let's work on the header."
        )
        assert explicit_forget is not None
        assert "em-dashes" in explicit_forget
        explicit_pref = match_forget_trigger(
            "Also, forget my preference about em-dashes. Now check the layout."
        )
        assert explicit_pref is not None
        assert "em-dashes" in explicit_pref
        explicit_rule = match_forget_trigger(
            "Also, forget my rule about dark mode. Now check the layout."
        )
        assert explicit_rule is not None
        assert "dark mode" in explicit_rule

    def test_mid_message_everyday_nouns_and_ram_memory_are_excluded(self):
        """Ordinary messages mentioning settings/defaults/notes or RAM memory must not fire."""
        assert (
            match_forget_trigger(
                "The layout is off. Forget the settings page. Fix the header instead."
            )
            is None
        )
        assert (
            match_forget_trigger(
                "The layout is off. Forget the default theme. Fix the header instead."
            )
            is None
        )
        assert (
            match_forget_trigger(
                "The layout is off. Forget the notes view. Fix the header instead."
            )
            is None
        )
        assert (
            match_forget_trigger(
                "Fix the logout bug. Delete new users from memory after the test."
            )
            is None
        )
        assert (
            match_forget_trigger("Delete new users from memory after the test.")
            is None
        )
        assert (
            match_forget_trigger("Remove expired sessions from memory.")
            is None
        )
        assert (
            match_forget_trigger("Forget the settings page.")
            is None
        )
        assert (
            match_forget_trigger("Forget the settings page for now.")
            is None
        )

    def test_dedicated_forget_about_ui_or_dev_targets_are_excluded(self):
        """R3 SHOULD 3 & R4 SHOULD 1: 'Forget [about] [the/my/our] ...' UI/dev targets must not delete memory."""
        for phrase in (
            "Forget about the settings page",
            "Forget about the settings page.",
            "Forget about the release notes",
            "Forget about the login tests",
            "Forget all about the settings page",
            "Forget about those login tests",
            "Forget about the tests",
            "Forget about the notes",
            # R4 SHOULD 1 exact counterexamples and possessive/bare variants
            "Forget about my settings page",
            "Forget about my settings page.",
            "Forget about settings page",
            "Forget about our release notes",
            "Forget about release notes",
            "Forget about my login tests",
            "Forget my settings page",
            "Forget settings page",
            "Forget our release notes",
        ):
            assert match_forget_trigger(phrase) is None, f"Unexpected forget match on: {phrase!r}"

    def test_genuine_personal_memory_forgets_still_match(self):
        """Genuine personal memory forgets continue to work after R3 SHOULD 3 and R4 SHOULD 1 guards."""
        assert match_forget_trigger("forget plain language") == "plain language"
        assert match_forget_trigger("forget Arc") == "Arc"
        assert match_forget_trigger("forget my birthday") == "my birthday"
        assert match_forget_trigger("forget about plain language") is not None
        assert match_forget_trigger("forget about my birthday") is not None
        assert match_forget_trigger("forget my dark mode preference") is not None
        assert match_forget_trigger("forget about my dark mode preference") is not None
        assert match_forget_trigger("forget my default browser") is not None
        assert match_forget_trigger("forget about my default browser") is not None
        assert match_forget_trigger("forget my rule about dark mode") is not None
        assert match_forget_trigger("forget I prefer tabs") is not None


class TestRemoveBullet:
    """user_memory_store.remove_bullet(text) — single / ambiguous / no-match."""

    def _seed(self, tmp_memory_path, content: str):
        tmp_memory_path.write_text(content, encoding="utf-8")
        store._cached_mtime = -1.0
        store._cached_content = ""

    def test_single_match_removes_and_returns_text(self, tmp_memory_path):
        self._seed(tmp_memory_path, "# Preferences\n- Use plain language. <!-- added 2026-01-01T00:00Z -->\n- No jargon.\n")
        result = store.remove_bullet("plain language")
        assert isinstance(result, str)
        assert "plain language" in result.lower()
        content = tmp_memory_path.read_text(encoding="utf-8")
        assert "plain language" not in content.lower()
        assert "No jargon" in content

    def test_multiple_matches_returns_candidate_list(self, tmp_memory_path):
        self._seed(tmp_memory_path, "# Preferences\n- Use plain language.\n- Always use plain speech.\n")
        result = store.remove_bullet("plain")
        assert isinstance(result, list)
        assert len(result) == 2

    def test_no_match_returns_none(self, tmp_memory_path):
        self._seed(tmp_memory_path, "# Preferences\n- Use plain language.\n")
        result = store.remove_bullet("completely unrelated topic xyz")
        assert result is None

    def test_case_insensitive_match(self, tmp_memory_path):
        self._seed(tmp_memory_path, "# Preferences\n- Use Plain Language.\n")
        result = store.remove_bullet("plain language")
        assert isinstance(result, str)

    def test_removes_correct_bullet_leaves_others(self, tmp_memory_path):
        self._seed(tmp_memory_path, "# Preferences\n- No jargon.\n- Use plain language.\n- Be concise.\n")
        store.remove_bullet("plain language")
        content = tmp_memory_path.read_text(encoding="utf-8")
        assert "No jargon" in content
        assert "Be concise" in content


class TestRestoreUndo:
    """restore_undo() restores the snapshot taken before remove_bullet."""

    def _seed(self, tmp_memory_path, content: str):
        tmp_memory_path.write_text(content, encoding="utf-8")
        store._cached_mtime = -1.0
        store._cached_content = ""

    def test_undo_restores_removed_bullet(self, tmp_memory_path):
        self._seed(tmp_memory_path, "# Preferences\n- Use plain language.\n- No jargon.\n")
        store.remove_bullet("plain language")
        content_after_remove = tmp_memory_path.read_text(encoding="utf-8")
        assert "plain language" not in content_after_remove.lower()

        store.restore_undo()
        content_after_undo = tmp_memory_path.read_text(encoding="utf-8")
        assert "plain language" in content_after_undo.lower()

    def test_undo_with_no_snapshot_is_noop(self, tmp_memory_path):
        self._seed(tmp_memory_path, "# Preferences\n- Use plain language.\n")
        store._undo_snapshot = None
        result = store.restore_undo()
        assert result is False


class TestHandleForget:
    """handle() dispatches forget → store → websocket events."""

    def _seed(self, tmp_memory_path, content: str):
        tmp_memory_path.write_text(content, encoding="utf-8")
        store._cached_mtime = -1.0
        store._cached_content = ""

    @pytest.mark.asyncio
    async def test_single_match_emits_memory_removed(self, tmp_memory_path):
        self._seed(tmp_memory_path, "# Preferences\n- Use plain language.\n")
        ws = AsyncMock()
        result = await trigger_handle("forget plain language", ws)
        assert result is True
        types = [c.args[0]["type"] for c in ws.send_json.call_args_list]
        assert "memory_removed" in types

    @pytest.mark.asyncio
    async def test_ambiguous_match_emits_memory_remove_ambiguous(self, tmp_memory_path):
        self._seed(tmp_memory_path, "# Preferences\n- Use plain language.\n- Always use plain speech.\n")
        ws = AsyncMock()
        await trigger_handle("forget plain", ws)
        types = [c.args[0]["type"] for c in ws.send_json.call_args_list]
        assert "memory_remove_ambiguous" in types

    @pytest.mark.asyncio
    async def test_no_match_emits_memory_remove_failed(self, tmp_memory_path):
        self._seed(tmp_memory_path, "# Preferences\n- Use plain language.\n")
        ws = AsyncMock()
        await trigger_handle("forget something completely unrelated xyz123", ws)
        types = [c.args[0]["type"] for c in ws.send_json.call_args_list]
        assert "memory_remove_failed" in types

    @pytest.mark.asyncio
    async def test_non_forget_message_not_handled_as_forget(self, tmp_memory_path):
        self._seed(tmp_memory_path, "# Preferences\n- Use plain language.\n")
        ws = AsyncMock()
        result = await trigger_handle("remember I like bullet points", ws)
        assert result is True
        types = [c.args[0]["type"] for c in ws.send_json.call_args_list]
        assert "memory_removed" not in types
        assert "memory_added" in types

    @pytest.mark.asyncio
    async def test_ordinary_mid_message_forget_preserves_saved_sidebar_memory(
        self, tmp_memory_path
    ):
        """Ordinary task messages containing 'Forget the sidebar.' must never delete memories."""
        self._seed(
            tmp_memory_path,
            "# Preferences\n- Always keep the sidebar open on my Mac\n",
        )
        ws = AsyncMock()
        result = await trigger_handle(
            "The layout is off. Forget the sidebar. Fix the header instead.",
            ws,
        )
        assert result is False
        ws.send_json.assert_not_called()
        content = tmp_memory_path.read_text(encoding="utf-8")
        assert "Always keep the sidebar open on my Mac" in content

    @pytest.mark.asyncio
    async def test_ordinary_forget_settings_page_preserves_saved_memory(
        self, tmp_memory_path
    ):
        """R2 BLOCKER 3a: 'Forget the settings page.' in a layout message must not delete memory."""
        self._seed(
            tmp_memory_path,
            "# Preferences\n- Always keep the settings page in dark mode\n",
        )
        ws = AsyncMock()
        result = await trigger_handle(
            "The layout is off. Forget the settings page. Fix the header instead.",
            ws,
        )
        assert result is False
        ws.send_json.assert_not_called()
        content = tmp_memory_path.read_text(encoding="utf-8")
        assert "Always keep the settings page in dark mode" in content

    @pytest.mark.asyncio
    async def test_coding_delete_from_memory_preserves_saved_memory(
        self, tmp_memory_path
    ):
        """R2 BLOCKER 3b: coding 'Delete ... from memory' (RAM) must not delete saved memory."""
        self._seed(
            tmp_memory_path,
            "# Preferences\n- Show dates for new users in US format\n",
        )
        ws = AsyncMock()
        result = await trigger_handle(
            "Fix the logout bug. Delete new users from memory after the test.",
            ws,
        )
        assert result is False
        ws.send_json.assert_not_called()
        content = tmp_memory_path.read_text(encoding="utf-8")
        assert "Show dates for new users in US format" in content

    @pytest.mark.asyncio
    async def test_dedicated_forget_unique_term_removes_fact(self, tmp_memory_path):
        """Dedicated 'forget Arc' still removes 'My default browser is Arc'."""
        self._seed(
            tmp_memory_path,
            "# Facts\n- My default browser is Arc\n",
        )
        ws = AsyncMock()
        result = await trigger_handle("forget Arc", ws)
        assert result is True
        types = [c.args[0]["type"] for c in ws.send_json.call_args_list]
        assert "memory_removed" in types
        assert "Arc" not in tmp_memory_path.read_text(encoding="utf-8")

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "message,saved_memory",
        [
            (
                "Forget about the settings page",
                "# Preferences\n- Always keep the settings page in dark mode\n",
            ),
            (
                "Forget about the release notes",
                "# Preferences\n- Always keep release notes short and plain\n",
            ),
            (
                "Forget about the login tests",
                "# Facts\n- We run login tests before every push\n",
            ),
            # R4 SHOULD 1 exact counterexamples
            (
                "Forget about my settings page",
                "# Preferences\n- Always keep the settings page in dark mode\n",
            ),
            (
                "Forget about settings page",
                "# Preferences\n- Always keep the settings page in dark mode\n",
            ),
            (
                "Forget about our release notes",
                "# Preferences\n- Always keep release notes short and plain\n",
            ),
        ],
    )
    async def test_dedicated_forget_about_task_targets_preserves_saved_memories(
        self, tmp_memory_path, message, saved_memory
    ):
        """R3 SHOULD 3: standalone 'Forget about the ...' task phrases must not delete memories."""
        self._seed(tmp_memory_path, saved_memory)
        ws = AsyncMock()
        result = await trigger_handle(message, ws)
        assert result is False
        ws.send_json.assert_not_called()
        assert tmp_memory_path.read_text(encoding="utf-8") == saved_memory
