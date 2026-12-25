"""Tests for Gemini pathway routing across settings, WebSocket chat, and ChatService.stream_gemini."""
from __future__ import annotations

import json
import sys
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from models.schemas import Settings
from services import chat_providers as cp


def _settings(**values):
    return patch.object(
        cp.settings_store,
        "get",
        side_effect=lambda k, d=None: values.get(k, d),
    )


def _ws():
    ws = MagicMock()
    ws.send_json = AsyncMock()
    return ws


def _sent(ws) -> list[dict]:
    return [c.args[0] for c in ws.send_json.call_args_list]


@pytest.fixture
def settings_file(tmp_path):
    sf = tmp_path / "settings.json"
    sf.write_text(json.dumps({"os_name": "yourOS", "default_model": "@gemini"}, indent=2))
    return sf


# ---------------------------------------------------------------------------
# 1. Settings schema & API validation
# ---------------------------------------------------------------------------


def test_settings_default_gemini_pathway_is_auto():
    defaults = Settings()
    assert defaults.gemini_pathway == "auto"


@pytest.mark.asyncio
@pytest.mark.parametrize("pathway", ["auto", "antigravity", "gemini_cli", "api_key"])
async def test_patch_settings_accepts_all_valid_gemini_pathways(client, settings_file, pathway):
    with patch("services.settings_store.SETTINGS_PATH", settings_file):
        resp = await client.patch("/api/settings", json={"gemini_pathway": pathway})
        assert resp.status_code == 200
        get_resp = await client.get("/api/settings")
    assert get_resp.status_code == 200
    assert get_resp.json()["gemini_pathway"] == pathway


@pytest.mark.asyncio
@pytest.mark.parametrize("bad_value", ["unknown", "", "vertex", 123])
async def test_patch_settings_rejects_invalid_gemini_pathway(client, settings_file, bad_value):
    with patch("services.settings_store.SETTINGS_PATH", settings_file):
        resp = await client.patch("/api/settings", json={"gemini_pathway": bad_value})
    assert resp.status_code in (400, 422)


@pytest.mark.asyncio
async def test_put_settings_rejects_invalid_gemini_pathway(client, settings_file):
    with patch("services.settings_store.SETTINGS_PATH", settings_file):
        resp = await client.put("/api/settings", json={"gemini_pathway": "bogus"})
    assert resp.status_code in (400, 422)


# ---------------------------------------------------------------------------
# 2. ChatService.stream_gemini pathway routing
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_stream_gemini_pathway_gemini_cli_skips_antigravity_and_vertex():
    ws = _ws()
    ag_status = AsyncMock(return_value="ready")
    ag_stream = AsyncMock(return_value="from-antigravity")
    cli_avail = AsyncMock(return_value=True)
    cli_stream = AsyncMock(return_value="from-cli")
    vertex_detect = AsyncMock(return_value={"available": True, "project": "p", "location": "us-central1"})
    key_resolver = AsyncMock(return_value="saved-key")

    with (
        _settings(allow_paid_fallback=True, gemini_plan_seen=True),
        patch.object(cp.antigravity_provider, "status", new=ag_status),
        patch.object(cp.antigravity_provider, "stream_chat", new=ag_stream),
        patch("services.provider_detection.detect_vertex_gemini", new=vertex_detect),
        patch.object(cp.gemini_cli_provider, "is_gemini_cli_available", new=cli_avail),
        patch.object(cp.gemini_cli_provider, "stream_chat", new=cli_stream),
        patch.object(cp, "_resolve_api_key", new=key_resolver),
    ):
        result = await cp.chat_service.stream_gemini(
            [{"role": "user", "content": "hi"}],
            ws,
            system_instruction="sys",
            tab_id="t-cli",
            gemini_pathway="gemini_cli",
        )

    assert result == "from-cli"
    cli_avail.assert_awaited_once()
    cli_stream.assert_awaited_once()
    ag_status.assert_not_awaited()
    ag_stream.assert_not_awaited()
    vertex_detect.assert_not_awaited()
    assert not any(c.args == ("gemini_api_key",) for c in key_resolver.await_args_list)


