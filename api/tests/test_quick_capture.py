"""Tests for Voice-First Quick Capture & Context Capture backend (Track 2A-BE).

Covers:
- POST /api/memory/bullet atomic append without clobbering existing bullets + secret redaction
- services.capture_classifier.classify_capture deterministic classification + repo matching
- POST /api/capture/classify (zero side effects)
- POST /api/capture/commit for task, reminder, and memory
- POST /api/capture/context (preview, auto_commit handoff task, and rejecting unapproved repo_path)

Synthetic test tokens are built dynamically at runtime so no literal credentials
exist in source files.
"""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI

import services.reminders as reminders_svc
import services.user_memory_store as memory_store
from services.task_source_store import TaskSourceStore


def _make_synthetic_anthropic_key() -> str:
    body = "9kLmN2pQrStUvWxYz45678mKpQzR9wVnX3bJcF7hTgD8sL2yU6vB4e"
    return "".join(["sk", "-ant-", "api03-", body])


def _make_synthetic_github_pat() -> str:
    body = "9kLmN2pQrStUvWxYz45678mKpQzR9wVnX389"
    return "".join(["gh", "p_", body])


@pytest.fixture
def isolated_memory_file(tmp_path, monkeypatch):
    mem_file = tmp_path / "MEMORY.md"
    monkeypatch.setattr(memory_store, "_MEMORY_PATH", mem_file)
    memory_store._cached_mtime = -1.0
    memory_store._cached_content = ""
    memory_store._undo_snapshot = None
    yield mem_file
    memory_store._cached_mtime = -1.0
    memory_store._cached_content = ""
    memory_store._undo_snapshot = None


@pytest.fixture
def isolated_reminders_file(tmp_path, monkeypatch):
    rem_file = tmp_path / "reminders.json"
    monkeypatch.setattr(reminders_svc, "REMINDERS_PATH", rem_file)
    return rem_file


@pytest.fixture
def fake_repos(tmp_path):
    repo_a = tmp_path / "torios"
    repo_b = tmp_path / "demo-web-app"
    for r in (repo_a, repo_b):
        (r / ".git").mkdir(parents=True)
    return [
        {
            "name": "torios",
            "path": str(repo_a.resolve()),
            "is_active": True,
            "branch": "main",
            "ostk_initialized": True,
            "ostk_socket_live": False,
        },
        {
            "name": "demo-web-app",
            "path": str(repo_b.resolve()),
            "is_active": False,
            "branch": "main",
            "ostk_initialized": False,
            "ostk_socket_live": False,
        },
    ]


