"""Tests for services.memory_trigger (FR-002, FR-003, FR-005).

Covers:
- match_forget_trigger detects 'forget X', 'stop remembering X', 'never mind X'
- match_forget_trigger respects exclusions (forget when, forget to verb)
- match_trigger still fires on remember/i prefer/always/from now on
- handle() dispatches to the forget path and emits correct websocket events
- handle() dispatches to the remember path and emits memory_added
- handle() returns False for neutral messages
"""

from __future__ import annotations

import pytest
from unittest.mock import AsyncMock, patch

import services.user_memory_store as store
import services.memory_trigger as trigger


@pytest.fixture(autouse=True)
def isolated_memory(tmp_path, monkeypatch):
    mem_file = tmp_path / "MEMORY.md"
    monkeypatch.setattr(store, "_MEMORY_PATH", mem_file)
    store._cached_mtime = -1.0
    store._cached_content = ""
    store._undo_snapshot = None
    yield mem_file
    store._cached_mtime = -1.0
    store._cached_content = ""
    store._undo_snapshot = None


# ---------------------------------------------------------------------------
# match_forget_trigger — positive cases
# ---------------------------------------------------------------------------


class TestMatchForgetTrigger:
    def test_bare_forget(self):
        assert trigger.match_forget_trigger("forget plain language") == "plain language"

    def test_forget_with_comma(self):
        assert trigger.match_forget_trigger("forget, plain language") == "plain language"

    def test_forget_with_colon(self):
        assert trigger.match_forget_trigger("forget: plain language") == "plain language"

    def test_stop_remembering(self):
        assert trigger.match_forget_trigger("stop remembering use plain language") == "use plain language"

    def test_never_mind(self):
        result = trigger.match_forget_trigger("never mind that I prefer plain language")
        assert result is not None
        assert "plain language" in result

    def test_never_mind_about(self):
        result = trigger.match_forget_trigger("never mind about the plain language preference")
        assert result is not None

    def test_conversational_prefix_please_forget(self):
        result = trigger.match_forget_trigger("please forget plain language")
        assert result == "plain language"

    def test_conversational_prefix_can_you_forget(self):
        result = trigger.match_forget_trigger("can you forget plain language")
        assert result == "plain language"


# ---------------------------------------------------------------------------
# match_forget_trigger — exclusions (must NOT fire)
# ---------------------------------------------------------------------------


class TestMatchForgetTriggerExclusions:
    def test_forget_when_not_triggered(self):
        assert trigger.match_forget_trigger("forget when we launched") is None

    def test_forget_to_verb_not_triggered(self):
        assert trigger.match_forget_trigger("forget to pick up milk") is None

    def test_neutral_message_not_triggered(self):
        assert trigger.match_forget_trigger("what do you remember about me?") is None

    def test_remember_phrase_not_triggered(self):
        assert trigger.match_forget_trigger("remember I prefer plain language") is None


# ---------------------------------------------------------------------------
# match_trigger — remember patterns still fire
# ---------------------------------------------------------------------------


class TestMatchTrigger:
    def test_remember(self):
        assert trigger.match_trigger("remember I prefer plain language") is not None

    def test_i_prefer(self):
        assert trigger.match_trigger("I prefer plain language") is not None

    def test_always(self):
        assert trigger.match_trigger("always use plain language") is not None

    def test_from_now_on(self):
        assert trigger.match_trigger("from now on use plain language") is not None

    def test_forget_phrase_not_triggered_by_remember(self):
        assert trigger.match_trigger("forget plain language") is None

    def test_stop_remembering_not_triggered_by_remember(self):
        assert trigger.match_trigger("stop remembering plain language") is None


# ---------------------------------------------------------------------------
# classify_section
# ---------------------------------------------------------------------------


class TestClassifySection:
    def test_plain_preference_classified_as_preference(self):
        assert trigger.classify_section("use plain language") == "Preferences"

    def test_i_am_classified_as_fact(self):
        assert trigger.classify_section("I am a product manager") == "Facts"

    def test_my_name_is_classified_as_fact(self):
        assert trigger.classify_section("my name is Tori") == "Facts"


# ---------------------------------------------------------------------------
# handle() — forget path websocket events
# ---------------------------------------------------------------------------


