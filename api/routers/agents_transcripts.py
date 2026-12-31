"""Transcript parsing, formatting, and tail endpoints for agents.

Part of ``routers.agents``, which includes this router and re-exports the
helpers for callers and tests.
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException

from routers import agents as core

router = APIRouter()


def _parse_jsonl_transcript_entries(jsonl_path: Path) -> list[dict]:
    """Parse a Claude Code JSONL transcript into structured speaker entries.

    Preserves ``parent_tool_use_id`` and sets ``is_subagent: True`` on nested
    subagent events forwarded when ``--forward-subagent-text`` is active.
    """
    entries: list[dict] = []
    try:
        with open(jsonl_path, "r", errors="replace") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    entry = json.loads(line)
                except (json.JSONDecodeError, ValueError):
                    continue
                if not isinstance(entry, dict):
                    continue

                msg_type = entry.get("type")
                message = entry.get("message") or {}
                content = message.get("content") if isinstance(message, dict) else None
                parent_id = core._extract_parent_tool_use_id(entry)
                is_subagent = bool(parent_id)
                sub_prefix = f"[subagent: {parent_id}] " if is_subagent else ""

                if msg_type == "assistant" and isinstance(content, list):
                    thinking_chunks: list[str] = []
                    text_chunks: list[str] = []
                    tool_chunks: list[str] = []
                    for block in content:
                        if not isinstance(block, dict):
                            continue
                        btype = block.get("type")
                        if btype == "thinking" and is_subagent:
                            thinking_val = block.get("thinking") or block.get("text") or ""
                            if isinstance(thinking_val, str) and thinking_val.strip():
                                thinking_chunks.append(thinking_val)
                        elif btype == "text":
                            text = block.get("text") or ""
                            if isinstance(text, str) and text.strip():
                                text_chunks.append(text)
                        elif btype == "tool_use":
                            tool_name = block.get("name") or "tool"
                            tool_chunks.append(f"[tool: {tool_name}]")
                    if thinking_chunks:
                        entries.append({
                            "role": "Assistant",
                            "body": f"{sub_prefix}[thinking] " + "\n".join(thinking_chunks),
                            "parent_tool_use_id": parent_id,
                            "is_subagent": is_subagent,
                        })
                    if text_chunks:
                        entries.append({
                            "role": "Assistant",
                            "body": sub_prefix + "\n".join(text_chunks),
                            "parent_tool_use_id": parent_id,
                            "is_subagent": is_subagent,
                        })
                    if tool_chunks:
                        entries.append({
                            "role": "Assistant",
                            "body": sub_prefix + " ".join(tool_chunks),
                            "parent_tool_use_id": parent_id,
                            "is_subagent": is_subagent,
                        })
                elif msg_type == "user":
                    # Skip auto-injected runtime scaffolding (system
                    # reminders, image-source placeholders, wakeup pings).
                    # Claude Code marks these ``isMeta: true``.
                    if entry.get("isMeta") is True:
                        continue
                    if isinstance(content, str) and content.strip():
                        body_text = sub_prefix + content.strip()
                        # Collapse consecutive identical user lines to one.
                        if not (
                            entries
                            and entries[-1]["role"] == "User"
                            and entries[-1]["body"] == body_text
                            and entries[-1]["parent_tool_use_id"] == parent_id
                        ):
                            entries.append({
                                "role": "User",
                                "body": body_text,
                                "parent_tool_use_id": parent_id,
                                "is_subagent": is_subagent,
                            })
                    elif isinstance(content, list):
                        user_text_chunks: list[str] = []
                        for block in content:
                            if not isinstance(block, dict):
                                continue
                            btype = block.get("type")
                            if btype == "tool_result":
                                result = block.get("content")
                                if isinstance(result, str) and result.strip():
                                    entries.append({
                                        "role": "Tool result",
                                        "body": sub_prefix + result.strip(),
                                        "parent_tool_use_id": parent_id,
                                        "is_subagent": is_subagent,
                                    })
                                elif isinstance(result, list):
                                    text_pieces: list[str] = []
                                    for sub in result:
                                        if isinstance(sub, dict) and sub.get("type") == "text":
                                            t = sub.get("text") or ""
                                            if isinstance(t, str) and t.strip():
                                                text_pieces.append(t)
                                    if text_pieces:
                                        entries.append({
                                            "role": "Tool result",
                                            "body": sub_prefix + "\n".join(text_pieces),
                                            "parent_tool_use_id": parent_id,
                                            "is_subagent": is_subagent,
                                        })
                            elif btype == "text" and is_subagent:
                                utext = block.get("text") or ""
                                if isinstance(utext, str) and utext.strip():
                                    user_text_chunks.append(utext.strip())
                        if user_text_chunks:
                            entries.append({
                                "role": "User",
                                "body": sub_prefix + "\n".join(user_text_chunks),
                                "parent_tool_use_id": parent_id,
                                "is_subagent": is_subagent,
                            })
    except OSError:
        return []
    return entries


def _format_jsonl_transcript_from_entries(entries: list[dict]) -> str:
    """Render structured JSONL transcript entries into speaker-prefixed text."""
    return "\n\n".join(f"{e['role']}: {e['body']}" for e in entries)


def _format_jsonl_transcript(jsonl_path: Path) -> str:
    """Parse a Claude Code agent JSONL output file into a readable transcript.

    Each line is a JSON object representing one message. We pull out:
      - Initial user prompts (string content) -> "User:"
      - Assistant text blocks -> "Assistant:"
      - Assistant tool_use blocks -> "[tool: <name>]"
      - User tool_result blocks -> "Tool result:"
      - Forwarded nested subagent blocks (parent_tool_use_id set) -> "[subagent: <id>]"
    Malformed lines are skipped silently.
    """
    return _format_jsonl_transcript_from_entries(
        _parse_jsonl_transcript_entries(jsonl_path)
    )


def _extract_drain_stream_chunks(event: Any) -> tuple[list[str], bool, int]:
    """Extract live transcript text chunks, model-activity flag, and open-tool delta.

    Used by ``_drain_stdout`` so nested subagent blocks forwarded via
    ``--forward-subagent-text`` are annotated cleanly with their
    ``parent_tool_use_id`` and keep the silence watchdog updated.
    """
    if not isinstance(event, dict):
        return [], False, 0

    etype = event.get("type")
    parent_id = core._extract_parent_tool_use_id(event)
    texts: list[str] = []
    had_model = False
    tool_delta = 0

    if etype == "assistant":
        msg = event.get("message")
        blocks = msg.get("content", []) if isinstance(msg, dict) else []
        if isinstance(blocks, list):
            for block in blocks:
                if not isinstance(block, dict):
                    continue
                btype = block.get("type")
                if btype == "text":
                    text = block.get("text", "")
                    if isinstance(text, str) and text:
                        had_model = True
                        if parent_id:
                            texts.append(f"\n[subagent: {parent_id}] {text}\n")
                        else:
                            texts.append(text)
                elif btype == "thinking":
                    had_model = True
                    thinking_val = block.get("thinking") or block.get("text") or ""
                    if parent_id and isinstance(thinking_val, str) and thinking_val.strip():
                        texts.append(f"\n[subagent: {parent_id}] [thinking] {thinking_val}\n")
                elif btype == "tool_use":
                    had_model = True
                    if not parent_id:
                        tool_delta += 1
    elif etype == "user":
        if event.get("isMeta") is not True:
            msg = event.get("message")
            ucontent = msg.get("content") if isinstance(msg, dict) else None
            if isinstance(ucontent, list):
                for ublock in ucontent:
                    if not isinstance(ublock, dict):
                        continue
                    ubtype = ublock.get("type")
                    if ubtype == "tool_result":
                        had_model = True
                        if not parent_id:
                            tool_delta -= 1
                    elif parent_id and ubtype == "text" and (ublock.get("text") or "").strip():
                        had_model = True
            elif parent_id and isinstance(ucontent, str) and ucontent.strip():
                had_model = True
    elif etype in ("tool_result", "thinking"):
        had_model = True
        if etype == "tool_result" and not parent_id:
            tool_delta -= 1

    return texts, had_model, tool_delta


@router.get("/agents/{name}/transcript-tail")
async def agent_transcript_tail_v2(name: str, lines: int = 20):
    """Return the last N lines of the agent's transcript file.

    Default N=20, capped at 100. Control characters are sanitized.
    Returns 404 when no transcript exists for the agent.

    Response: {"lines": [...], "name": str, "transcript_path": str, "lines_returned": int}
    """
    if "/" in name or ".." in name:
        raise HTTPException(status_code=400, detail="Invalid agent name")

    lines = min(max(lines, 1), 100)

    source = await asyncio.to_thread(core._resolve_transcript_source, name)
    if source is None:
        raise HTTPException(status_code=404, detail=f"no transcript for agent {name}")

    def _read_tail() -> list:
        try:
            with open(source, "rb") as fh:
                content = fh.read().decode("utf-8", errors="replace")
            all_lines = content.splitlines()
            tail = all_lines[-lines:] if len(all_lines) > lines else all_lines
            return [core.sanitize_for_json(ln) for ln in tail]
        except OSError:
            return []

    tail = await asyncio.to_thread(_read_tail)
    return {
        "lines": tail,
        "name": name,
        "transcript_path": str(source),
        "lines_returned": len(tail),
    }
