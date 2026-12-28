"""Tests for Track A1 dynamic self-loopback port routing and dev isolation.

Verifies:
1. ``config.get_local_api_protocol()``, ``get_local_api_port()``, and
   ``get_local_api_base_url()`` honor ``YOUROS_PROTOCOL``, ``YOUROS_TLS_ENABLED``,
   ``youros_home()`` TLS certs, and ``YOUROS_PORT`` / ``PORT`` / ``UVICORN_PORT``.
2. All self-loopback callers (agents mailbox/claim/stdin envelope, specs build
   prompts, chat_providers system prompt, tool_executor HTTP calls and prelude,
   mcp_server tools, github and slack OAuth redirect URIs) route to ``:18765``
   when ``PORT=18765`` and ``YOUROS_PROTOCOL=http`` are active, leaving zero
   hardcoded ``:8000`` calls behind.
3. ``workspace_bootstrap`` prioritizes ``YOUROS_HOME`` over ``YOUROS_DATA_DIR``
   (keeping ``YOUROS_DATA_DIR`` as a legacy fallback).
4. ``YOUROS_DISABLE_EXTERNAL_DISPATCH=1`` short-circuits outbound Web Push in
   ``services.push`` and remote git push/pull in ``services.settings_sync``.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest


def test_get_local_api_base_url_protocol_and_port_precedence(tmp_path, monkeypatch):
    import config

    fake_home = tmp_path / "youros_home"
    fake_home.mkdir()
    monkeypatch.setenv("YOUROS_HOME", str(fake_home))

    for var in (
        "YOUROS_PROTOCOL",
        "YOUROS_TLS_ENABLED",
        "YOUROS_PORT",
        "PORT",
        "UVICORN_PORT",
        "YOUROS_BUNDLE_MODE",
    ):
        monkeypatch.delenv(var, raising=False)

    # Default with no certs and no env overrides: http://127.0.0.1:8000
    assert config.get_local_api_protocol() == "http"
    assert config.get_local_api_port() == 8000
    assert config.get_local_api_base_url() == "http://127.0.0.1:8000"

    # Certs in youros_home() upgrade protocol to https
    (fake_home / "localhost.crt").write_text("cert", encoding="utf-8")
    (fake_home / "localhost.key").write_text("key", encoding="utf-8")
    assert config.get_local_api_protocol() == "https"
    assert config.get_local_api_base_url() == "https://127.0.0.1:8000"

    # YOUROS_TLS_ENABLED=0 overrides certs
    monkeypatch.setenv("YOUROS_TLS_ENABLED", "0")
    assert config.get_local_api_protocol() == "http"

    # YOUROS_PROTOCOL wins over YOUROS_TLS_ENABLED
    monkeypatch.setenv("YOUROS_PROTOCOL", "https")
    assert config.get_local_api_protocol() == "https"
    monkeypatch.setenv("YOUROS_PROTOCOL", "http")
    assert config.get_local_api_protocol() == "http"

    # Port precedence: YOUROS_PORT -> PORT -> UVICORN_PORT -> 8000
    monkeypatch.setenv("UVICORN_PORT", "19001")
    assert config.get_local_api_port() == 19001
    monkeypatch.setenv("PORT", "18765")
    assert config.get_local_api_port() == 18765
    monkeypatch.setenv("YOUROS_PORT", "18888")
    assert config.get_local_api_port() == 18888
    assert config.get_local_api_base_url() == "http://127.0.0.1:18888"
    assert config.get_local_api_base_url(host="localhost") == "http://localhost:18888"


def test_agent_spec_chat_and_oauth_prompts_use_dynamic_dev_port(tmp_path, monkeypatch):
    from routers import agents as agents_router
    from routers import github as github_router
    from routers import slack as slack_router
    from routers import specs as specs_router
    from services import chat_providers, tool_executor

    monkeypatch.setenv("YOUROS_HOME", str(tmp_path / "dev_home"))
    monkeypatch.setenv("YOUROS_PROTOCOL", "http")
    monkeypatch.setenv("PORT", "18765")
    monkeypatch.delenv("YOUROS_PORT", raising=False)
    monkeypatch.delenv("GITHUB_REDIRECT_URI", raising=False)
    monkeypatch.delenv("SLACK_REDIRECT_URI", raising=False)

    # 1. routers/agents.py (all 12 prompt/envelope sites)
    claim = agents_router.build_spec_claim_block("my-spec", "dev-agent")
    assert "http://127.0.0.1:18765/api/specs/my-spec/claim" in claim
    assert ":8000" not in claim

    short_mb = agents_router.agent_mailbox_instruction_short("dev-agent")
    assert "http://127.0.0.1:18765/api/agents/register" in short_mb
    assert "http://127.0.0.1:18765/api/agents/dev-agent/complete" in short_mb
    assert ":8000" not in short_mb

    long_mb = agents_router.agent_mailbox_instruction("dev-agent")
    for suffix in (
        "/api/agents/register",
        "/api/agents/dev-agent/heartbeat",
        "/api/agents/dev-agent/nudges",
        "/api/agents/dev-agent/reply",
        "/api/agents/dev-agent/handoff",
        "/api/agents/dev-agent/arrive",
        "/api/agents/dev-agent/note",
        "/api/agents/dev-agent/complete",
        "/api/tasks/pull",
    ):
        assert f"http://127.0.0.1:18765{suffix}" in long_mb
    assert ":8000" not in long_mb

    envelope = agents_router._build_stdin_envelope("dev-agent", "hello", "user_message")
    assert "http://127.0.0.1:18765/api/agents/dev-agent/reply" in envelope
    assert ":8000" not in envelope

    # 2. routers/specs.py
    preamble = specs_router.build_recheck_preamble(["specs/foo.md"])
    assert "http://127.0.0.1:18765/api/agents" in preamble
    assert ":8000" not in preamble

    # 3. services/chat_providers.py
    sys_prompt = chat_providers._system_prompt()
    assert "http://127.0.0.1:18765/api/tasks" in sys_prompt
    assert ":8000" not in sys_prompt

    # 4. services/tool_executor.py prelude
    prelude = tool_executor._chat_close_prelude("dev-agent")
    assert "http://127.0.0.1:18765/api/agents/dev-agent/complete" in prelude
    assert ":8000" not in prelude

    # 5. routers/github.py and routers/slack.py OAuth fallback callbacks
    assert github_router._github_redirect_uri() == "http://localhost:18765/api/github/callback"
    assert slack_router._get_slack_redirect_uri() == "http://localhost:18765/api/slack/callback"


@pytest.mark.asyncio
async def test_mcp_and_tool_executor_http_calls_route_to_dynamic_dev_port(
    tmp_path, monkeypatch
):
    from mcp_server import tools as mcp_tools
    from services import tool_executor

    monkeypatch.setenv("YOUROS_HOME", str(tmp_path / "dev_home"))
    monkeypatch.setenv("YOUROS_PROTOCOL", "http")
    monkeypatch.setenv("PORT", "18765")
    monkeypatch.delenv("YOUROS_PORT", raising=False)

    requested_urls: list[str] = []

    class _FakeResponse:
        status_code = 200
        text = "{}"

        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict:
            return {
                "pid": 4242,
                "task_ids": ["101"],
                "result": "ok",
                "agents": [],
                "active": [],
                "name": "doc.txt",
            }

    class _FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, url: str, **kwargs):
            requested_urls.append(url)
            return _FakeResponse()

        async def get(self, url: str, **kwargs):
            requested_urls.append(url)
            return _FakeResponse()

    with (
        patch("httpx.AsyncClient", _FakeAsyncClient),
        patch("services.google_auth.is_authenticated", return_value=True),
        patch("services.google_auth.has_write_scope", return_value=True),
    ):
        await mcp_tools.handle_agent_spawn({"name": "mcp-test", "prompt": "do work"})
        await tool_executor._create_tasks_from_spec("docs/spec/demo.md")
        await tool_executor._check_agents()
        await tool_executor._upload_to_drive("notes.txt", "hello")
        await tool_executor._spawn_agent("chat-worker", "run tests")

    assert "http://127.0.0.1:18765/api/agents" in requested_urls
    assert "http://127.0.0.1:18765/api/specs/decompose" in requested_urls
    assert "http://127.0.0.1:18765/api/drive/files/upload" in requested_urls
    assert "http://127.0.0.1:18765/api/agents/spawn" in requested_urls
    assert all(":8000" not in u for u in requested_urls)


def test_workspace_bootstrap_prioritizes_youros_home_over_legacy_data_dir(
    tmp_path, monkeypatch
):
    from services.workspace_bootstrap import (
        resolve_active_workspace,
        validate_and_save_workspace,
    )

    dev_home = tmp_path / "youros_dev_home"
    legacy_data = tmp_path / "legacy_data_dir"
    workspace_dir = tmp_path / "dev_workspace"
    workspace_dir.mkdir()

    monkeypatch.setenv("YOUROS_HOME", str(dev_home))
    monkeypatch.setenv("YOUROS_DATA_DIR", str(legacy_data))
    monkeypatch.delenv("OSTK_PROJECT_ROOT", raising=False)

    saved = validate_and_save_workspace(str(workspace_dir))
    assert saved["workspace_root"] == str(workspace_dir.resolve())
    assert (dev_home / "settings.json").is_file()
    assert not (legacy_data / "settings.json").exists()

    resolved = resolve_active_workspace()
    assert resolved["configured"] is True
    assert resolved["workspace_root"] == str(workspace_dir.resolve())


def test_disable_external_dispatch_blocks_push_and_remote_settings_sync(
    tmp_path, monkeypatch
):
    from services import push as push_mod
    from services import settings_sync

    dev_home = tmp_path / "dev_home"
    dev_home.mkdir()
    monkeypatch.setenv("YOUROS_HOME", str(dev_home))
    monkeypatch.setenv("YOUROS_DISABLE_EXTERNAL_DISPATCH", "1")

    # 1. PushService short-circuits without enqueueing background threads or webpush
    svc = push_mod.PushService()
    monkeypatch.setattr(push_mod, "MYOS_DIR", dev_home)
    monkeypatch.setattr(push_mod, "SUBSCRIPTIONS_FILE", dev_home / "push_subscriptions.json")
    monkeypatch.setattr(push_mod, "VAPID_KEYS_FILE", dev_home / "vapid_keys.json")
    (dev_home / "push_subscriptions.json").write_text(
        json.dumps([{"endpoint": "https://push.example.test/sub/1", "keys": {"p256dh": "a", "auth": "b"}}]),
        encoding="utf-8",
    )

    with patch.object(push_mod, "_get_push_executor") as mock_exec:
        future = svc.dispatch_to_all("Test Title", "Test Body", urgent=True)
        assert future is None
        mock_exec.assert_not_called()

    assert svc.send_to_all("Test Title", "Test Body", urgent=True) == 0

    # 2. settings_sync.push() and pull() short-circuit without spawning git
    sync_cfg = dev_home / "sync_config.json"
    sync_cfg.write_text(json.dumps({"repo_url": "git@github.com:example/private.git"}), encoding="utf-8")
    monkeypatch.setattr(settings_sync, "MYOS_DIR", dev_home)
    monkeypatch.setattr(settings_sync, "SYNC_CONFIG_PATH", sync_cfg)
    monkeypatch.setattr(settings_sync, "SYNC_REPO_PATH", dev_home / "sync_repo")

    with patch.object(settings_sync.subprocess, "run") as mock_git_run:
        push_res = settings_sync.push()
        pull_res = settings_sync.pull()
        mock_git_run.assert_not_called()

    assert push_res["files"] == []
    assert pull_res["files"] == []
