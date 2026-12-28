"""Which models chat offers, and how Codex takes part."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from main import app
from routers import chat_models
from services import ai_models, chat_providers, codex_provider

client = TestClient(app)
CODEX = next(m for m in ai_models.ALL_KNOWN if m.key == "codex")


def test_codex_is_released_by_default():
    assert "codex" in ai_models.KEYS
    assert [m["key"] for m in client.get("/api/chat/models").json()["models"]] == ["claude", "gemini", "codex"]


def test_codex_and_openai_alias_active_without_preview_flag(tmp_path):
    code = "import sys; sys.path.insert(0, 'api'); from services import ai_models as a; print('codex' in a.KEYS, 'openai' in a.ALIASES)"
    out = subprocess.run(
        [sys.executable, "-c", code], cwd=Path(__file__).parents[2], capture_output=True, text=True,
        env={"PATH": "/usr/bin:/bin", "YOUROS_HOME": str(tmp_path), "YOUROS_PREVIEW_MODELS": ""},
    )
    assert out.stdout.split() == ["True", "True"], out.stderr


@pytest.mark.parametrize(
    "plan,key,cli,expected",
    [("ready", "", False, "ready"), ("needs_sign_in", "k", False, "ready"),
     ("not_installed", "", True, "ready"), ("needs_sign_in", "", False, "needs_sign_in")],
)
@pytest.mark.asyncio
async def test_gemini_is_ready_through_any_way_in(plan, key, cli, expected):
    with patch.object(chat_models.antigravity_provider, "status", AsyncMock(return_value=plan)), patch.object(
        chat_models, "_resolve_api_key", AsyncMock(return_value=key)
    ), patch.object(chat_models.gemini_cli_provider, "is_gemini_cli_available", AsyncMock(return_value=cli)):
        assert await chat_models._gemini() == expected


@pytest.mark.asyncio
async def test_one_broken_check_does_not_hide_the_others():
    checks = {
        "claude": AsyncMock(side_effect=RuntimeError),
        "gemini": AsyncMock(return_value="ready"),
        "codex": AsyncMock(return_value="needs_sign_in"),
    }
    with patch.object(chat_models, "_CHECKS", checks):
        assert await chat_models.model_states() == {"claude": "unknown", "gemini": "ready", "codex": "needs_sign_in"}


def test_sign_in_routes():
    with patch.object(chat_models.chatgpt_sign_in, "begin", AsyncMock(return_value="https://auth.openai.com/x")):
        assert client.post("/api/chatgpt/sign-in").json() == {"url": "https://auth.openai.com/x"}
    with patch.object(chat_models.chatgpt_sign_in, "begin", AsyncMock(side_effect=OSError)):
        assert client.post("/api/chatgpt/sign-in").status_code == 500
    with patch.object(chat_models.chatgpt_sign_in, "sign_out", AsyncMock(return_value=True)), patch.object(
        chat_models.codex_provider, "close_all", AsyncMock()
    ) as close:
        assert client.post("/api/chatgpt/sign-out").json() == {"confirmed": True}
        close.assert_awaited_once()


def test_another_website_cannot_start_a_sign_in():
    res = client.post("/api/chatgpt/sign-in", headers={"Origin": "https://evil.example"})
    assert res.status_code == 403


@pytest.mark.asyncio
async def test_codex_problems_reach_the_chat_as_plain_words():
    ws = MagicMock(send_json=AsyncMock())
    with patch.object(codex_provider, "stream_chat", AsyncMock(side_effect=codex_provider.CodexError("Limit reached"))):
        assert await chat_providers.chat_service.stream_codex([], ws) == ""
    sent = [c.args[0] for c in ws.send_json.call_args_list]
    backend_frames = [m for m in sent if m.get("type") == "backend_active"]
    assert len(backend_frames) == 1
    assert backend_frames[0]["data"]["name"] == "codex"
    assert backend_frames[0]["data"]["label"] == "Powered by Codex"
    assert "chatgpt plan" not in backend_frames[0]["data"]["label"].lower()
    error_frames = [m for m in sent if m.get("type") == "error"]
    assert error_frames == [{"type": "error", "data": "Limit reached"}]


@pytest.mark.asyncio
async def test_one_model_failing_in_all_mode_leaves_the_others_alone():
    service = chat_providers.chat_service

    async def ok(_messages, ws, **_):
        await ws.send_json({"type": "token", "data": "fine"})
        await ws.send_json({"type": "done"})
        return "fine"

    ws = MagicMock(send_json=AsyncMock())
    with patch.object(service, "stream_anthropic", ok), patch.object(service, "stream_gemini", ok), patch.object(
        codex_provider, "stream_chat", AsyncMock(side_effect=codex_provider.CodexError("Limit reached"))
    ):
        await chat_providers.stream_group_broadcast(
            websocket=ws, models=["claude", "gemini", "codex"],
            messages=[{"role": "user", "content": "hi"}], use_tools=False,
        )
    sent = [c.args[0] for c in ws.send_json.call_args_list]
    assert sorted(m.get("model") for m in sent if m["type"] == "token") == ["claude", "gemini"]
    assert [m["data"] for m in sent if m["type"] == "error"] == ["Limit reached"]


@pytest.mark.parametrize("state,expected", [("ready", True), ("needs_sign_in", False)])
def test_all_includes_codex_only_when_connected(state, expected, monkeypatch):
    from routers import chat

    monkeypatch.setattr(chat, "ALL_MODELS", ("claude", "gemini", "codex"))
    monkeypatch.setattr(codex_provider, "status", AsyncMock(return_value={"state": state}))
    monkeypatch.setattr(chat, "add_chat_context", AsyncMock(side_effect=lambda m, *_a, **_k: m))
    asked = {}

    async def broadcast(*, websocket, models, messages, use_tools):
        asked["models"] = models
        await websocket.send_json({"type": "done"})

    monkeypatch.setattr(chat, "stream_group_broadcast", broadcast)
    with client.websocket_connect("/ws/chat") as ws:
        ws.send_json({"model": "@claude", "side_by_side": True, "tab_id": "t", "messages": [{"role": "user", "content": "hi"}]})
        for _ in range(6):
            frame = ws.receive_json()
            assert frame.get("type") != "error", frame
            if frame.get("type") == "done":
                break
    assert ("codex" in asked["models"]) is expected