class TestHandleForgetPath:
    @pytest.mark.asyncio
    async def test_forget_single_match_emits_memory_removed(self, isolated_memory):
        """After writing a bullet, forgetting it emits memory_removed."""
        store.append_bullet("Preferences", "use plain language")
        ws = AsyncMock()
        result = await trigger.handle("forget plain language", ws)
        assert result is True
        sent_types = [call.args[0]["type"] for call in ws.send_json.call_args_list]
        assert "memory_removed" in sent_types

    @pytest.mark.asyncio
    async def test_forget_no_match_emits_memory_remove_failed(self, isolated_memory):
        """Forgetting a phrase that doesn't match any bullet emits memory_remove_failed."""
        ws = AsyncMock()
        result = await trigger.handle("forget my birthday", ws)
        assert result is True
        sent_types = [call.args[0]["type"] for call in ws.send_json.call_args_list]
        assert "memory_remove_failed" in sent_types

    @pytest.mark.asyncio
    async def test_forget_ambiguous_emits_memory_remove_ambiguous(self, isolated_memory):
        """When multiple bullets match, ambiguous event is emitted with candidates."""
        store.append_bullet("Preferences", "use plain language always")
        store.append_bullet("Preferences", "use plain speech always")
        ws = AsyncMock()
        result = await trigger.handle("forget plain", ws)
        assert result is True
        sent_types = [call.args[0]["type"] for call in ws.send_json.call_args_list]
        assert "memory_remove_ambiguous" in sent_types
        ambig_call = next(c for c in ws.send_json.call_args_list if c.args[0]["type"] == "memory_remove_ambiguous")
        assert len(ambig_call.args[0]["data"]) >= 2

    @pytest.mark.asyncio
    async def test_stop_remembering_removes_bullet(self, isolated_memory):
        """'stop remembering X' also triggers the forget path."""
        store.append_bullet("Preferences", "use plain language")
        ws = AsyncMock()
        result = await trigger.handle("stop remembering use plain language", ws)
        assert result is True
        sent_types = [call.args[0]["type"] for call in ws.send_json.call_args_list]
        assert "memory_removed" in sent_types


# ---------------------------------------------------------------------------
# handle() — remember path websocket events
# ---------------------------------------------------------------------------


class TestHandleRememberPath:
    @pytest.mark.asyncio
    async def test_remember_emits_memory_added(self, isolated_memory):
        ws = AsyncMock()
        result = await trigger.handle("remember I prefer plain language", ws)
        assert result is True
        sent_types = [call.args[0]["type"] for call in ws.send_json.call_args_list]
        assert "memory_added" in sent_types

    @pytest.mark.asyncio
    async def test_neutral_message_returns_false(self, isolated_memory):
        ws = AsyncMock()
        result = await trigger.handle("what is the capital of France?", ws)
        assert result is False
        ws.send_json.assert_not_called()


# ---------------------------------------------------------------------------
# Natural-language automatic capture (Option B)
# ---------------------------------------------------------------------------


