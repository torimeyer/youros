"""Tests for Gemini CLI unsupported-client circuit breaker, settings healing, and plan preview links."""

from __future__ import annotations

import asyncio
import json
import subprocess
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch
from urllib.parse import quote

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from services import gemini_cli_provider
from services.claude_code_provider import ClaudeCodeRuntimeProvider
from services.gemini_cli_provider import (
    GEMINI_CLI_UNSUPPORTED_MESSAGE,
    GeminiCliRuntimeProvider,
    is_gemini_cli_available,
    is_gemini_cli_marked_unsupported,
    is_gemini_cli_unsupported_error,
    mark_gemini_cli_unsupported,
    reset_gemini_cli_unsupported_state,
)
from services.runtime_provider import default_provider
from services.settings_store import SettingsStore


@pytest.fixture(autouse=True)
def _reset_gemini_breaker():
    reset_gemini_cli_unsupported_state()
    yield
    reset_gemini_cli_unsupported_state()


@pytest.mark.parametrize(
    "sample",
    [
        "IneligibleTierError: this account is not eligible",
        "Error: ineligible tier for personal plan",
        "UNSUPPORTED_CLIENT: client version blocked",
        "This client is no longer supported for Gemini Code Assist.",
    ],
)
def test_is_gemini_cli_unsupported_error_detects_known_markers(sample: str):
    assert is_gemini_cli_unsupported_error(sample) is True


def test_is_gemini_cli_unsupported_error_ignores_unrelated_text():
    assert is_gemini_cli_unsupported_error("") is False
    assert is_gemini_cli_unsupported_error("TERM=dumb warning only") is False
    assert is_gemini_cli_unsupported_error("network timeout") is False


@pytest.mark.asyncio
async def test_circuit_breaker_short_circuits_is_gemini_cli_available():
    with (
        patch("services.gemini_cli_provider._find_gemini_binary", return_value="/usr/local/bin/gemini"),
        patch("services.gemini_cli_provider._gemini_signed_in", return_value=True),
    ):
        assert await is_gemini_cli_available(force=True) is True
        mark_gemini_cli_unsupported("UNSUPPORTED_CLIENT")
        assert is_gemini_cli_marked_unsupported() is True
        assert await is_gemini_cli_available(force=True) is False


def test_default_provider_falls_back_to_claude_when_circuit_breaker_tripped(monkeypatch):
    from services.settings_store import settings_store

    monkeypatch.delenv("YOUROS_RUNTIME", raising=False)
    monkeypatch.setattr(
        settings_store,
        "get",
        lambda key, default=None: "gemini" if key == "default_provider" else default,
    )

    assert isinstance(default_provider(), GeminiCliRuntimeProvider)

    mark_gemini_cli_unsupported("IneligibleTierError")
    assert isinstance(default_provider(), ClaudeCodeRuntimeProvider)

    # Explicit YOUROS_RUNTIME=gemini test override still wins.
    monkeypatch.setenv("YOUROS_RUNTIME", "gemini")
    assert isinstance(default_provider(), GeminiCliRuntimeProvider)


def test_settings_store_migrates_stale_gemini_default_provider_once(tmp_path):
    settings_file = tmp_path / "settings.json"
    settings_file.write_text(
        json.dumps(
            {
                "default_provider": "gemini",
                "gemini_pathway": "auto",
                "use_gemini_cli": False,
                "features_default_on_migrated": True,
            }
        ),
        encoding="utf-8",
    )

    with patch("services.settings_store.SETTINGS_PATH", settings_file):
        store = SettingsStore()
        loaded = store.load()

    assert loaded["default_provider"] == "claude"
    assert loaded["gemini_default_provider_migrated"] is True

    persisted = json.loads(settings_file.read_text(encoding="utf-8"))
    assert persisted["default_provider"] == "claude"
    assert persisted["gemini_default_provider_migrated"] is True

    # Subsequent loads do not overwrite an explicit user change once migrated.
    persisted["default_provider"] = "gemini"
    settings_file.write_text(json.dumps(persisted), encoding="utf-8")
    with patch("services.settings_store.SETTINGS_PATH", settings_file):
        reloaded = store.load()
    assert reloaded["default_provider"] == "gemini"


