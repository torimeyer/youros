"""Deterministic unit and endpoint tests for routers.agents_transcripts."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from main import app
from routers import agents
from routers import agents_transcripts


def test_reexport_parity_on_routers_agents() -> None:
    """routers.agents must re-export all transcript helpers and endpoint handlers."""
    assert agents.agents_transcripts is agents_transcripts
    assert (
        agents._parse_jsonl_transcript_entries
        is agents_transcripts._parse_jsonl_transcript_entries
    )
    assert (
        agents._format_jsonl_transcript_from_entries
        is agents_transcripts._format_jsonl_transcript_from_entries
    )
    assert agents._format_jsonl_transcript is agents_transcripts._format_jsonl_transcript
    assert (
        agents._extract_drain_stream_chunks
        is agents_transcripts._extract_drain_stream_chunks
    )
    assert agents.agent_transcript_tail_v2 is agents_transcripts.agent_transcript_tail_v2


def test_parse_jsonl_transcript_entries_missing_file_returns_empty(
    tmp_path: Path,
) -> None:
    missing = tmp_path / "does-not-exist.jsonl"
    assert agents_transcripts._parse_jsonl_transcript_entries(missing) == []
    assert agents_transcripts._format_jsonl_transcript(missing) == ""


def test_parse_jsonl_transcript_entries_assistant_user_tools_and_subagents(
    tmp_path: Path,
) -> None:
    transcript = tmp_path / "session.jsonl"
    rows = [
        {"type": "user", "message": {"content": "  Inspect lock contention  "}},
        {
            "type": "assistant",
            "message": {
                "content": [
                    {"type": "thinking", "thinking": "Top-level thinking stays hidden"},
                    {"type": "text", "text": "Checking background lock owner."},
                    {"type": "tool_use", "name": "Read"},
                    {"type": "tool_use", "name": "Grep"},
                ]
            },
        },
        {
            "type": "user",
            "message": {
                "content": [
                    {"type": "tool_result", "content": "  pid=42424  "},
                    {
                        "type": "tool_result",
                        "content": [
                            {"type": "text", "text": "line one"},
                            {"type": "text", "text": "line two"},
                        ],
                    },
                ]
            },
        },
        {
            "type": "assistant",
            "parent_tool_use_id": "toolu_sub_1",
            "message": {
                "content": [
                    {"type": "thinking", "thinking": "Tracing child worker"},
                    {"type": "text", "text": "Subagent inspected worker."},
                    {"type": "tool_use", "name": "Bash"},
                ]
            },
        },
        {
            "type": "user",
            "message": {
                "parent_tool_use_id": "toolu_sub_1",
                "content": [
                    {"type": "tool_result", "content": "worker exited 0"},
                    {"type": "text", "text": "Follow-up subagent prompt"},
                ],
            },
        },
    ]
    transcript.write_text(
        "\n".join(json.dumps(r) for r in rows) + "\n",
        encoding="utf-8",
    )

    entries = agents_transcripts._parse_jsonl_transcript_entries(transcript)

    assert entries == [
        {
            "role": "User",
            "body": "Inspect lock contention",
            "parent_tool_use_id": None,
            "is_subagent": False,
        },
        {
            "role": "Assistant",
            "body": "Checking background lock owner.",
            "parent_tool_use_id": None,
            "is_subagent": False,
        },
        {
            "role": "Assistant",
            "body": "[tool: Read] [tool: Grep]",
            "parent_tool_use_id": None,
            "is_subagent": False,
        },
        {
            "role": "Tool result",
            "body": "pid=42424",
            "parent_tool_use_id": None,
            "is_subagent": False,
        },
        {
            "role": "Tool result",
            "body": "line one\nline two",
            "parent_tool_use_id": None,
            "is_subagent": False,
        },
        {
            "role": "Assistant",
            "body": "[subagent: toolu_sub_1] [thinking] Tracing child worker",
            "parent_tool_use_id": "toolu_sub_1",
            "is_subagent": True,
        },
        {
            "role": "Assistant",
            "body": "[subagent: toolu_sub_1] Subagent inspected worker.",
            "parent_tool_use_id": "toolu_sub_1",
            "is_subagent": True,
        },
        {
            "role": "Assistant",
            "body": "[subagent: toolu_sub_1] [tool: Bash]",
            "parent_tool_use_id": "toolu_sub_1",
            "is_subagent": True,
        },
        {
            "role": "Tool result",
            "body": "[subagent: toolu_sub_1] worker exited 0",
            "parent_tool_use_id": "toolu_sub_1",
            "is_subagent": True,
        },
        {
            "role": "User",
            "body": "[subagent: toolu_sub_1] Follow-up subagent prompt",
            "parent_tool_use_id": "toolu_sub_1",
            "is_subagent": True,
        },
    ]


def test_parse_jsonl_transcript_entries_skips_is_meta_and_deduplicates_consecutive_prompts(
    tmp_path: Path,
) -> None:
    transcript = tmp_path / "dedup.jsonl"
    rows = [
        {"type": "user", "isMeta": True, "message": {"content": "Auto system reminder"}},
        {"type": "user", "message": {"content": "Run targeted pytest"}},
        {"type": "user", "message": {"content": "  Run targeted pytest  "}},
        {
            "type": "user",
            "parent_tool_use_id": "toolu_7",
            "message": {"content": "Run targeted pytest"},
        },
        {
            "type": "assistant",
            "message": {"content": [{"type": "text", "text": "Running now."}]},
        },
        {"type": "user", "message": {"content": "Run targeted pytest"}},
    ]
    transcript.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")

    entries = agents_transcripts._parse_jsonl_transcript_entries(transcript)
    assert [(e["role"], e["body"], e["parent_tool_use_id"]) for e in entries] == [
        ("User", "Run targeted pytest", None),
        ("User", "[subagent: toolu_7] Run targeted pytest", "toolu_7"),
        ("Assistant", "Running now.", None),
        ("User", "Run targeted pytest", None),
    ]


def test_parse_jsonl_transcript_entries_resilient_to_malformed_lines_and_formats(
    tmp_path: Path,
) -> None:
    transcript = tmp_path / "mixed.jsonl"
    raw_lines = [
        "",
        "   ",
        "{not-valid-json",
        "[1, 2, 3]",
        '"bare-string"',
        json.dumps({"type": "user", "message": {"content": "First valid prompt"}}),
        json.dumps({"type": "assistant", "message": {"content": ["not-a-dict", {"type": "text", "text": "Clean reply"}]}}),
    ]
    transcript.write_text("\n".join(raw_lines) + "\n", encoding="utf-8")

    entries = agents_transcripts._parse_jsonl_transcript_entries(transcript)
    assert len(entries) == 2

    formatted_from_entries = agents_transcripts._format_jsonl_transcript_from_entries(entries)
    formatted_direct = agents_transcripts._format_jsonl_transcript(transcript)
    expected = "User: First valid prompt\n\nAssistant: Clean reply"
    assert formatted_from_entries == expected
    assert formatted_direct == expected
    assert agents_transcripts._format_jsonl_transcript_from_entries([]) == ""


def test_extract_drain_stream_chunks_guards_and_top_level_open_tool_deltas() -> None:
    assert agents_transcripts._extract_drain_stream_chunks(None) == ([], False, 0)
    assert agents_transcripts._extract_drain_stream_chunks("not-a-dict") == ([], False, 0)
    assert agents_transcripts._extract_drain_stream_chunks([1, 2]) == ([], False, 0)

    texts, had_model, delta = agents_transcripts._extract_drain_stream_chunks(
        {
            "type": "assistant",
            "message": {
                "content": [
                    {"type": "thinking", "thinking": "quiet"},
                    {"type": "text", "text": "Hello world"},
                    {"type": "tool_use", "name": "Read"},
                    {"type": "tool_use", "name": "Edit"},
                ]
            },
        }
    )
    assert texts == ["Hello world"]
    assert had_model is True
    assert delta == 2

    texts, had_model, delta = agents_transcripts._extract_drain_stream_chunks(
        {
            "type": "user",
            "message": {
                "content": [
                    {"type": "tool_result", "content": "done 1"},
                ]
            },
        }
    )
    assert texts == []
    assert had_model is True
    assert delta == -1

    # Meta user scaffolding never touches model activity or tool delta.
    assert agents_transcripts._extract_drain_stream_chunks(
        {
            "type": "user",
            "isMeta": True,
            "message": {"content": [{"type": "tool_result", "content": "ignored"}]},
        }
    ) == ([], False, 0)

    # Direct top-level event types also update had_model and tool_delta.
    assert agents_transcripts._extract_drain_stream_chunks({"type": "tool_result"}) == (
        [],
        True,
        -1,
    )
    assert agents_transcripts._extract_drain_stream_chunks({"type": "thinking"}) == (
        [],
        True,
        0,
    )


def test_extract_drain_stream_chunks_nested_subagent_annotations_and_zero_delta() -> None:
    texts, had_model, delta = agents_transcripts._extract_drain_stream_chunks(
        {
            "type": "assistant",
            "parent_tool_use_id": "toolu_child_42",
            "message": {
                "content": [
                    {"type": "thinking", "thinking": "Checking edge cases"},
                    {"type": "text", "text": "All checks green"},
                    {"type": "tool_use", "name": "Read"},
                ]
            },
        }
    )
    assert texts == [
        "\n[subagent: toolu_child_42] [thinking] Checking edge cases\n",
        "\n[subagent: toolu_child_42] All checks green\n",
    ]
    assert had_model is True
    assert delta == 0

    texts, had_model, delta = agents_transcripts._extract_drain_stream_chunks(
        {
            "type": "user",
            "message": {
                "parent_tool_use_id": "toolu_child_42",
                "content": [{"type": "tool_result", "content": "file contents"}],
            },
        }
    )
    assert texts == []
    assert had_model is True
    assert delta == 0

    assert agents_transcripts._extract_drain_stream_chunks(
        {"type": "tool_result", "parent_tool_use_id": "toolu_child_42"}
    ) == ([], True, 0)


@pytest.mark.asyncio
async def test_transcript_tail_rejects_slash_and_dotdot_and_missing_transcript(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Direct unit guard check for raw "/" and ".." in name parameter.
    with pytest.raises(HTTPException) as slash_exc:
        await agents_transcripts.agent_transcript_tail_v2("nested/agent")
    assert slash_exc.value.status_code == 400
    assert slash_exc.value.detail == "Invalid agent name"

    client = TestClient(app)

    dotdot_resp = client.get("/api/agents/bad..agent/transcript-tail")
    assert dotdot_resp.status_code == 400
    assert dotdot_resp.json()["detail"] == "Invalid agent name"

    # Encoded slash in URL path never reaches a valid transcript lookup (404 at router or 400 at handler).
    encoded_slash_resp = client.get("/api/agents/bad%2Fagent/transcript-tail")
    assert encoded_slash_resp.status_code in (400, 404)

    monkeypatch.setattr(agents, "_resolve_transcript_source", lambda name: None)
    missing_resp = client.get("/api/agents/nonexistent-agent/transcript-tail")
    assert missing_resp.status_code == 404
    assert "no transcript for agent nonexistent-agent" in missing_resp.json()["detail"]


def test_transcript_tail_clamping_sanitization_and_payload_keys(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transcript_file = tmp_path / "builder-agent.log"
    raw_lines = [f"line-{idx:03d}" for idx in range(1, 131)]
    raw_lines[-1] = "final\twith\x00null\x07bell\x1besc"
    transcript_file.write_bytes(("\n".join(raw_lines) + "\n").encode("utf-8"))

    monkeypatch.setattr(
        agents,
        "_resolve_transcript_source",
        lambda name: transcript_file if name == "builder-agent" else None,
    )

    client = TestClient(app)

    # Default lines=20 returns the last 20 lines with exact payload keys and sanitized control chars.
    default_resp = client.get("/api/agents/builder-agent/transcript-tail")
    assert default_resp.status_code == 200
    payload = default_resp.json()
    assert set(payload.keys()) == {
        "lines",
        "name",
        "transcript_path",
        "lines_returned",
    }
    assert payload["name"] == "builder-agent"
    assert payload["transcript_path"] == str(transcript_file)
    assert payload["lines_returned"] == 20
    assert len(payload["lines"]) == 20
    assert payload["lines"][0] == "line-111"
    assert payload["lines"][-1] == "final\twith\\u0000null\\u0007bell\\u001besc"

    # Clamp lower bound: lines <= 0 clamps to 1.
    low_resp = client.get("/api/agents/builder-agent/transcript-tail", params={"lines": 0})
    assert low_resp.status_code == 200
    low_payload = low_resp.json()
    assert low_payload["lines_returned"] == 1
    assert low_payload["lines"] == ["final\twith\\u0000null\\u0007bell\\u001besc"]

    neg_resp = client.get("/api/agents/builder-agent/transcript-tail", params={"lines": -25})
    assert neg_resp.status_code == 200
    assert neg_resp.json()["lines_returned"] == 1

    # Clamp upper bound: lines > 100 clamps to 100.
    high_resp = client.get("/api/agents/builder-agent/transcript-tail", params={"lines": 500})
    assert high_resp.status_code == 200
    high_payload = high_resp.json()
    assert high_payload["lines_returned"] == 100
    assert len(high_payload["lines"]) == 100
    assert high_payload["lines"][0] == "line-031"