class TestNaturalMemoryCapture:
    @pytest.mark.parametrize(
        "message,expected_fragment,expected_section",
        [
            ("I hate em-dashes", "em-dashes", "Preferences"),
            ("I dislike verbose answers", "verbose answers", "Preferences"),
            ("I can't stand walls of text", "walls of text", "Preferences"),
            ("Please never use em-dashes", "em-dashes", "Preferences"),
            ("Don't ever commit plan files to main", "commit plan files", "Preferences"),
            ("Make sure you always lead with your recommendation", "lead with your recommendation", "Preferences"),
            ("Going forward, keep answers under 5 lines", "keep answers under 5 lines", "Preferences"),
            ("Stop using corporate jargon", "corporate jargon", "Preferences"),
            ("My default browser is Arc", "default browser is Arc", "Facts"),
            ("We use pytest for backend tests", "pytest for backend tests", "Facts"),
            ("I use pnpm instead of npm", "pnpm instead of npm", "Facts"),
            ("I'm working on Treehouse Hideaway", "Treehouse Hideaway", "Facts"),
            ("Call me Tori", "Tori", "Facts"),
            ("Please call me Tori", "Tori", "Facts"),
            ("My name is Tori", "Tori", "Facts"),
            ("My timezone is Central", "timezone is Central", "Facts"),
            ("Always write safe code", "write safe code", "Preferences"),
            ("Always make sure tests pass", "make sure tests pass", "Preferences"),
            ("Always make sure the tests pass", "make sure the tests pass", "Preferences"),
            ("Always make sure my tests pass before pushing", "make sure my tests pass", "Preferences"),
            ("Always test login flows before release", "test login flows", "Preferences"),
            ("Always write clean code for the frontend", "write clean code for the frontend", "Preferences"),
            ("I prefer wired over wifi", "wired over wifi", "Preferences"),
            ("I prefer a combination of short bullets and plain English", "combination of short bullets", "Preferences"),
            # Harmless wifi quality/status and non-security combo notes
            ("Remember my wifi is slow upstairs", "wifi is slow upstairs", "Facts"),
            ("Keep in mind my wifi is flaky in the office", "wifi is flaky in the office", "Facts"),
            ("Remember our wifi is weak in the basement", "wifi is weak in the basement", "Preferences"),
            ("Remember my wifi is down right now", "wifi is down right now", "Facts"),
            ("Remember my wifi is spotty", "wifi is spotty", "Facts"),
            ("Remember my wifi is fast", "wifi is fast", "Facts"),
            ("Remember my wifi is unreliable", "wifi is unreliable", "Facts"),
            ("Remember my wifi is back up", "wifi is back up", "Facts"),
            ("Remember my wifi is super slow", "wifi is super slow", "Facts"),
            ("Remember my favorite combo is burger and fries", "favorite combo is burger and fries", "Facts"),
            ("Keep in mind my favorite color combo is navy and cream", "favorite color combo is navy and cream", "Facts"),
            ("I prefer the coffee and croissant combo", "coffee and croissant combo", "Preferences"),
        ],
    )
    def test_natural_durable_statements_match(self, message, expected_fragment, expected_section):
        extracted = trigger.match_trigger(message)
        assert extracted is not None, f"Expected trigger to match: {message!r}"
        assert expected_fragment.lower() in extracted.lower()
        assert trigger.classify_section(extracted) == expected_section

    @pytest.mark.parametrize(
        "message,expected_fragment",
        [
            (
                "Can you check why the login button broke? Also, please never use em-dashes in your replies.",
                "em-dashes",
            ),
            (
                "Thanks for the update! By the way, my default browser is Arc.",
                "default browser is Arc",
            ),
            (
                "Fix the button padding, and make sure you always lead with your recommendation.",
                "lead with your recommendation",
            ),
            (
                "Look at this sidebar layout. We use Tailwind for styling across the app.",
                "Tailwind for styling",
            ),
        ],
    )
    def test_mid_message_durable_capture(self, message, expected_fragment):
        extracted = trigger.match_trigger(message)
        assert extracted is not None, f"Expected mid-message trigger to match: {message!r}"
        assert expected_fragment.lower() in extracted.lower()

    @pytest.mark.asyncio
    async def test_harmless_wifi_status_and_combo_notes_save_to_memory(self, isolated_memory):
        samples = [
            "Remember my wifi is slow upstairs",
            "Keep in mind my wifi is flaky in the office",
            "Remember my favorite combo is burger and fries",
            "Keep in mind my favorite color combo is navy and cream",
            "I prefer the coffee and croissant combo",
        ]
        for msg in samples:
            ws = AsyncMock()
            fired = await trigger.handle(msg, ws)
            assert fired is True, f"Expected memory to save for: {msg!r}"
            sent_types = [c.args[0]["type"] for c in ws.send_json.call_args_list]
            assert sent_types == ["memory_added"]
        content = isolated_memory.read_text(encoding="utf-8")
        assert "wifi is slow upstairs" in content
        assert "wifi is flaky in the office" in content
        assert "favorite combo is burger and fries" in content
        assert "favorite color combo is navy and cream" in content
        assert "coffee and croissant combo" in content


# ---------------------------------------------------------------------------
# Strict false-positive guards (must NEVER pollute memory)
# ---------------------------------------------------------------------------


