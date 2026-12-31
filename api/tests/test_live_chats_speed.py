"""Tests for live chat transcript read caching and chat preview speedups."""

from __future__ import annotations

import json
import os
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

from routers import chat_preview
from services import live_chats

CLAUDE_ID = "b380fdc2-c7ef-43c9-b7ca-ea36f95fd27b"


@pytest.fixture
def isolated_home(tmp_path):
    live_chats.reset_cache()
    with patch.object(live_chats, "_home", return_value=tmp_path):
        yield tmp_path
    live_chats.reset_cache()


def _write_claude_chat(home: Path, records: list[dict], chat_id: str = CLAUDE_ID) -> Path:
    path = home / ".claude" / "projects" / "-Users-me-app" / f"{chat_id}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    base = {"cwd": "/Users/me/app", "entrypoint": "cli", "timestamp": "2026-12-27T17:00:00Z"}
    lines = [json.dumps({**base, **rec}) + "\n" for rec in records]
    path.write_text("".join(lines), encoding="utf-8")
    return path


def test_read_chat_caches_by_mtime_and_size_without_reparsing(isolated_home):
    _write_claude_chat(
        isolated_home,
        [
            {"type": "user", "message": {"content": "Hello there"}},
            {"type": "assistant", "message": {"content": "Hi!"}},
        ],
    )

    with patch.object(
        live_chats, "_read_jsonl_back", wraps=live_chats._read_jsonl_back
    ) as spy_read:
        first = live_chats.read_chat("claude", CLAUDE_ID)
        assert spy_read.call_count == 1
        assert [m["text"] for m in first["messages"]] == ["Hello there", "Hi!"]

        # Mutate caller's returned dict/list to verify cache returns a safe copy.
        first["messages"][0]["text"] = "MUTATED"
        first["messages"].append({"role": "user", "text": "EXTRA", "truncated": False, "steps": [], "timestamp": ""})

        second = live_chats.read_chat("claude", CLAUDE_ID)
        assert spy_read.call_count == 1
        assert [m["text"] for m in second["messages"]] == ["Hello there", "Hi!"]


def test_read_chat_invalidates_when_file_changes(isolated_home):
    path = _write_claude_chat(
        isolated_home,
        [{"type": "user", "message": {"content": "First message"}}],
    )

    with patch.object(
        live_chats, "_read_jsonl_back", wraps=live_chats._read_jsonl_back
    ) as spy_read:
        first = live_chats.read_chat("claude", CLAUDE_ID)
        assert spy_read.call_count == 1
        assert [m["text"] for m in first["messages"]] == ["First message"]

        # Append a new record (changes size and mtime_ns).
        with path.open("a", encoding="utf-8") as fh:
            fh.write(
                json.dumps(
                    {
                        "cwd": "/Users/me/app",
                        "entrypoint": "cli",
                        "timestamp": "2026-12-27T17:01:00Z",
                        "type": "assistant",
                        "message": {"content": "Second message"},
                    }
                )
                + "\n"
            )
        st = path.stat()
        os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))

        second = live_chats.read_chat("claude", CLAUDE_ID)
        assert spy_read.call_count == 2
        assert [m["text"] for m in second["messages"]] == ["First message", "Second message"]


def test_read_chat_cache_is_bounded_to_64_and_cleared_by_reset_cache(isolated_home):
    _write_claude_chat(
        isolated_home,
        [{"type": "user", "message": {"content": "Ping"}}],
    )

    for lim in range(1, 71):
        live_chats.read_chat("claude", CLAUDE_ID, limit=lim)

    assert len(live_chats._read_cache) == 64

    live_chats.reset_cache()
    assert len(live_chats._read_cache) == 0