def test_settings_store_preserves_gemini_default_when_gemini_cli_pathway_explicit(tmp_path):
    settings_file = tmp_path / "settings.json"
    settings_file.write_text(
        json.dumps(
            {
                "default_provider": "gemini",
                "gemini_pathway": "gemini_cli",
                "features_default_on_migrated": True,
            }
        ),
        encoding="utf-8",
    )

    with patch("services.settings_store.SETTINGS_PATH", settings_file):
        store = SettingsStore()
        loaded = store.load()

    assert loaded["default_provider"] == "gemini"
    assert loaded["gemini_default_provider_migrated"] is True


@pytest.mark.asyncio
async def test_ai_backend_skips_gemini_cli_once_tripped_and_trips_on_error():
    from services import ai_backend
    from services.settings_store import settings_store

    failed_proc = subprocess.CompletedProcess(
        args=["gemini"],
        returncode=1,
        stdout=b"",
        stderr=b"IneligibleTierError: no longer supported for Gemini Code Assist",
    )
    with patch("subprocess.run", return_value=failed_proc):
        out = await ai_backend._complete_gemini_cli_readonly(
            "/usr/local/bin/gemini", "hi", "", None
        )
    assert out is None
    assert is_gemini_cli_marked_unsupported() is True

    settings_store.update(
        {
            "default_provider": "gemini",
            "default_model": "@gemini",
            "gemini_pathway": "auto",
            "gemini_plan_seen": False,
            "allow_paid_fallback": False,
        }
    )
    cli_mock = AsyncMock(return_value="should not run")
    with (
        patch("services.antigravity_provider.status", new=AsyncMock(return_value="not_signed_in")),
        patch("services.gemini_cli_provider._find_gemini_binary", return_value="/usr/local/bin/gemini"),
        patch("services.gemini_cli_provider._gemini_signed_in", return_value=True),
        patch("services.ai_backend._complete_gemini_cli_readonly", new=cli_mock),
        patch("services.claude_code_provider.is_claude_code_available", new=AsyncMock(return_value=False)),
        patch("services.chat_providers._resolve_api_key", new=AsyncMock(return_value="")),
    ):
        with pytest.raises(RuntimeError, match="No AI provider connected"):
            await ai_backend.draft_text_readonly("Draft a reply")
    cli_mock.assert_not_awaited()


@pytest.mark.asyncio
async def test_spec_critique_defaults_away_from_gemini_and_trips_on_unsupported(tmp_path):
    import routers.spec_critique as sc
    from services.settings_store import settings_store

    repo_root = tmp_path / "repo"
    (repo_root / "docs" / "spec").mkdir(parents=True)
    (repo_root / "docs" / "spec" / "demo.md").write_text(
        "---\ntitle: Demo\n---\n- [ ] Works\n", encoding="utf-8"
    )

    app = FastAPI()
    app.include_router(sc.router, prefix="/api")
    transport = ASGITransport(app=app)

    with (
        patch.object(sc.spawn_pipeline, "resolve_target_repo", return_value=repo_root),
        patch.object(sc, "resolve_cli_binary", return_value="/usr/local/bin/claude"),
        patch.object(settings_store, "get", return_value="auto"),
    ):
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            resp = await client.post(
                "/api/specs/docs/spec/demo.md/cross-critique",
                json={"run_live_llm": False},
            )
    assert resp.status_code == 200
    assert resp.json()["reviewer_runtime"] == "claude"

    fake_proc = MagicMock()
    fake_proc.returncode = 1
    with (
        patch("services.gemini_cli_provider._find_gemini_binary", return_value="/usr/local/bin/gemini"),
        patch("asyncio.create_subprocess_exec", new=AsyncMock(return_value=fake_proc)),
        patch.object(
            sc,
            "_communicate_or_kill",
            new=AsyncMock(return_value=(b"", b"UNSUPPORTED_CLIENT: no longer supported for Gemini Code Assist")),
        ),
    ):
        critique = await sc._run_optional_live_critique(
            runtime="gemini",
            model=None,
            spec_text="# Demo",
            matched_existing_files=[],
            repo_root=repo_root,
        )
    assert critique == GEMINI_CLI_UNSUPPORTED_MESSAGE
    assert is_gemini_cli_marked_unsupported() is True