class TestFalsePositiveGuards:
    @pytest.mark.parametrize(
        "message",
        [
            # Questions
            "Why does it always crash on startup?",
            "Should we use pytest for this?",
            "Do I prefer tabs or spaces?",
            "What am I working on today?",
            "Can we use Tailwind for this component?",
            "Is my default browser set to Arc?",
            # Ephemeral debugging and one-off task instructions
            "Don't touch ChatPanel.tsx",
            "Please don't commit yet",
            "I hate this bug",
            "I hate when this crashes",
            "I'm working on fixing this bug right now",
            "I'm working on it",
            "Make sure you fix this test today",
            "It always fails on CI",
            "This function never returns",
            "Never edit api/routers/chat.py",
            "Let's use pytest for this test",
            "We used pytest yesterday",
            "If we use pytest, does it pass?",
            # Code snippets, logs, stack traces, quoted strings
            "Here is the snippet:\n```python\n# always use utf-8\nraise ValueError('I hate em-dashes')\n```\nCan you check it?",
            "Traceback (most recent call last):\n  File 'app.py', line 12\nValueError: always failed",
            'The user message says "I hate em-dashes"',
            '{"rule": "always use plain language"}',
            # Forget phrases must not trigger remember
            "forget that I hate em-dashes",
            "stop remembering that my default browser is Arc",
            # Idioms, polite filler, and one-off multiple-choice replies
            "Always good to know.",
            "Never better!",
            "Call me back later",
            "Call me crazy",
            "I hate to bother you. Please fix the sidebar.",
            "I prefer option B",
            "I prefer the second one",
            # One-off UI/code task instructions (SHOULD 3)
            "Stop showing the banner when the user is offline",
            "Stop showing the modal on page load",
            "Stop adding a border to the card when loading",
            "Avoid putting the button in the header on mobile",
            # One-off contextual choice replies (SHOULD 3)
            "I prefer the second approach",
            "I prefer the first option",
            "I prefer the other way",
            "I prefer approach 2",
            "I'd rather go with the second approach",
            "I prefer the latter",
            # Pasted emails, quoted blocks, and ambiguous "Call me ..." (SHOULD 3)
            "From: Dave <dave@example.com>\nSubject: Quick sync\n\nHi Tori,\nThanks for sending the deck. Call me Dave.\nBest,\nDave",
            "From: Dave <dave@example.com>\nSubject: Intro\n\nHi Tori,\nPlease call me Dave.\nBest,\nDave",
            "Hi Tori,\nThanks for the update.\nCall me Dave.\nBest,\nDave",
            "Can you reply to this email?\n\nHi, I'm the new rep. Call me Dave.",
            "> Thanks for reaching out!\n> Call me Dave.",
            "Thanks for sending the doc. Call me Dave.",
            "Call me Dave at 5pm",
            "Call me Dave tomorrow",
            'He wrote: "Hi Tori. Call me Dave."',
            # Secrets, API keys, tokens, passwords, SSNs, private keys (SHOULD 3)
            "Remember my API key is " + "sk-" + "1234567890abcdef1234567890abcdef",
            "Remember my API key is " + "sk-" + "ant-api03-1234567890abcdef123456",
            "Remember my apikey is secret123456",
            "Remember my password is correct-horse-battery-staple",
            "Remember my passcode is 4829",
            "Keep in mind my secret key is topsecret123",
            "Remember my access token is tok_live_987654",
            "Remember my auth token is abcdef123456",
            "Remember my private key is in my home folder",
            "Remember Bearer abc123def456ghi789",
            "Remember my SSN is 123-45-6789",
            "Remember " + "AIza" + "SyB1234567890abcdef1234567890abcde",
            "Remember " + "ghp_" + "1234567890abcdef1234567890abcdef",
            "Remember " + "xoxb-" + "1234567890-abcdef123456",
            "Remember " + "eyJ" + "hbGciOiJIUzI1NiJ9." + "eyJ" + "zdWIiOiIxMjM0NTY3ODkwIn0.sig1234567890",
            "Remember " + "-----BEGIN " + "RSA PRIVATE KEY-----\nMIIEowIBAAKCAQEA",
            # R2 SHOULD 1: expanded secret, token, password, PIN, and credential phrasings
            "Remember my AWS secret is " + "wJalrXUtn" + "FEMI/K7MDENG/bPxRfiCY",
            "Remember my token is " + "tok_live_" + "9876543210abcdef",
            "Remember the passwords are " + "alpha-123" + " and " + "beta-456",
            "Remember my pin number is 4829",
            "Keep in mind my AWS secret is " + "demo-aws-" + "secret-999",
            "From now on my token is " + "demo-tok-" + "abc123",
            "Remember my secrets are stored in 1Password",
            "Remember my tokens are rotated every Monday",
            "Remember my passcodes are 1234 and 5678",
            "Remember my pin code is 4829",
            "Remember my pin is 4829",
            "Remember the pins are 1234 and 5678",
            "Remember my credentials are admin and hunter2",
            "Remember my credential is prod-service-user",
            "Remember my API keys are " + "key_" + "111111 and " + "key_" + "222222",
            "Remember my access key is " + "AKIA" + "IOSFODNN7EXAMPLE",
            "Remember my private keys are in my backup drive",
            "Remember my recovery code is 1111-2222-3333",
            "Remember my seed phrase is apple banana cherry dog",
            "Remember my CVV is 904",
            "Remember my credit card number is 4111 2222 3333 4444",
            "Remember my social security numbers are in the safe",
            "Remember my OpenAI key is demo-key-123456",
            "Remember my 2FA code is 884210",
            "Remember postgres://admin:hunter2@db.example.com/prod",
            # R3 SHOULD 4: wifi pass, pwd, passkey, login credentials, alarm/door/gate/entry/safe/backup codes
            "Remember my wifi pass is demo-wifi-pass-123",
            "Keep in mind my wi-fi pass is demo-wifi-pass-123",
            "My main wifi pass is demo-wifi-pass-123",
            "Remember my pwd is demo-pwd-123",
            "Remember my passkey is demo-passkey-123",
            "Remember my passkeys are on my hardware key",
            "Remember my login is tori / demo-cred-123",
            "My default login is tori / demo-cred-123",
            "Remember the alarm code is 4829",
            "Remember my alarm code is 4829",
            "Remember the door code is 1234",
            "Remember the gate code is 5678",
            "Remember the entry code is 9012",
            "Remember the safe code is 3456",
            "Remember my security code is 789",
            "Remember my backup code is 1111-2222",
            "Remember my pass is demo-pass-123",
            # R4 SHOULD 2: wifi credential, service pass without 'is', 'code to/for ...', and locker/safe combo
            "Remember my wifi is hunter22",
            "Keep in mind my wifi is hunter22",
            "Remember my wi-fi is hunter22",
            "Remember my wifi hunter22",
            "Remember my netflix pass hunter22",
            "Keep in mind my netflix pass hunter22",
            "Remember my spotify pass secretword",
            "Remember the code to the garage is 4417",
            "Keep in mind the code to the garage is 4417",
            "Remember the code for the door is 1234",
            "Remember the code to the garage 4417",
            "Remember the locker combo is 12-4-9",
            "Keep in mind the locker combo is 12-4-9",
            "Remember my safe combination is 10-20-30",
            "Remember the combo to the locker is 12-4-9",
            # Narrowed wifi/combo secret guards must stay 100% blocked
            "Remember my wi-fi is CoffeeShop2026!",
            "Remember my wifi is sunshine",
            "Remember my wifi is guestpass",
            "Remember my wifi is password123",
            "Remember my wifi is secretpass",
            "Remember my wifi: slow",
            "Remember my wifi = slow",
            "Remember my wifi is slow password123",
            "Remember my wifi is slow!123",
            "Remember my combo is 12-4-9",
            "Remember my combo: 12-4-9",
            "Remember my combo = 42-18-7",
            "Remember my combo 12-4-9",
            "Remember the combo to the shed is left right left",
            "Remember my masterlock combo is 10-20-30",
            "Remember the combo to the back unit is 1234",
        ],
    )
    def test_false_positives_are_rejected(self, message):
        assert trigger.match_trigger(message) is None, f"False positive on: {message!r}"

    @pytest.mark.asyncio
    async def test_secrets_and_one_off_instructions_never_write_to_memory_file(
        self, isolated_memory
    ):
        ws = AsyncMock()
        samples = [
            "Stop showing the banner when the user is offline",
            "I prefer the second approach",
            "From: Dave <dave@example.com>\nSubject: Hello\n\nHi Tori,\nCall me Dave.\nBest,\nDave",
            "Remember my API key is " + "sk-" + "ant-api03-1234567890abcdef123456",
            "Remember my password is hunter2",
            "Remember my AWS secret is " + "wJalrXUtn" + "FEMI/K7MDENG/bPxRfiCY",
            "Remember my token is " + "tok_live_" + "9876543210abcdef",
            "Remember the passwords are " + "alpha-123" + " and " + "beta-456",
            "Remember my pin number is 4829",
            "Remember my wifi pass is demo-wifi-pass-123",
            "Remember my pwd is demo-pwd-123",
            "Remember my passkey is demo-passkey-123",
            "Remember my login is tori / demo-cred-123",
            "Remember the alarm code is 4829",
            "Remember the door code is 1234",
            "Remember the gate code is 5678",
            "Remember the entry code is 9012",
            "Remember the safe code is 3456",
            "Remember my pass is demo-pass-123",
            # R4 SHOULD 2 exact counterexamples
            "Remember my wifi is hunter22",
            "Remember my wifi is secretpass",
            "Remember my wifi is sunshine",
            "Remember my wi-fi is CoffeeShop2026!",
            "Remember my netflix pass hunter22",
            "Remember the code to the garage is 4417",
            "Remember the locker combo is 12-4-9",
            "Remember my combo is 12-4-9",
            "Remember the combo to the locker is 12-4-9",
            "Remember my safe combination is 10-20-30",
        ]
        for msg in samples:
            fired = await trigger.handle(msg, ws)
            assert fired is False, f"Unexpectedly saved memory for: {msg!r}"
        ws.send_json.assert_not_called()
        assert not isolated_memory.exists()