@pytest.mark.asyncio
async def test_authorized_repo_plan_dirs_caches_for_30_seconds_and_resets(tmp_path, monkeypatch):
    from routers import projects as projects_router

    repo_a = tmp_path / "repo-a"
    (repo_a / "plans").mkdir(parents=True)

    mock_list = AsyncMock(
        return_value={"repos": [{"name": "repo-a", "path": str(repo_a), "canonical_repo_path": str(repo_a)}]}
    )
    monkeypatch.setattr(projects_router, "list_git_repos", mock_list)
    chat_preview.reset_preview_caches()

    assert chat_preview._REPO_PLAN_DIRS_TTL_SECONDS == 30.0

    fake_now = [1000.0]
    with patch.object(chat_preview.time, "monotonic", side_effect=lambda: fake_now[0]):
        dirs1 = await chat_preview._authorized_repo_plan_dirs()
        dirs2 = await chat_preview._authorized_repo_plan_dirs()
        assert dirs1 == [(repo_a / "plans").resolve()]
        assert dirs2 == dirs1
        assert mock_list.await_count == 1

        # Advance past 30s TTL -> refreshes.
        fake_now[0] += 31.0
        dirs3 = await chat_preview._authorized_repo_plan_dirs()
        assert dirs3 == dirs1
        assert mock_list.await_count == 2

        # Explicit reset -> refreshes immediately even within TTL.
        chat_preview.reset_preview_caches()
        dirs4 = await chat_preview._authorized_repo_plan_dirs()
        assert dirs4 == dirs1
        assert mock_list.await_count == 3


@pytest.mark.asyncio
async def test_authorized_repo_plan_dirs_invalidates_on_monkeypatch(tmp_path, monkeypatch):
    from routers import projects as projects_router

    repo_a = tmp_path / "repo-a"
    repo_b = tmp_path / "repo-b"
    (repo_a / "plans").mkdir(parents=True)
    (repo_b / "plans").mkdir(parents=True)

    chat_preview.reset_preview_caches()

    mock_a = AsyncMock(
        return_value={"repos": [{"name": "repo-a", "path": str(repo_a), "canonical_repo_path": str(repo_a)}]}
    )
    monkeypatch.setattr(projects_router, "list_git_repos", mock_a)
    dirs_a = await chat_preview._authorized_repo_plan_dirs()
    assert dirs_a == [(repo_a / "plans").resolve()]
    assert mock_a.await_count == 1

    # Monkeypatching list_git_repos to a new callable must not return stale results from mock_a.
    mock_b = AsyncMock(
        return_value={"repos": [{"name": "repo-b", "path": str(repo_b), "canonical_repo_path": str(repo_b)}]}
    )
    monkeypatch.setattr(projects_router, "list_git_repos", mock_b)
    dirs_b = await chat_preview._authorized_repo_plan_dirs()
    assert dirs_b == [(repo_b / "plans").resolve()]
    assert mock_b.await_count == 1


@pytest.mark.asyncio
async def test_antigravity_artifacts_include_content_returns_inline_markdown_and_truncation(
    client, tmp_path
):
    workspace = tmp_path / "ws"
    home_dir = tmp_path / "home"
    youros_dir = home_dir / ".youros"
    session_id = "12345678-1234-4abc-8def-1234567890ab"
    session_dir = home_dir / ".gemini" / "antigravity" / "brain" / session_id
    workspace.mkdir()
    youros_dir.mkdir(parents=True)
    session_dir.mkdir(parents=True)

    task_file = session_dir / "task.md"
    plan_file = session_dir / "implementation_plan.md"
    task_file.write_text("# Tasks\n- [x] Done\n", encoding="utf-8")
    plan_file.write_bytes(b"p" * (chat_preview.MAX_TEXT_PREVIEW_BYTES + 64))

    with (
        patch("routers.chat_preview._get_workspace_root", return_value=workspace),
        patch("routers.chat_preview.youros_home", return_value=youros_dir),
        patch("routers.chat_preview.Path.home", return_value=home_dir),
    ):
        # Default call preserves exact 4-key contract for existing callers/tests.
        resp_default = await client.get(
            "/api/chat/antigravity-artifacts", params={"session_id": session_id}
        )
        assert resp_default.status_code == 200
        default_items = resp_default.json()["artifacts"]
        assert len(default_items) == 2
        assert set(default_items[0].keys()) == {"path", "name", "label", "kind"}

        # Opt-in include_content=true returns capped inline markdown content.
        resp_inline = await client.get(
            "/api/chat/antigravity-artifacts",
            params={"session_id": session_id, "include_content": "true"},
        )
        assert resp_inline.status_code == 200
        inline_items = resp_inline.json()["artifacts"]
        assert len(inline_items) == 2

        task_item, plan_item = inline_items
        assert task_item["name"] == "task.md"
        assert task_item["content"] == "# Tasks\n- [x] Done\n"
        assert task_item["truncated"] is False

        assert plan_item["name"] == "implementation_plan.md"
        assert plan_item["truncated"] is True
        assert len(plan_item["content"].encode("utf-8")) == chat_preview.MAX_TEXT_PREVIEW_BYTES