@pytest.mark.asyncio
async def test_stream_gemini_pathway_gemini_cli_unavailable_never_falls_back_to_api_key():
    ws = _ws()
    ag_stream = AsyncMock(return_value="from-antigravity")
    cli_avail = AsyncMock(return_value=False)
    cli_stream = AsyncMock(return_value="from-cli")
    key_resolver = AsyncMock(return_value="saved-key")

    with (
        _settings(allow_paid_fallback=True, gemini_plan_seen=False),
        patch.object(cp.antigravity_provider, "status", new=AsyncMock(return_value="ready")),
        patch.object(cp.antigravity_provider, "stream_chat", new=ag_stream),
        patch.object(cp.gemini_cli_provider, "is_gemini_cli_available", new=cli_avail),
        patch.object(cp.gemini_cli_provider, "stream_chat", new=cli_stream),
        patch.object(cp, "_resolve_api_key", new=key_resolver),
    ):
        result = await cp.chat_service.stream_gemini(
            [{"role": "user", "content": "hi"}],
            ws,
            system_instruction="sys",
            gemini_pathway="gemini_cli",
        )

    assert result == ""
    ag_stream.assert_not_awaited()
    cli_stream.assert_not_awaited()
    assert not any(c.args == ("gemini_api_key",) for c in key_resolver.await_args_list)
    events = _sent(ws)
    assert events and events[-1]["type"] == "error"
    msg = events[-1]["data"].lower()
    assert "gemini cli" in msg
    assert "auto" in msg or "google plan" in msg


@pytest.mark.asyncio
async def test_stream_gemini_pathway_gemini_cli_error_never_falls_back_to_api_key():
    ws = _ws()
    cli_stream = AsyncMock(side_effect=RuntimeError("cli failed"))
    key_resolver = AsyncMock(return_value="saved-key")

    with (
        _settings(allow_paid_fallback=True, gemini_plan_seen=True),
        patch.object(cp.gemini_cli_provider, "is_gemini_cli_available", new=AsyncMock(return_value=True)),
        patch.object(cp.gemini_cli_provider, "stream_chat", new=cli_stream),
        patch.object(cp, "_resolve_api_key", new=key_resolver),
    ):
        result = await cp.chat_service.stream_gemini(
            [{"role": "user", "content": "hi"}],
            ws,
            system_instruction="sys",
            gemini_pathway="gemini_cli",
        )

    assert result == ""
    assert not any(c.args == ("gemini_api_key",) for c in key_resolver.await_args_list)
    events = _sent(ws)
    assert events and events[-1]["type"] == "error"
    assert "gemini cli" in events[-1]["data"].lower()


@pytest.mark.asyncio
async def test_stream_gemini_pathway_antigravity_uses_antigravity_only():
    ws = _ws()
    ag_stream = AsyncMock(return_value="from-ag")
    cli_stream = AsyncMock(return_value="from-cli")
    key_resolver = AsyncMock(return_value="saved-key")

    with (
        _settings(allow_paid_fallback=True, gemini_plan_seen=True),
        patch.object(cp.antigravity_provider, "status", new=AsyncMock(return_value="ready")),
        patch.object(cp.antigravity_provider, "stream_chat", new=ag_stream),
        patch.object(cp.gemini_cli_provider, "is_gemini_cli_available", new=AsyncMock(return_value=True)),
        patch.object(cp.gemini_cli_provider, "stream_chat", new=cli_stream),
        patch.object(cp, "_resolve_api_key", new=key_resolver),
    ):
        result = await cp.chat_service.stream_gemini(
            [{"role": "user", "content": "hi"}],
            ws,
            system_instruction="sys",
            tab_id="t-ag",
            gemini_pathway="antigravity",
        )

    assert result == "from-ag"
    ag_stream.assert_awaited_once()
    cli_stream.assert_not_awaited()
    assert not any(c.args == ("gemini_api_key",) for c in key_resolver.await_args_list)


