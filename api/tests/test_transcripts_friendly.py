"""TDD tests for human-friendly transcript titles, previews, and timestamps."""

import json
from datetime import datetime, timezone
from unittest.mock import patch

import pytest

from routers.transcripts import clean_transcript_text


def _make_user_entry(content: str, timestamp: str = "2026-12-19T14:30:00Z") -> str:
    return json.dumps({
        "type": "user",
        "message": {"content": content},
        "timestamp": timestamp,
    })


def _make_assistant_entry(text: str, timestamp: str = "2026-12-19T14:31:00Z") -> str:
    return json.dumps({
        "type": "assistant",
        "message": {"content": [{"type": "text", "text": text}]},
        "timestamp": timestamp,
    })


class TestCleanTranscriptText:
    def test_strips_locks_prefix_with_tmp_log_path(self):
        raw = (
            "Locks: [/tmp/auto-fix-decorator-camera-framing-bug.log] "
            "Fix a camera bug in the decorator view so compact screens show the toolbar."
        )
        result = clean_transcript_text(raw)
        assert result["title"].startswith("Fix a camera bug")
        assert "Locks:" not in result["title"]
        assert "/tmp/" not in result["title"]
        assert "Locks:" not in result["preview"]
        assert "/tmp/" not in result["preview"]

    def test_strips_locks_prefix_with_user_home_path(self):
        raw = (
            "Locks: [/Users/alex/.youros/roundtable/youros-2026-12-19/features.md] "
            "You are reviewing the features area for launch readiness. "
            "Focus on rough edges a real person notices right away."
        )
        result = clean_transcript_text(raw)
        assert "Locks:" not in result["title"]
        assert "/Users/" not in result["title"]
        assert result["title"] == "You are reviewing the features area for launch readiness."
        assert result["preview"] == "Focus on rough edges a real person notices right away."

    def test_strips_locks_and_repo_prefix_and_extracts_repo_label(self):
        raw = (
            "Locks: [/tmp/auto-fix-catalog-sizes-and-beds.log] "
            "Repo: /Users/alex/claude/demo-web-app "
            "Resize catalog thumbnails and fix bed placement across rooms."
        )
        result = clean_transcript_text(raw)
        assert "Locks:" not in result["title"]
        assert "Repo:" not in result["title"]
        assert "/Users/" not in result["title"]
        assert result["title"] == "Resize catalog thumbnails and fix bed placement across rooms."
        assert result["repo"] == "demo-web-app"

    def test_strips_repo_line_and_xml_wrapper_tags(self):
        raw = (
            "<system>Internal runtime header</system>\n"
            "<command-message>dispatch</command-message>\n"
            "[MAILBOX]\n"
            "Repo: Treehouse Hideaway\n"
            "Fix the room switcher highlight on compact viewports.\n"
            "Make sure keyboard focus stays visible too."
        )
        result = clean_transcript_text(raw)
        assert result["title"] == "Fix the room switcher highlight on compact viewports."
        assert result["preview"] == "Make sure keyboard focus stays visible too."
        assert result["repo"] == "Treehouse Hideaway"

    def test_trims_long_title_at_word_boundary_not_mid_word(self):
        raw = (
            "Investigate why the neighborhood map camera shifts sideways whenever "
            "a child opens the furniture drawer on an iPhone screen in landscape orientation"
        )
        result = clean_transcript_text(raw, max_title_len=80)
        assert len(result["title"]) <= 80
        # Must not cut inside a word like "whenev" or "furnit"
        assert not result["title"].endswith(" ")
        last_word = result["title"].split()[-1]
        assert last_word in raw.split()
        # Preview must continue from the remainder without repeating the title
        assert result["preview"] != ""
        assert not result["preview"].lower().startswith(result["title"].lower())

    def test_preview_does_not_duplicate_title_verbatim(self):
        raw = (
            "Locks: [src/a.ts, src/b.ts] "
            "Update the export button to support PDF downloads. "
            "Keep the existing CSV option right next to it."
        )
        result = clean_transcript_text(raw)
        assert result["title"] == "Update the export button to support PDF downloads."
        assert result["preview"] == "Keep the existing CSV option right next to it."
        assert result["preview"] != result["title"]
        assert not result["preview"].startswith(result["title"])

    def test_normal_user_chat_message_passes_through_untouched(self):
        raw = "Help me plan my week"
        result = clean_transcript_text(raw)
        assert result["title"] == "Help me plan my week"
        assert result["preview"] == ""
        assert result["repo"] is None

    def test_fallback_when_stripping_leaves_nothing(self):
        raw = "Locks: [/tmp/only-lock.log]"
        result = clean_transcript_text(raw)
        assert result["title"] == "Locks: [/tmp/only-lock.log]"
        assert result["preview"] == ""