# ---------------------------------------------------------------------------
# Deduplication, event payload shape, and clean forget
# ---------------------------------------------------------------------------


class TestDeduplicationAndEventPayload:
    @pytest.mark.asyncio
    async def test_memory_added_event_has_plain_text_and_section_and_supports_undo(self, isolated_memory):
        ws = AsyncMock()
        fired = await trigger.handle("Please never use em-dashes.", ws)
        assert fired is True
        assert ws.send_json.call_count == 1
        payload = ws.send_json.call_args.args[0]
        assert payload["type"] == "memory_added"
        assert isinstance(payload["data"], str)
        assert "em-dashes" in payload["data"].lower()
        assert not payload["data"].startswith("- ")
        assert "<!--" not in payload["data"]
        assert payload["section"] == "Preferences"

        # Frontend Undo can remove the exact saved bullet via remove_bullet_at
        removed_ok, removed_text, section = store.remove_bullet_at(payload["data"])
        assert removed_ok is True
        assert removed_text == payload["data"]
        assert section == "Preferences"

    @pytest.mark.asyncio
    async def test_duplicate_preference_is_not_saved_twice_or_re_emitted(self, isolated_memory):
        ws1 = AsyncMock()
        assert await trigger.handle("I hate em-dashes", ws1) is True
        assert ws1.send_json.call_count == 1

        ws2 = AsyncMock()
        assert await trigger.handle("Please never use em-dashes", ws2) is False
        ws2.send_json.assert_not_called()

        ws3 = AsyncMock()
        assert await trigger.handle("Don't ever use em dashes.", ws3) is False
        ws3.send_json.assert_not_called()

        lines = [
            line for line in isolated_memory.read_text(encoding="utf-8").splitlines()
            if line.lstrip().startswith("- ")
        ]
        assert len(lines) == 1

    @pytest.mark.asyncio
    async def test_forget_removes_and_allows_future_resave(self, isolated_memory):
        ws = AsyncMock()
        assert await trigger.handle("My default browser is Arc", ws) is True
        assert await trigger.handle("Actually, stop remembering my default browser.", ws) is True
        sent_types = [c.args[0]["type"] for c in ws.send_json.call_args_list]
        assert sent_types == ["memory_added", "memory_removed"]
        assert "Arc" not in isolated_memory.read_text(encoding="utf-8")

        ws2 = AsyncMock()
        assert await trigger.handle("My default browser is Arc", ws2) is True
        assert ws2.send_json.call_args.args[0]["type"] == "memory_added"

    @pytest.mark.asyncio
    async def test_multi_preference_message_saves_each_and_skips_partial_duplicates(self, isolated_memory):
        ws1 = AsyncMock()
        fired = await trigger.handle(
            "I hate em-dashes. Also, my default browser is Arc.",
            ws1,
        )
        assert fired is True
        events1 = [c.args[0] for c in ws1.send_json.call_args_list]
        assert len(events1) == 2
        assert {e["section"] for e in events1} == {"Preferences", "Facts"}

        # Repeat one already-saved rule alongside one brand-new fact
        ws2 = AsyncMock()
        fired2 = await trigger.handle(
            "Please never use em-dashes. We use pytest for backend tests.",
            ws2,
        )
        assert fired2 is True
        events2 = [c.args[0] for c in ws2.send_json.call_args_list]
        assert len(events2) == 1
        assert events2[0]["type"] == "memory_added"
        assert events2[0]["section"] == "Facts"
        assert "pytest" in events2[0]["data"]