def test_review_runner_trips_circuit_breaker_on_gemini_unsupported(tmp_path):
    from services import review_runner

    review_dir = tmp_path / "review_dir"
    review_dir.mkdir()
    failed_proc = subprocess.CompletedProcess(
        args=["gemini"],
        returncode=1,
        stdout="",
        stderr="IneligibleTierError: UNSUPPORTED_CLIENT",
    )

    with (
        patch.object(
            review_runner,
            "build_review_folder",
            return_value=(review_dir, "diff --git a/x b/x\n+1\n", []),
        ),
        patch.object(
            review_runner,
            "build_reviewer_command",
            return_value=(["/usr/local/bin/gemini", "-p", "review"], {}),
        ),
        patch("subprocess.run", return_value=failed_proc),
    ):
        result = review_runner.run_independent_review(
            repo_root=tmp_path,
            head_sha="abc123",
            merge_base_sha="def456",
            reviewer_runtime="gemini",
            requirements=[{"id": "r1", "text": "works"}],
            test_runs=[],
        )

    assert result.outcome == "needs_you"
    assert result.reason == GEMINI_CLI_UNSUPPORTED_MESSAGE
    assert is_gemini_cli_marked_unsupported() is True


@pytest.mark.asyncio
async def test_chat_preview_transcripts_fallback_for_plan_markdown(client, tmp_path):
    workspace = tmp_path / "other_repo"
    home_dir = tmp_path / "home"
    youros_dir = home_dir / ".youros"
    torios_root = tmp_path / "torios_root"
    transcripts_dir = torios_root / "transcripts"
    for d in (workspace, youros_dir, transcripts_dir):
        d.mkdir(parents=True)

    plan_doc = transcripts_dir / "plan-042.md"
    plan_doc.write_text("# My Plan\n\nStep 1\n", encoding="utf-8")

    outside_secret = torios_root / "secret.md"
    outside_secret.write_text("do not serve", encoding="utf-8")

    with (
        patch("routers.chat_preview._get_workspace_root", return_value=workspace),
        patch("routers.chat_preview.youros_home", return_value=youros_dir),
        patch("routers.chat_preview.Path.home", return_value=home_dir),
        patch("routers.chat_preview.get_transcripts_dir", return_value=transcripts_dir),
    ):
        resp = await client.get("/api/chat/preview", params={"path": "transcripts/plan-042.md"})
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["kind"] == "markdown"
        assert data["name"] == "plan-042.md"
        assert "# My Plan" in data["content"]

        # Traversal out of transcripts/ into torios_root must still be blocked with 403.
        resp_trav = await client.get("/api/chat/preview", params={"path": "transcripts/../secret.md"})
        assert resp_trav.status_code == 403


@pytest.mark.asyncio
async def test_plan_completion_notification_points_to_chat_preview(client, tmp_path):
    import routers.agents as agents_mod

    transcripts_dir = tmp_path / "transcripts"
    transcripts_dir.mkdir(parents=True)
    plan_file = transcripts_dir / "plan-123.md"
    plan_file.write_text("# Implementation Plan\n\n- Step 1\n- Step 2\n", encoding="utf-8")

    captured: list[dict] = []

    def _capture_notif(**kwargs):
        captured.append(kwargs)
        return kwargs

    agents_mod.agent_metadata["plan-123"] = {
        "status": "running",
        "description": "Plan the workspace fix",
        "tokens_used": 100,
    }
    try:
        with (
            patch.object(agents_mod, "get_transcripts_dir", return_value=transcripts_dir),
            patch("services.notifications.notifications_service.add", side_effect=_capture_notif),
            patch.object(agents_mod, "_emit_audit_event"),
            patch.object(agents_mod, "trace_event"),
        ):
            resp = await client.post("/api/agents/plan-123/complete")
        assert resp.status_code == 200, resp.text
        assert len(captured) == 1
        assert captured[0]["action_label"] == "View plan"
        assert captured[0]["action_url"] == f"/chat?file={quote('transcripts/plan-123.md', safe='')}"
    finally:
        agents_mod.agent_metadata.pop("plan-123", None)


def test_plan_spawn_keeps_isolation_none_when_review_gate_enabled():
    from services.spawn_isolation import decide_isolation, ISOLATION_NONE, ISOLATION_WORKTREE

    with patch("services.settings_store.is_review_gate_enabled", return_value=True):
        # An explicit read_only=True plan spawn stays at isolation="none".
        assert (
            decide_isolation(
                agent_name="plan-3285",
                prompt='Create a detailed plan for this task: "Fix login and add Codex option".',
                explicit=ISOLATION_NONE,
                read_only=True,
            )
            == ISOLATION_NONE
        )
        # Name alone without read_only=True must still be upgraded to worktree.
        assert (
            decide_isolation(
                agent_name="plan-3285",
                prompt='Create a detailed plan for this task: "Fix login and add Codex option".',
                explicit=ISOLATION_NONE,
                read_only=False,
            )
            == ISOLATION_WORKTREE
        )