class TestListTranscriptsFriendlyOutput:
    @pytest.mark.asyncio
    async def test_list_endpoint_returns_clean_titles_and_non_duplicate_previews(
        self, client, tmp_path, monkeypatch
    ):
        sessions_dir = tmp_path / "sessions"
        sessions_dir.mkdir(exist_ok=True)
        project_dir = tmp_path / "projects" / "-Users-dev-app"
        project_dir.mkdir(parents=True, exist_ok=True)
        cache_file = tmp_path / "transcript_titles.json"
        cache_file.write_text("{}")

        # Session 1: raw Locks + path prefix, two sentences
        (project_dir / "sess-locks.jsonl").write_text(
            _make_user_entry(
                "Locks: [/tmp/auto-fix-decorator-camera-framing-bug.log] "
                "Fix a camera bug in the decorator view. "
                "Verify compact landscape framing and update tests."
            )
            + "\n"
            + _make_assistant_entry("On it.")
            + "\n"
        )

        # Session 2: raw Locks + /Users/ path prefix, single short sentence
        (project_dir / "sess-roundtable.jsonl").write_text(
            _make_user_entry(
                "Locks: [/Users/alex/.youros/roundtable/youros-2026-12-19/features.md] "
                "Review the features page for launch readiness."
            )
            + "\n"
        )

        # Session 3: normal human chat message
        (project_dir / "sess-chat.jsonl").write_text(
            _make_user_entry("Help me plan my week") + "\n"
        )
        now_ms = int(datetime(2026, 12, 19, 15, 0, tzinfo=timezone.utc).timestamp() * 1000)
        (sessions_dir / "sess-chat.json").write_text(
            json.dumps({
                "sessionId": "sess-chat",
                "name": "",
                "kind": "interactive",
                "startedAt": now_ms,
                "cwd": "/tmp/chat",
            })
        )

        with patch("routers.transcripts.SESSIONS_DIR", sessions_dir), \
             patch("routers.transcripts.PROJECTS_DIR", tmp_path / "projects"), \
             patch("routers.transcripts.TITLE_CACHE_PATH", cache_file):
            resp = await client.get("/api/transcripts")

        assert resp.status_code == 200
        by_id = {item["session_id"]: item for item in resp.json()["transcripts"]}

        # Session 1: clean title, continuation preview, no Locks/tmp leak
        s1 = by_id["sess-locks"]
        assert s1["name"] == "Fix a camera bug in the decorator view."
        assert s1["friendly_title"] == "Fix a camera bug in the decorator view."
        assert s1["friendly_preview"] == "Verify compact landscape framing and update tests."
        assert "Locks:" not in s1["name"]
        assert "/tmp/" not in s1["name"]
        assert "Locks:" not in s1["first_message"]
        assert s1["first_message"] != s1["name"]
        # Fallback timestamp populated even without session index entry
        assert s1["started_at_iso"].endswith("Z")

        # Session 2: no /Users/ or Locks: leak, no duplicate preview
        s2 = by_id["sess-roundtable"]
        assert s2["name"] == "Review the features page for launch readiness."
        assert "/Users/" not in s2["name"]
        assert "Locks:" not in s2["name"]
        assert s2["friendly_preview"] == ""
        assert s2["first_message"] == ""

        # Session 3: normal prompt passes through untouched with ISO timestamp
        s3 = by_id["sess-chat"]
        assert s3["name"] == "Help me plan my week"
        assert s3["friendly_title"] == "Help me plan my week"
        assert s3["friendly_preview"] == ""
        assert s3["started_at_iso"] == "2026-12-19T15:00:00Z"

    @pytest.mark.asyncio
    async def test_cached_locks_title_is_cleaned_or_replaced(
        self, client, tmp_path
    ):
        sessions_dir = tmp_path / "sessions"
        sessions_dir.mkdir(exist_ok=True)
        project_dir = tmp_path / "projects" / "-Users-dev-app"
        project_dir.mkdir(parents=True, exist_ok=True)
        cache_file = tmp_path / "transcript_titles.json"
        # Simulate a stale cached title cut off inside a Locks path
        cache_file.write_text(json.dumps({
            "sess-stale-lock": "Locks: [/Users/alex/.youros/roundtable/youros-2026-12-1",
        }))

        (project_dir / "sess-stale-lock.jsonl").write_text(
            _make_user_entry(
                "Locks: [/Users/alex/.youros/roundtable/youros-2026-12-19/features.md] "
                "Audit the transcripts list formatting."
            )
            + "\n"
        )

        with patch("routers.transcripts.SESSIONS_DIR", sessions_dir), \
             patch("routers.transcripts.PROJECTS_DIR", tmp_path / "projects"), \
             patch("routers.transcripts.TITLE_CACHE_PATH", cache_file):
            resp = await client.get("/api/transcripts")

        assert resp.status_code == 200
        item = resp.json()["transcripts"][0]
        assert item["name"] == "Audit the transcripts list formatting."
        assert "Locks:" not in item["name"]
        assert "/Users/" not in item["name"]


def test_title_skips_messages_the_tool_added(tmp_path):
    """A command caveat is not something the person said, so it is no title."""
    import json
    from routers.transcripts import _extract_first_user_message

    path = tmp_path / "s.jsonl"
    path.write_text(
        json.dumps({"type": "user", "isMeta": True,
                    "message": {"content": "<local-command-caveat>The command below</local-command-caveat>"}})
        + "\n"
        + json.dumps({"type": "user", "message": {"content": "<command-name>/clear</command-name>"}})        + "\n"
        + json.dumps({"type": "user", "message": {"content": "Plan the winter festival"}})
        + "\n"
    )
    assert _extract_first_user_message(path) == "Plan the winter festival"