@pytest.mark.asyncio
@pytest.mark.parametrize("plan_state", ["needs_sign_in", "not_installed", "unknown"])
async def test_stream_gemini_pathway_antigravity_unavailable_never_falls_back(plan_state):
    ws = _ws()
    ag_stream = AsyncMock(return_value="from-ag")
    cli_avail = AsyncMock(return_value=True)
    cli_stream = AsyncMock(return_value="from-cli")
    vertex_detect = AsyncMock(return_value={"available": True, "project": "p", "location": "us-central1"})
    key_resolver = AsyncMock(return_value="saved-key")

    with (
        _settings(allow_paid_fallback=True, gemini_plan_seen=False),
        patch.object(cp.antigravity_provider, "status", new=AsyncMock(return_value=plan_state)),
        patch.object(cp.antigravity_provider, "stream_chat", new=ag_stream),
        patch("services.provider_detection.detect_vertex_gemini", new=vertex_detect),
        patch.object(cp.gemini_cli_provider, "is_gemini_cli_available", new=cli_avail),
        patch.object(cp.gemini_cli_provider, "stream_chat", new=cli_stream),
        patch.object(cp, "_resolve_api_key", new=key_resolver),
    ):
        result = await cp.chat_service.stream_gemini(
            [{"role": "user", "content": "hi"}],
            ws,
            system_instruction="sys",
            gemini_pathway="antigravity",
        )

    assert result == ""
    ag_stream.assert_not_awaited()
    vertex_detect.assert_not_awaited()
    cli_avail.assert_not_awaited()
    cli_stream.assert_not_awaited()
    assert not any(c.args == ("gemini_api_key",) for c in key_resolver.await_args_list)
    events = _sent(ws)
    assert events and events[-1]["type"] == "error"
    msg = events[-1]["data"].lower()
    assert "antigravity" in msg
    assert "auto" in msg or "gemini cli" in msg


@pytest.mark.asyncio
async def test_stream_gemini_pathway_antigravity_error_never_falls_back():
    ws = _ws()
    ag_stream = AsyncMock(side_effect=cp.antigravity_provider.AntigravityError("plan limit hit"))
    cli_stream = AsyncMock(return_value="from-cli")
    key_resolver = AsyncMock(return_value="saved-key")

    with (
        _settings(allow_paid_fallback=True, gemini_plan_seen=True),
        patch.object(cp.antigravity_provider, "status", new=AsyncMock(return_value="ready")),
        patch.object(cp.antigravity_provider, "stream_chat", new=ag_stream),
        patch.object(cp.gemini_cli_provider, "is_gemini_cli_available", new=AsyncMock(return_value=True)),
        patch.object(cp.gemini_cli_provider, "stream_chat", new=cli_stream),
        patch.object(cp, "_resolve_api_key", new=key_resolver),
    ):
        result = await cp.chat_service.stream_gemini(
            [{"role": "user", "content": "hi"}],
            ws,
            system_instruction="sys",
            gemini_pathway="antigravity",
        )

    assert result == ""
    cli_stream.assert_not_awaited()
    assert not any(c.args == ("gemini_api_key",) for c in key_resolver.await_args_list)
    events = _sent(ws)
    assert events and events[-1] == {"type": "error", "data": "plan limit hit"}


@pytest.mark.asyncio
async def test_stream_gemini_pathway_api_key_skips_antigravity_and_cli_and_uses_key():
    ws = _ws()
    ag_status = AsyncMock(return_value="ready")
    ag_stream = AsyncMock(return_value="from-ag")
    cli_avail = AsyncMock(return_value=True)
    cli_stream = AsyncMock(return_value="from-cli")
    vertex_detect = AsyncMock(return_value={"available": True, "project": "p", "location": "us-central1"})
    key_resolver = AsyncMock(return_value="AIza-explicit-key")

    class _FakeChunk:
        text = "hello from api key"
        usage_metadata = None
        candidates = []

    import google

    fake_genai = MagicMock()
    fake_client = fake_genai.Client.return_value
    fake_chat = fake_client.chats.create.return_value
    fake_chat.send_message_stream.return_value = [_FakeChunk()]

    cp._clear_gemini_client_cache()
    with (
        _settings(allow_paid_fallback=False, gemini_plan_seen=True),
        patch.object(cp.antigravity_provider, "status", new=ag_status),
        patch.object(cp.antigravity_provider, "stream_chat", new=ag_stream),
        patch("services.provider_detection.detect_vertex_gemini", new=vertex_detect),
        patch.object(cp.gemini_cli_provider, "is_gemini_cli_available", new=cli_avail),
        patch.object(cp.gemini_cli_provider, "stream_chat", new=cli_stream),
        patch.object(cp, "_resolve_api_key", new=key_resolver),
        patch.object(google, "genai", fake_genai, create=True),
        patch.dict(sys.modules, {"google.genai": fake_genai, "google.genai.types": fake_genai.types}),
    ):
        result = await cp.chat_service.stream_gemini(
            [{"role": "user", "content": "hi"}],
            ws,
            system_instruction="sys",
            gemini_pathway="api_key",
        )

    assert result == "hello from api key"
    fake_genai.Client.assert_called_once_with(api_key="AIza-explicit-key")
    ag_status.assert_not_awaited()
    ag_stream.assert_not_awaited()
    vertex_detect.assert_not_awaited()
    cli_avail.assert_not_awaited()
    cli_stream.assert_not_awaited()
    assert any(c.args == ("gemini_api_key",) for c in key_resolver.await_args_list)