@pytest_asyncio.fixture
async def capture_client(tmp_path, monkeypatch, fake_repos, isolated_memory_file, isolated_reminders_file):
    from routers import capture as capture_router

    source_store = TaskSourceStore(path=tmp_path / "task_source.json")
    monkeypatch.setattr(capture_router, "task_source_store", source_store)
    monkeypatch.setattr(
        capture_router,
        "_discover_repos",
        AsyncMock(return_value=fake_repos),
    )

    test_app = FastAPI()
    test_app.include_router(capture_router.router, prefix="/api")

    transport = httpx.ASGITransport(app=test_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        c.task_source_store = source_store  # type: ignore[attr-defined]
        yield c


# ---------------------------------------------------------------------------
# POST /api/memory/bullet
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_post_memory_bullet_appends_atomically_without_clobbering(client, isolated_memory_file):
    isolated_memory_file.write_text(
        "# Preferences\n- Use plain language.\n\n# Facts\n- Existing fact one.\n",
        encoding="utf-8",
    )

    resp = await client.post(
        "/api/memory/bullet",
        json={"section": "Facts", "text": "Likes morning standups"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True
    assert body["section"] == "Facts"
    assert body["text"] == "Likes morning standups"
    assert body["redacted_secrets"] is False

    disk_text = isolated_memory_file.read_text(encoding="utf-8")
    assert "- Use plain language." in disk_text
    assert "- Existing fact one." in disk_text
    assert "- Likes morning standups" in disk_text


@pytest.mark.asyncio
async def test_post_memory_bullet_defaults_to_facts_section(client, isolated_memory_file):
    resp = await client.post("/api/memory/bullet", json={"text": "Based in Chicago"})
    assert resp.status_code == 200
    assert resp.json()["section"] == "Facts"
    content = isolated_memory_file.read_text(encoding="utf-8")
    assert "# Facts" in content
    assert "- Based in Chicago" in content


@pytest.mark.asyncio
async def test_post_memory_bullet_redacts_secrets(client, isolated_memory_file):
    key = _make_synthetic_anthropic_key()
    resp = await client.post(
        "/api/memory/bullet",
        json={"section": "Facts", "text": f"Rotate key {key} monthly"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["redacted_secrets"] is True
    assert key not in body["text"]
    assert "[REDACTED:anthropic_api_key]" in body["text"]

    disk_text = isolated_memory_file.read_text(encoding="utf-8")
    assert key not in disk_text
    assert "[REDACTED:anthropic_api_key]" in disk_text


@pytest.mark.asyncio
async def test_post_memory_bullet_rejects_empty_text(client, isolated_memory_file):
    resp = await client.post("/api/memory/bullet", json={"text": "   "})
    assert resp.status_code == 400
    assert not isolated_memory_file.exists()


# ---------------------------------------------------------------------------
# classify_capture unit tests
# ---------------------------------------------------------------------------


def test_classify_capture_reminder_explicit_time():
    from services.capture_classifier import classify_capture

    now = datetime(2026, 6, 1, 9, 0, tzinfo=ZoneInfo("America/Chicago"))
    res = classify_capture(
        "remind me to call the dentist at 3pm",
        tz="America/Chicago",
        now=now,
    )
    assert res["kind"] == "reminder"
    assert res["title"] == "Call the dentist"
    assert res["confidence"] == "high"
    assert res["fire_at_utc"] is not None
    assert res["fire_at_local"] is not None
    fire_local = datetime.fromisoformat(res["fire_at_local"])
    assert fire_local.hour == 15
    assert fire_local.minute == 0
    assert res["redacted_secrets"] is False


def test_classify_capture_reminder_tomorrow_morning():
    from services.capture_classifier import classify_capture

    now = datetime(2026, 6, 1, 14, 0, tzinfo=ZoneInfo("America/Chicago"))
    res = classify_capture(
        "Send the quarterly report tomorrow morning",
        tz="America/Chicago",
        now=now,
    )
    assert res["kind"] == "reminder"
    assert "quarterly report" in res["title"].lower()
    assert "tomorrow" not in res["title"].lower()
    assert "morning" not in res["title"].lower()
    assert res["confidence"] == "high"
    fire_local = datetime.fromisoformat(res["fire_at_local"])
    assert fire_local.date().day == 2
    assert fire_local.hour == 9


def test_classify_capture_reminder_remind_me_at_time_to_action():
    from services.capture_classifier import classify_capture

    now = datetime(2026, 6, 1, 9, 0, tzinfo=ZoneInfo("UTC"))
    res = classify_capture(
        "Remind me at 4pm to check the release build",
        tz="UTC",
        now=now,
    )
    assert res["kind"] == "reminder"
    assert res["title"] == "Check the release build"
    assert res["fire_at_utc"] is not None
    assert datetime.fromisoformat(res["fire_at_utc"]).hour == 16


def test_classify_capture_reminder_without_time_leaves_fire_time_none():
    from services.capture_classifier import classify_capture

    res = classify_capture("Remind me to buy groceries")
    assert res["kind"] == "reminder"
    assert res["title"] == "Buy groceries"
    assert res["fire_at_utc"] is None
    assert res["fire_at_local"] is None
    assert res["confidence"] == "high"


def test_classify_capture_memory_fact_and_preference():
    from services.capture_classifier import classify_capture

    fact = classify_capture("Remember that I am a product manager")
    assert fact["kind"] == "memory"
    assert fact["section"] == "Facts"
    assert fact["title"] == "I am a product manager"
    assert fact["confidence"] == "high"

    pref = classify_capture("Always use plain language without jargon")
    assert pref["kind"] == "memory"
    assert pref["section"] == "Preferences"
    assert "plain language" in pref["title"].lower()
    assert pref["confidence"] == "high"

    bare_pref = classify_capture("Prefer concise bullet points")
    assert bare_pref["kind"] == "memory"
    assert bare_pref["section"] == "Preferences"
    assert "concise bullet points" in bare_pref["title"].lower()


def test_classify_capture_task_priority_and_repo_matching(fake_repos):
    from services.capture_classifier import classify_capture

    urgent = classify_capture(
        "Urgent: fix checkout crash in demo-web-app",
        repos=fake_repos,
    )
    assert urgent["kind"] == "task"
    assert urgent["priority"] == "P1"
    assert urgent["repo_name"] == "demo-web-app"
    assert urgent["repo_path"] == fake_repos[1]["path"]

    by_url = classify_capture(
        "Review broken card layout",
        repos=fake_repos,
        url="https://github.com/acme/demo-web-app/pull/88",
    )
    assert by_url["kind"] == "task"
    assert by_url["priority"] == "P2"
    assert by_url["repo_name"] == "demo-web-app"
    assert by_url["repo_path"] == fake_repos[1]["path"]

    by_path = classify_capture(
        f"Check animation bug in {fake_repos[1]['path']}/src/App.tsx",
        repos=fake_repos,
    )
    assert by_path["kind"] == "task"
    assert by_path["repo_name"] == "demo-web-app"

    fallback_active = classify_capture(
        "Clean up sidebar spacing",
        repos=fake_repos,
    )
    assert fallback_active["kind"] == "task"
    assert fallback_active["priority"] == "P2"
    assert fallback_active["repo_name"] == "torios"
    assert fallback_active["repo_path"] == fake_repos[0]["path"]

    no_repos = classify_capture("Clean up sidebar spacing", repos=[])
    assert no_repos["kind"] == "task"
    assert no_repos["repo_name"] is None
    assert no_repos["repo_path"] is None


def test_classify_capture_redacts_secrets():
    from services.capture_classifier import classify_capture

    token = _make_synthetic_github_pat()
    res = classify_capture(f"Urgent rotate leaked token {token}")
    assert res["redacted_secrets"] is True
    assert token not in res["title"]
    assert "[REDACTED:github_token]" in res["title"]


# ---------------------------------------------------------------------------
# POST /api/capture/classify
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_capture_classify_endpoint_has_zero_side_effects(
    capture_client, isolated_memory_file, isolated_reminders_file
):
    with patch("routers.capture.ostk.add_task", new_callable=AsyncMock) as mock_add:
        resp = await capture_client.post(
            "/api/capture/classify",
            json={
                "text": "Review layout issue",
                "url": "https://github.com/acme/demo-web-app/issues/12",
                "app_name": "Safari",
                "window_title": "demo-web-app PR",
            },
        )
    assert resp.status_code == 200
    data = resp.json()
    assert data["kind"] == "task"
    assert data["repo_name"] == "demo-web-app"
    mock_add.assert_not_called()
    assert not isolated_memory_file.exists()
    assert not isolated_reminders_file.exists()


@pytest.mark.asyncio
async def test_capture_classify_rejects_blank_text(capture_client):
    resp = await capture_client.post("/api/capture/classify", json={"text": "   "})
    assert resp.status_code == 400


@pytest.mark.asyncio
async def test_capture_classify_overrides_with_approved_repo_path_and_rejects_unapproved(
    capture_client, fake_repos
):
    resp = await capture_client.post(
        "/api/capture/classify",
        json={
            "text": "Clean up sidebar spacing",
            "url": "https://github.com/acme/torios/issues/1",
            "repo_path": fake_repos[1]["path"],
        },
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["kind"] == "task"
    assert data["repo_path"] == fake_repos[1]["path"]
    assert data["repo_name"] == fake_repos[1]["name"]

    blank_repo = await capture_client.post(
        "/api/capture/classify",
        json={
            "text": "Clean up sidebar spacing",
            "repo_path": "   ",
        },
    )
    assert blank_repo.status_code == 200
    assert blank_repo.json()["repo_name"] == fake_repos[0]["name"]

    unapproved = await capture_client.post(
        "/api/capture/classify",
        json={
            "text": "Clean up sidebar spacing",
            "repo_path": "/etc",
        },
    )
    assert unapproved.status_code == 400
    assert "approved" in unapproved.json()["detail"].lower()


# ---------------------------------------------------------------------------
# POST /api/capture/commit
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_capture_commit_task_creates_task_records_source_and_redacts(capture_client, fake_repos):
    secret = _make_synthetic_anthropic_key()
    mock_add = AsyncMock(return_value="added →501: Rotate key [P1]")
    with patch("routers.capture.ostk.add_task", mock_add), \
         patch("routers.capture.schedule_auto_labels"):
        resp = await capture_client.post(
            "/api/capture/commit",
            json={
                "kind": "task",
                "text": f"Rotate key {secret} asap",
                "title": f"Rotate key {secret}",
                "priority": "P1",
                "repo_path": fake_repos[1]["path"],
                "source": "quick_capture",
                "source_ref": "voice:dictation",
            },
        )

    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True
    assert body["kind"] == "task"
    assert body["task_id"] == "→501"
    assert body["redacted_secrets"] is True
    assert secret not in body["title"]

    mock_add.assert_awaited_once()
    call_args = mock_add.call_args
    assert secret not in call_args.args[0]
    assert "[REDACTED:anthropic_api_key]" in call_args.args[0]

    saved_source = capture_client.task_source_store.get_source("→501")
    assert saved_source == {"source": "quick_capture", "source_ref": "voice:dictation"}


@pytest.mark.asyncio
async def test_capture_commit_task_rejects_unapproved_repo_and_bad_priority(capture_client):
    with patch("routers.capture.ostk.add_task", new_callable=AsyncMock) as mock_add:
        bad_repo = await capture_client.post(
            "/api/capture/commit",
            json={
                "kind": "task",
                "text": "Do something",
                "repo_path": "/etc",
            },
        )
        bad_prio = await capture_client.post(
            "/api/capture/commit",
            json={
                "kind": "task",
                "text": "Do something",
                "priority": "P9",
            },
        )
    assert bad_repo.status_code == 400
    assert bad_prio.status_code == 400
    mock_add.assert_not_called()


@pytest.mark.asyncio
async def test_capture_commit_reminder_explicit_and_parsed_and_missing_time(
    capture_client, isolated_reminders_file
):
    explicit_fire = datetime(2026, 7, 1, 18, 0, tzinfo=timezone.utc).isoformat()
    resp1 = await capture_client.post(
        "/api/capture/commit",
        json={
            "kind": "reminder",
            "text": "Call the dentist",
            "fire_at_utc": explicit_fire,
        },
    )
    assert resp1.status_code == 200
    b1 = resp1.json()
    assert b1["ok"] is True
    assert b1["kind"] == "reminder"
    assert b1["reminder"]["text"] == "Call the dentist"

    resp2 = await capture_client.post(
        "/api/capture/commit",
        json={
            "kind": "reminder",
            "text": "Remind me to stretch in 20 minutes",
        },
    )
    assert resp2.status_code == 200
    assert resp2.json()["reminder"]["text"] == "Stretch"

    resp3 = await capture_client.post(
        "/api/capture/commit",
        json={
            "kind": "reminder",
            "text": "Remind me to buy milk",
        },
    )
    assert resp3.status_code == 400
    assert "time" in resp3.json()["detail"].lower()
    assert len(reminders_svc.list_all()) == 2


@pytest.mark.asyncio
async def test_capture_commit_memory_appends_atomically_and_redacts(
    capture_client, isolated_memory_file
):
    isolated_memory_file.write_text("# Facts\n- Already saved fact.\n", encoding="utf-8")
    token = _make_synthetic_github_pat()

    resp = await capture_client.post(
        "/api/capture/commit",
        json={
            "kind": "memory",
            "section": "Preferences",
            "text": f"Never store {token} in plain text",
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True
    assert body["kind"] == "memory"
    assert body["section"] == "Preferences"
    assert body["redacted_secrets"] is True
    assert token not in body["text"]

    disk_text = isolated_memory_file.read_text(encoding="utf-8")
    assert "- Already saved fact." in disk_text
    assert "# Preferences" in disk_text
    assert token not in disk_text
    assert "[REDACTED:github_token]" in disk_text


# ---------------------------------------------------------------------------
# POST /api/capture/context
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_capture_context_preview_and_auto_commit_handoff(capture_client, fake_repos):
    secret = _make_synthetic_github_pat()
    with patch("routers.capture.ostk.add_task", new_callable=AsyncMock) as mock_add:
        preview_resp = await capture_client.post(
            "/api/capture/context",
            json={
                "text": f"Investigate flaky modal with {secret}",
                "url": "https://github.com/acme/demo-web-app/issues/99",
                "app_name": "Chrome",
                "window_title": "Issue 99 - demo-web-app",
                "auto_commit": False,
            },
        )
    assert preview_resp.status_code == 200
    pdata = preview_resp.json()
    assert pdata["committed"] is False
    assert pdata["preview"]["repo_name"] == "demo-web-app"
    assert pdata["preview"]["redacted_secrets"] is True
    assert secret not in pdata["preview"]["title"]
    mock_add.assert_not_called()

    mock_add_commit = AsyncMock(return_value="added →777: Investigate flaky modal on iPhone [P2]")
    with patch("routers.capture.ostk.add_task", mock_add_commit), \
         patch("routers.capture.schedule_auto_labels"):
        commit_resp = await capture_client.post(
            "/api/capture/context",
            json={
                "text": "Investigate flaky modal on iPhone",
                "url": "https://github.com/acme/demo-web-app/issues/99",
                "app_name": "Chrome",
                "window_title": "Issue 99 - demo-web-app",
                "repo_path": fake_repos[1]["path"],
                "auto_commit": True,
            },
        )
    assert commit_resp.status_code == 200
    cdata = commit_resp.json()
    assert cdata["committed"] is True
    assert cdata["task_id"] == "→777"
    assert cdata["source"] == "handoff"
    assert cdata["repo_path"] == fake_repos[1]["path"]
    mock_add_commit.assert_awaited_once()
    saved_source = capture_client.task_source_store.get_source("→777")
    assert saved_source["source"] == "handoff"
    assert "demo-web-app/issues/99" in (saved_source["source_ref"] or "")


@pytest.mark.asyncio
async def test_capture_context_rejects_unapproved_repo_path(capture_client, tmp_path):
    evil_dir = tmp_path / "unapproved-folder"
    evil_dir.mkdir()

    with patch("routers.capture.ostk.add_task", new_callable=AsyncMock) as mock_add:
        resp_preview = await capture_client.post(
            "/api/capture/context",
            json={
                "text": "Sneaky capture",
                "repo_path": str(evil_dir),
                "auto_commit": False,
            },
        )
        resp_commit = await capture_client.post(
            "/api/capture/context",
            json={
                "text": "Sneaky capture",
                "repo_path": "/etc",
                "auto_commit": True,
            },
        )

    assert resp_preview.status_code == 400
    assert resp_commit.status_code == 400
    mock_add.assert_not_called()