@pytest.mark.asyncio
async def test_stream_gemini_pathway_api_key_missing_key_returns_clear_message():
    ws = _ws()
    ag_status = AsyncMock(return_value="ready")
    cli_avail = AsyncMock(return_value=True)
    key_resolver = AsyncMock(return_value="")

    with (
        _settings(allow_paid_fallback=False, gemini_plan_seen=True),
        patch.object(cp.antigravity_provider, "status", new=ag_status),
        patch.object(cp.gemini_cli_provider, "is_gemini_cli_available", new=cli_avail),
        patch.object(cp, "_resolve_api_key", new=key_resolver),
    ):
        result = await cp.chat_service.stream_gemini(
            [{"role": "user", "content": "hi"}],
            ws,
            system_instruction="sys",
            gemini_pathway="api_key",
        )

    assert result == ""
    ag_status.assert_not_awaited()
    cli_avail.assert_not_awaited()
    events = _sent(ws)
    assert events and events[-1]["type"] == "error"
    msg = events[-1]["data"].lower()
    assert "gemini api key" in msg
    assert "settings" in msg


@pytest.mark.asyncio
async def test_stream_gemini_pathway_auto_preserves_antigravity_first_and_no_silent_paid_fallback():
    ws_ok = _ws()
    ag_stream_ok = AsyncMock(return_value="auto-ag")
    key_resolver = AsyncMock(return_value="saved-key")

    with (
        _settings(allow_paid_fallback=False, gemini_plan_seen=True),
        patch.object(cp.antigravity_provider, "status", new=AsyncMock(return_value="ready")),
        patch.object(cp.antigravity_provider, "stream_chat", new=ag_stream_ok),
        patch.object(cp, "_resolve_api_key", new=key_resolver),
    ):
        out = await cp.chat_service.stream_gemini(
            [{"role": "user", "content": "hi"}],
            ws_ok,
            system_instruction="sys",
            gemini_pathway="auto",
        )
    assert out == "auto-ag"
    ag_stream_ok.assert_awaited_once()
    assert not any(c.args == ("gemini_api_key",) for c in key_resolver.await_args_list)

    # When Antigravity fails and allow_paid_fallback is False, paid API is never used.
    ws_err = _ws()
    key_resolver_err = AsyncMock(return_value="saved-key")
    with (
        _settings(allow_paid_fallback=False, gemini_plan_seen=True),
        patch.object(cp.antigravity_provider, "status", new=AsyncMock(return_value="ready")),
        patch.object(
            cp.antigravity_provider,
            "stream_chat",
            new=AsyncMock(side_effect=cp.antigravity_provider.AntigravityError("quota reached")),
        ),
        patch.object(cp, "_resolve_api_key", new=key_resolver_err),
    ):
        out_err = await cp.chat_service.stream_gemini(
            [{"role": "user", "content": "hi"}],
            ws_err,
            system_instruction="sys",
            gemini_pathway="auto",
        )
    assert out_err == ""
    assert not any(c.args == ("gemini_api_key",) for c in key_resolver_err.await_args_list)
    assert _sent(ws_err)[-1] == {"type": "error", "data": "quota reached"}


@pytest.mark.asyncio
async def test_stream_gemini_falls_back_to_settings_pathway_when_arg_missing_or_invalid():
    ws = _ws()
    ag_status = AsyncMock(return_value="ready")
    cli_stream = AsyncMock(return_value="from-settings-cli")

    with (
        _settings(gemini_pathway="gemini_cli", allow_paid_fallback=False),
        patch.object(cp.antigravity_provider, "status", new=ag_status),
        patch.object(cp.gemini_cli_provider, "is_gemini_cli_available", new=AsyncMock(return_value=True)),
        patch.object(cp.gemini_cli_provider, "stream_chat", new=cli_stream),
    ):
        out_none = await cp.chat_service.stream_gemini(
            [{"role": "user", "content": "hi"}],
            ws,
            system_instruction="sys",
        )
        out_bad = await cp.chat_service.stream_gemini(
            [{"role": "user", "content": "hi"}],
            ws,
            system_instruction="sys",
            gemini_pathway="not-a-pathway",
        )

    assert out_none == "from-settings-cli"
    assert out_bad == "from-settings-cli"
    ag_status.assert_not_awaited()
    assert cli_stream.await_count == 2


# ---------------------------------------------------------------------------
# 3. Chat WebSocket forwarding (single-model and side-by-side All mode)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_ws_chat_forwards_gemini_pathway_for_single_model_and_all_mode():
    from fastapi import WebSocketDisconnect
    import routers.chat as chat_router

    captured_calls: list[dict] = []

    async def fake_stream_gemini(messages, websocket, system_instruction=None, gemini_pathway=None, **kwargs):
        captured_calls.append({"gemini_pathway": gemini_pathway, "tab_id": kwargs.get("tab_id")})
        await websocket.send_json({"type": "token", "data": "ok"})
        await websocket.send_json({"type": "done"})
        return "ok"

    async def fake_stream_anthropic(messages, websocket, **kwargs):
        await websocket.send_json({"type": "token", "data": "claude-ok"})
        await websocket.send_json({"type": "done"})
        return "claude-ok"

    class _QueueWS:
        def __init__(self, frames: list[dict]):
            self._queue = list(frames)
            self.sent: list[dict] = []

        async def accept(self):
            pass

        async def receive_json(self):
            if not self._queue:
                raise WebSocketDisconnect()
            return self._queue.pop(0)

        async def send_json(self, data):
            self.sent.append(data)

        async def close(self):
            pass

    ws = _QueueWS([
        {
            "model": "@gemini",
            "tab_id": "tab-1",
            "gemini_pathway": "gemini_cli",
            "messages": [{"role": "user", "content": "hello gemini"}],
        },
        {
            "model": "@gemini",
            "tab_id": "tab-2",
            "gemini_pathway": "bogus_value",
            "messages": [{"role": "user", "content": "hello fallback"}],
        },
        {
            "model": "@claude",
            "side_by_side": True,
            "tab_id": "tab-3",
            "gemini_pathway": "api_key",
            "messages": [{"role": "user", "content": "hello all"}],
        },
    ])

    with (
        patch.object(chat_router.settings_store, "get", side_effect=lambda k, d=None: "antigravity" if k == "gemini_pathway" else d),
        patch.object(chat_router, "ALL_MODELS", ("claude", "gemini")),
        patch.object(chat_router, "add_chat_context", new=AsyncMock(side_effect=lambda m, *_a, **_k: m)),
        patch.object(chat_router, "_resolve_chat_backend", new=AsyncMock(return_value="anthropic_api")),
        patch.object(chat_router, "_send_backend_active", new=AsyncMock()),
        patch.object(chat_router, "_handle_memory_trigger", new=AsyncMock()),
        patch.object(chat_router.chat_service, "stream_gemini", new=fake_stream_gemini),
        patch.object(chat_router.chat_service, "stream_anthropic", new=fake_stream_anthropic),
        patch("routers.agents.register_chat_session", new=AsyncMock()),
        patch("routers.agents.complete_chat_session", new=AsyncMock()),
    ):
        await chat_router.chat_websocket(ws)

    assert [c["gemini_pathway"] for c in captured_calls] == [
        "gemini_cli",
        "antigravity",
        "api_key",
    ]
