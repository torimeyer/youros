"""TDD tests for Track M-BE: unified all-provider model catalog, pathways, and model forwarding."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from main import app
from services import antigravity_provider as ag
from services import chat_programs, chat_revision, chatgpt_sign_in
from services import chat_providers as cp
from services import claude_code_provider as cc
from services import codex_provider as cx
from services.process_control import is_pid_alive
from tests.fake_cli import write_fake_cli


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


def _gone(pid: int) -> bool:
    return not is_pid_alive(pid)


# ---------------------------------------------------------------------------
# 1. Codex dynamic model discovery (api/services/codex_models.py)
# ---------------------------------------------------------------------------


def test_codex_models_reads_cache_and_config_toml(tmp_path):
    from services import codex_models

    cache = {
        "models": [
            {
                "slug": "gpt-6.2-sol",
                "display_name": "GPT-6.2-Sol",
                "visibility": "list",
                "supported_in_api": True,
                "priority": 2,
                "input_modalities": ["text", "image"],
            },
            {
                "slug": "gpt-6.3-astra",
                "display_name": "GPT-6.3-Astra",
                "visibility": "list",
                "supported_in_api": True,
                "priority": 1,
                "input_modalities": ["text", "image", "audio"],
            },
            {
                "slug": "codex-auto-review",
                "display_name": "Codex Auto Review",
                "visibility": "list",
                "supported_in_api": True,
                "priority": 3,
            },
            {
                "slug": "gpt-reserve",
                "display_name": "GPT-Reserve",
                "visibility": "hide",
                "supported_in_api": True,
                "priority": 4,
            },
        ]
    }
    (tmp_path / "models_cache.json").write_text(json.dumps(cache), encoding="utf-8")
    (tmp_path / "config.toml").write_text(
        'model = "gpt-6.2-sol"\nmodel_reasoning_effort = "medium"\n',
        encoding="utf-8",
    )

    models = codex_models.list_codex_models(codex_dir=tmp_path)
    assert models == [
        {"id": "gpt-6.3-astra", "label": "GPT-6.3-Astra", "tier": "default"},
        {"id": "gpt-6.2-sol", "label": "GPT-6.2-Sol", "tier": "default"},
    ]
    assert codex_models.default_codex_model(codex_dir=tmp_path) == "gpt-6.2-sol"


def test_codex_models_falls_back_cleanly_when_cache_missing_or_corrupt(tmp_path):
    from services import codex_models

    empty_dir = tmp_path / "empty"
    empty_dir.mkdir()
    fallback = codex_models.list_codex_models(codex_dir=empty_dir)
    assert fallback == codex_models.FALLBACK_CODEX_MODELS
    assert len(fallback) >= 1
    assert all({"id", "label", "tier"} <= set(m.keys()) for m in fallback)
    assert codex_models.default_codex_model(codex_dir=empty_dir) == fallback[0]["id"]

    corrupt_dir = tmp_path / "corrupt"
    corrupt_dir.mkdir()
    (corrupt_dir / "models_cache.json").write_text("{not-valid-json", encoding="utf-8")
    (corrupt_dir / "config.toml").write_text("= broken toml", encoding="utf-8")
    assert codex_models.list_codex_models(codex_dir=corrupt_dir) == codex_models.FALLBACK_CODEX_MODELS
    assert codex_models.default_codex_model(codex_dir=corrupt_dir) == codex_models.FALLBACK_CODEX_MODELS[0]["id"]


# ---------------------------------------------------------------------------
# 2. Models endpoints: /api/models/codex & /api/models/chat-options
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_models_codex_endpoint_returns_models_and_default():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/api/models/codex")
    assert resp.status_code == 200
    data = resp.json()
    assert isinstance(data["models"], list) and len(data["models"]) > 0
    assert isinstance(data["default"], str) and data["default"]
    for item in data["models"]:
        assert {"id", "label", "tier"} <= set(item.keys())


@pytest.mark.asyncio
async def test_models_chat_options_returns_all_three_providers_and_pathways():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/api/models/chat-options")
    assert resp.status_code == 200
    data = resp.json()

    assert set(data.keys()) >= {"claude", "gemini", "codex"}

    # Claude
    assert data["claude"]["default"]
    assert len(data["claude"]["models"]) > 0
    assert all(isinstance(m.get("accounts"), list) and len(m["accounts"]) > 0 for m in data["claude"]["models"])
    assert [(p["id"], p["label"]) for p in data["claude"]["pathways"]] == [
        ("auto", "Auto"),
        ("claude_plan", "Claude plan"),
        ("google_plan", "Google plan"),
        ("api_key", "API key"),
    ]
    assert all(isinstance(p.get("connected"), bool) for p in data["claude"]["pathways"])

    # Gemini (includes Antigravity default in chat-options, while /api/models/gemini stays clean)
    gemini_ids = [m["id"] for m in data["gemini"]["models"]]
    assert ag.DEFAULT_MODEL in gemini_ids
    assert data["gemini"]["default"]
    assert all(isinstance(m.get("accounts"), list) and len(m["accounts"]) > 0 for m in data["gemini"]["models"])
    assert [(p["id"], p["label"]) for p in data["gemini"]["pathways"]] == [
        ("auto", "Auto"),
        ("antigravity", "Google plan"),
        ("gemini_cli", "Gemini CLI"),
        ("api_key", "API key"),
    ]
    assert all(isinstance(p.get("connected"), bool) for p in data["gemini"]["pathways"])

    # Codex
    assert len(data["codex"]["models"]) > 0
    assert data["codex"]["default"]
    assert all(m.get("accounts") == ["chatgpt_plan"] for m in data["codex"]["models"])
    assert [(p["id"], p["label"]) for p in data["codex"]["pathways"]] == [
        ("chatgpt_plan", "ChatGPT plan"),
    ]
    assert all(isinstance(p.get("connected"), bool) for p in data["codex"]["pathways"])


@pytest.mark.asyncio
async def test_stream_and_agent_anthropic_google_plan_routes_through_antigravity_without_paid_fallback():
    ws_ok = _ws()
    ag_stream = AsyncMock(return_value="opus-via-google-plan")
    key_resolver = AsyncMock(return_value="sk-paid")

    with (
        _settings(allow_paid_fallback=True),
        patch.object(ag, "status", new=AsyncMock(return_value="ready")),
        patch.object(ag, "stream_chat", new=ag_stream),
        patch.object(cp, "_resolve_api_key", new=key_resolver),
        patch.object(cp, "_get_anthropic_client", side_effect=AssertionError("must never call paid API")),
    ):
        out_stream = await cp.chat_service.stream_anthropic(
            [{"role": "user", "content": "hello"}],
            ws_ok,
            tab_id="tab-gp1",
            model_id="claude-opus-5-5-high",
            claude_pathway="google_plan",
        )
        out_agent = await cp.chat_service.agent_anthropic(
            [{"role": "user", "content": "hello"}],
            ws_ok,
            tab_id="tab-gp1",
            model_id="claude-sonnet-5-5-medium",
            claude_pathway="google_plan",
        )

    assert out_stream == "opus-via-google-plan"
    assert out_agent == "opus-via-google-plan"
    key_resolver.assert_not_awaited()
    assert ag_stream.await_count == 2
    assert ag_stream.await_args_list[0].kwargs.get("model") == "claude-opus-5-5-high"
    assert ag_stream.await_args_list[0].kwargs.get("tab_id") == "tab-gp1:claude"
    assert ag_stream.await_args_list[1].kwargs.get("model") == "claude-sonnet-5-5-medium"

    # When Antigravity is signed out, google_plan returns a plain error and never touches paid API.
    ws_out = _ws()
    with (
        _settings(allow_paid_fallback=True),
        patch.object(ag, "status", new=AsyncMock(return_value="needs_sign_in")),
        patch.object(cp, "_resolve_api_key", new=key_resolver),
        patch.object(cp, "_get_anthropic_client", side_effect=AssertionError("must never call paid API")),
    ):
        out_fail = await cp.chat_service.stream_anthropic(
            [{"role": "user", "content": "hello"}],
            ws_out,
            tab_id="tab-gp2",
            model_id="claude-opus-5-5-high",
            claude_pathway="google_plan",
        )
    assert out_fail == ""
    key_resolver.assert_not_awaited()
    events = _sent(ws_out)
    assert events and events[-1]["type"] == "error"
    assert "google plan" in events[-1]["data"].lower()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "raw_model,expected_model",
    [
        ("claude-opus-5-5-high", "claude-opus-5-5"),
        ("claude-sonnet-5-5-medium", "claude-sonnet-5-5"),
        ("claude-opus-5-5-xhigh", "claude-opus-5-5"),
        ("claude-opus-4-6-thinking-high", "claude-opus-4-6"),
        ("claude-sonnet-5-6", "claude-sonnet-5-6"),
    ],
)
async def test_non_google_claude_pathways_strip_antigravity_effort_suffixes(
    raw_model: str, expected_model: str
):
    # Claude plan (stream_anthropic & agent_anthropic) must normalize effort-suffixed IDs.
    reply_plan = AsyncMock(return_value="ok-plan")
    with (
        _settings(claude_pathway="auto", chat_backend_preference="auto"),
        patch.object(cc, "is_claude_code_available", new=AsyncMock(return_value=True)),
        patch.object(cp, "_reply_on_claude_plan", new=reply_plan),
        patch.object(cp, "_maybe_match_template", new=AsyncMock(return_value=None)),
    ):
        await cp.chat_service.stream_anthropic(
            [{"role": "user", "content": "hi"}],
            _ws(),
            tab_id="tab-norm-1",
            model_id=raw_model,
            claude_pathway="claude_plan",
        )
        await cp.chat_service.agent_anthropic(
            [{"role": "user", "content": "hi"}],
            _ws(),
            tab_id="tab-norm-2",
            model_id=raw_model,
            claude_pathway="auto",
        )
    assert reply_plan.await_args_list[0].kwargs.get("model") == expected_model
    assert reply_plan.await_args_list[1].kwargs.get("model") == expected_model

    # Direct Anthropic API pathway must also receive the normalized model ID.
    captured_models: list[str] = []

    class _FakeStreamCtx:
        def __init__(self, model_name: str):
            captured_models.append(model_name)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        def __aiter__(self):
            async def _gen():
                if False:
                    yield None
            return _gen()

        async def get_final_message(self):
            msg = MagicMock()
            msg.id = "msg-norm-test"
            msg.usage = MagicMock(
                input_tokens=1,
                output_tokens=1,
                cache_creation_input_tokens=0,
                cache_read_input_tokens=0,
            )
            msg.content = []
            msg.stop_reason = "end_turn"
            return msg

    fake_client = MagicMock()
    fake_client.messages.stream.side_effect = lambda **kw: _FakeStreamCtx(kw["model"])

    with (
        _settings(claude_pathway="api_key", chat_backend_preference="anthropic_api"),
        patch.object(cp, "_resolve_api_key", new=AsyncMock(return_value="sk-ant-test")),
        patch.object(cp, "_get_anthropic_client", return_value=fake_client),
        patch.object(cp, "_maybe_match_template", new=AsyncMock(return_value=None)),
    ):
        await cp.chat_service.stream_anthropic(
            [{"role": "user", "content": "hi"}],
            _ws(),
            tab_id="tab-norm-api",
            model_id=raw_model,
            claude_pathway="api_key",
        )
    assert captured_models == [expected_model]


@pytest.mark.asyncio
async def test_settings_accepts_claude_pathway_google_plan():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.patch("/api/settings", json={"claude_pathway": "google_plan"})
    assert resp.status_code == 200
    assert cp.settings_store.get("claude_pathway") == "google_plan"
    cp.settings_store.update({"claude_pathway": "auto"})


# ---------------------------------------------------------------------------
# 3. Antigravity & Codex provider model forwarding + worker restart
# ---------------------------------------------------------------------------


@pytest_asyncio.fixture
async def fake_agy(tmp_path, monkeypatch):
    program = write_fake_cli(tmp_path, "agy", Path(__file__).with_name("fake_agy.py"))
    log = tmp_path / "agy_log.jsonl"
    log.touch()
    monkeypatch.setenv("ANTIGRAVITY_CLI_PATH", str(program))
    monkeypatch.setenv("FAKE_AGY_LOG", str(log))
    monkeypatch.setenv("YOUROS_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(chat_programs, "STOP_TIMEOUT_S", 2.0)
    ag.forget_status()

    def starts():
        return [json.loads(x) for x in log.read_text().splitlines() if "start" in json.loads(x)]

    yield starts
    await ag.close_all()
    ag.programs.locks.clear()
    ag.forget_status()


@pytest.mark.asyncio
async def test_antigravity_provider_passes_selected_model_and_restarts_on_change(fake_agy):
    chat1 = [{"role": "user", "content": "one"}]
    chat_revision.current_chat.set(chat1)
    await ag.stream_chat(chat1, _ws(), tab_id="tab-ag-m", model="gemini-3.1-pro")

    starts = fake_agy()
    assert len(starts) == 1
    args1 = starts[0]["start"]
    assert args1[args1.index("--model") + 1] == "gemini-3.1-pro"

    # Same model reuses warm process.
    chat2 = [*chat1, {"role": "assistant", "content": "Hello", "model": "gemini"}, {"role": "user", "content": "two"}]
    chat_revision.current_chat.set(chat2)
    await ag.stream_chat(chat2, _ws(), tab_id="tab-ag-m", model="gemini-3.1-pro")
    assert len(fake_agy()) == 1

    # Different model cleanly restarts worker with the new --model flag.
    chat3 = [*chat2, {"role": "assistant", "content": "Hello", "model": "gemini"}, {"role": "user", "content": "three"}]
    chat_revision.current_chat.set(chat3)
    await ag.stream_chat(chat3, _ws(), tab_id="tab-ag-m", model="gemini-4-hydrogen-low")
    starts = fake_agy()
    assert len(starts) == 2
    assert _gone(starts[0]["pid"])
    args2 = starts[1]["start"]
    assert args2[args2.index("--model") + 1] == "gemini-4-hydrogen-low"


@pytest_asyncio.fixture
async def fake_codex(tmp_path, monkeypatch):
    program = write_fake_cli(tmp_path, "codex", Path(__file__).with_name("fake_codex.py"))
    log = tmp_path / "codex_log.jsonl"
    log.touch()
    monkeypatch.setenv("CODEX_CLI_PATH", str(program))
    monkeypatch.setenv("FAKE_CODEX_LOG", str(log))
    monkeypatch.setenv("YOUROS_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(chat_programs, "STOP_TIMEOUT_S", 2.0)
    monkeypatch.setattr(chatgpt_sign_in, "access_token", AsyncMock(return_value="token-clean"))
    monkeypatch.setattr(
        chatgpt_sign_in,
        "status",
        lambda: {"state": "ready", "email": "a@b.c", "waiting": False, "problem": ""},
    )

    def rows(key: str):
        parsed = [json.loads(x) for x in log.read_text().splitlines()]
        return [r for r in parsed if key in r]

    yield rows
    await cx.close_all()
    cx.programs.locks.clear()


@pytest.mark.asyncio
async def test_codex_provider_passes_selected_model_and_restarts_on_change(fake_codex):
    chat1 = [{"role": "user", "content": "one"}]
    chat_revision.current_chat.set(chat1)
    await cx.stream_chat(chat1, _ws(), tab_id="tab-cx-m", model="gpt-6.3-astra")

    starts = fake_codex("start")
    threads = fake_codex("thread")
    assert len(starts) == 1
    assert starts[0]["token"] == "token-clean"
    assert threads[0]["thread"]["model"] == "gpt-6.3-astra"

    # Same model reuses warm worker.
    chat2 = [*chat1, {"role": "assistant", "content": "Hello", "model": "codex"}, {"role": "user", "content": "two"}]
    chat_revision.current_chat.set(chat2)
    await cx.stream_chat(chat2, _ws(), tab_id="tab-cx-m", model="gpt-6.3-astra")
    assert len(fake_codex("start")) == 1

    # Changing model restarts worker and passes new model to thread/start.
    chat3 = [*chat2, {"role": "assistant", "content": "Hello", "model": "codex"}, {"role": "user", "content": "three"}]
    chat_revision.current_chat.set(chat3)
    await cx.stream_chat(chat3, _ws(), tab_id="tab-cx-m", model="gpt-6.2-sol")
    starts = fake_codex("start")
    threads = fake_codex("thread")
    assert len(starts) == 2
    assert _gone(starts[0]["pid"])
    assert starts[1]["token"] == "token-clean"
    assert threads[1]["thread"]["model"] == "gpt-6.2-sol"


# ---------------------------------------------------------------------------
# 4. ChatService: Claude model_id & claude_pathway routing
# ---------------------------------------------------------------------------


def _fake_anthropic_client(captured_kwargs: list[dict]):
    class _Delta:
        type = "text_delta"
        text = "hi from api"

    class _Block:
        type = "text"

    class _StartEvt:
        type = "content_block_start"
        content_block = _Block()

    class _DeltaEvt:
        type = "content_block_delta"
        delta = _Delta()

    class _StopEvt:
        type = "content_block_stop"

    class _Usage:
        input_tokens = 5
        output_tokens = 3
        cache_creation_input_tokens = 0
        cache_read_input_tokens = 0

    class _FinalMsg:
        usage = _Usage()
        content = []

    class _StreamCM:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        def __aiter__(self):
            async def _gen():
                yield _StartEvt()
                yield _DeltaEvt()
                yield _StopEvt()
            return _gen()

        async def get_final_message(self):
            return _FinalMsg()

    client = MagicMock()

    def _stream(**kwargs):
        captured_kwargs.append(kwargs)
        return _StreamCM()

    client.messages.stream.side_effect = _stream
    return client


@pytest.mark.asyncio
async def test_stream_anthropic_uses_explicit_model_id_and_api_key_pathway_skips_cli():
    ws = _ws()
    captured: list[dict] = []
    cli_avail = AsyncMock(return_value=True)
    cli_stream = AsyncMock(return_value="from-cli")

    with (
        _settings(allow_paid_fallback=False, claude_plan_seen=True),
        patch.object(cc, "is_claude_code_available", new=cli_avail),
        patch.object(cc, "stream_chat", new=cli_stream),
        patch.object(cp, "_resolve_api_key", new=AsyncMock(return_value="sk-explicit")),
        patch.object(cp, "_maybe_match_template", new=AsyncMock(return_value=None)),
        patch.object(cp, "_get_anthropic_client", return_value=_fake_anthropic_client(captured)),
        patch.object(cp, "safe_record_chat_turn"),
        patch.object(cp, "_log_chat_completion"),
    ):
        result = await cp.chat_service.stream_anthropic(
            [{"role": "user", "content": "hello"}],
            ws,
            claude_tier="haiku",
            model_id="claude-opus-5-5",
            claude_pathway="api_key",
        )

    assert result == "hi from api"
    assert captured and captured[0]["model"] == "claude-opus-5-5"
    cli_avail.assert_not_awaited()
    cli_stream.assert_not_awaited()


@pytest.mark.asyncio
async def test_stream_anthropic_api_key_pathway_missing_key_returns_plain_message():
    ws = _ws()
    cli_stream = AsyncMock(return_value="from-cli")

    with (
        _settings(),
        patch.object(cc, "stream_chat", new=cli_stream),
        patch.object(cp, "_resolve_api_key", new=AsyncMock(return_value="")),
        patch.object(cp, "_maybe_match_template", new=AsyncMock(return_value=None)),
    ):
        result = await cp.chat_service.stream_anthropic(
            [{"role": "user", "content": "hello"}],
            ws,
            claude_pathway="api_key",
        )

    assert result == ""
    cli_stream.assert_not_awaited()
    events = _sent(ws)
    assert events and events[-1]["type"] == "error"
    assert "api key" in events[-1]["data"].lower()


@pytest.mark.asyncio
async def test_stream_anthropic_claude_plan_pathway_never_falls_back_to_paid_api():
    ws = _ws()
    key_resolver = AsyncMock(return_value="sk-paid-key")

    with (
        _settings(allow_paid_fallback=True),
        patch.object(cc, "is_claude_code_available", new=AsyncMock(return_value=False)),
        patch.object(cp, "_resolve_api_key", new=key_resolver),
        patch.object(cp, "_get_anthropic_client", side_effect=AssertionError("must never call paid API")),
    ):
        result = await cp.chat_service.stream_anthropic(
            [{"role": "user", "content": "hello"}],
            ws,
            force_api=True,
            claude_pathway="claude_plan",
        )

    assert result == ""
    key_resolver.assert_not_awaited()
    events = _sent(ws)
    assert events and events[-1]["type"] == "error"
    msg = events[-1]["data"].lower()
    assert "claude" in msg
    assert "api key" in msg or "auto" in msg


@pytest.mark.asyncio
async def test_stream_anthropic_claude_plan_pathway_forwards_model_id_to_cli():
    ws = _ws()
    cli_stream = AsyncMock(return_value="from-plan-opus")

    with (
        _settings(allow_paid_fallback=True),
        patch.object(cc, "is_claude_code_available", new=AsyncMock(return_value=True)),
        patch.object(cc, "stream_chat", new=cli_stream),
        patch.object(cp, "_maybe_match_template", new=AsyncMock(return_value=None)),
        patch.object(cp, "_get_anthropic_client", side_effect=AssertionError("must never call paid API")),
    ):
        result = await cp.chat_service.stream_anthropic(
            [{"role": "user", "content": "hello"}],
            ws,
            tab_id="tab-c1",
            force_api=True,
            model_id="claude-opus-4-7",
            claude_pathway="claude_plan",
        )

    assert result == "from-plan-opus"
    cli_stream.assert_awaited_once()
    assert cli_stream.await_args.kwargs.get("model") == "claude-opus-4-7"


@pytest.mark.asyncio
async def test_agent_anthropic_honors_explicit_model_id_and_claude_pathway():
    ws_plan = _ws()
    key_resolver = AsyncMock(return_value="sk-paid")
    with (
        _settings(allow_paid_fallback=True),
        patch.object(cc, "is_claude_code_available", new=AsyncMock(return_value=False)),
        patch.object(cp, "_resolve_api_key", new=key_resolver),
        patch.object(cp, "_get_anthropic_client", side_effect=AssertionError("must never call paid API")),
    ):
        out = await cp.chat_service.agent_anthropic(
            [{"role": "user", "content": "run check"}],
            ws_plan,
            claude_pathway="claude_plan",
        )
    assert out == ""
    key_resolver.assert_not_awaited()
    assert _sent(ws_plan)[-1]["type"] == "error"

    ws_api = _ws()
    captured_create: list[dict] = []

    class _TextBlock:
        type = "text"
        text = "agent api ok"

    class _Usage:
        input_tokens = 4
        output_tokens = 2
        cache_creation_input_tokens = 0
        cache_read_input_tokens = 0

    class _Resp:
        content = [_TextBlock()]
        usage = _Usage()

    fake_client = MagicMock()

    async def _fake_create(**kwargs):
        captured_create.append(kwargs)
        return _Resp()

    fake_client.messages.create = _fake_create

    with (
        _settings(),
        patch.object(cc, "is_claude_code_available", new=AsyncMock(return_value=True)),
        patch.object(cc, "stream_chat", side_effect=AssertionError("api_key pathway must skip CLI")),
        patch.object(cp, "_resolve_api_key", new=AsyncMock(return_value="sk-explicit")),
        patch.object(cp, "_maybe_match_template", new=AsyncMock(return_value=None)),
        patch.object(cp, "_get_anthropic_client", return_value=fake_client),
        patch.object(cp, "safe_record_chat_turn"),
        patch.object(cp, "_log_chat_completion"),
    ):
        out_api = await cp.chat_service.agent_anthropic(
            [{"role": "user", "content": "run check"}],
            ws_api,
            claude_tier="haiku",
            model_id="claude-opus-5-5",
            claude_pathway="api_key",
        )

    assert out_api == "agent api ok"
    assert captured_create and captured_create[0]["model"] == "claude-opus-5-5"


# ---------------------------------------------------------------------------
# 5. ChatService: Gemini & Codex model_id forwarding
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_stream_gemini_forwards_model_id_across_antigravity_cli_and_api_key():
    # Antigravity pathway
    ag_stream = AsyncMock(return_value="ag-ok")
    with (
        _settings(),
        patch.object(cp.antigravity_provider, "status", new=AsyncMock(return_value="ready")),
        patch.object(cp.antigravity_provider, "stream_chat", new=ag_stream),
    ):
        out = await cp.chat_service.stream_gemini(
            [{"role": "user", "content": "hi"}],
            _ws(),
            system_instruction="sys",
            tab_id="t1",
            gemini_pathway="antigravity",
            model_id="gemini-4-hydrogen-low",
        )
    assert out == "ag-ok"
    assert ag_stream.await_args.kwargs.get("model") == "gemini-4-hydrogen-low"

    # Gemini CLI pathway
    cli_stream = AsyncMock(return_value="cli-ok")
    with (
        _settings(),
        patch.object(cp.gemini_cli_provider, "is_gemini_cli_available", new=AsyncMock(return_value=True)),
        patch.object(cp.gemini_cli_provider, "stream_chat", new=cli_stream),
    ):
        out_cli = await cp.chat_service.stream_gemini(
            [{"role": "user", "content": "hi"}],
            _ws(),
            system_instruction="sys",
            tab_id="t2",
            gemini_pathway="gemini_cli",
            model_id="gemini-3.1-pro",
        )
    assert out_cli == "cli-ok"
    assert cli_stream.await_args.kwargs.get("model") == "gemini-3.1-pro"

    # Gemini API key pathway
    class _FakeChunk:
        text = "api-ok"
        usage_metadata = None
        candidates = []

    import google

    fake_genai = MagicMock()
    fake_client = fake_genai.Client.return_value
    fake_chat = fake_client.chats.create.return_value
    fake_chat.send_message_stream.return_value = [_FakeChunk()]

    cp._clear_gemini_client_cache()
    with (
        _settings(),
        patch.object(cp, "_resolve_api_key", new=AsyncMock(return_value="AIza-test")),
        patch.object(google, "genai", fake_genai, create=True),
        patch.dict(sys.modules, {"google.genai": fake_genai, "google.genai.types": fake_genai.types}),
        patch.object(cp, "_log_chat_completion"),
    ):
        out_api = await cp.chat_service.stream_gemini(
            [{"role": "user", "content": "hi"}],
            _ws(),
            system_instruction="sys",
            gemini_pathway="api_key",
            model_id="gemini-2.5-pro",
        )
    assert out_api == "api-ok"
    assert fake_client.chats.create.call_args.kwargs["model"] == "gemini-2.5-pro"


@pytest.mark.asyncio
async def test_stream_codex_forwards_model_id_to_codex_provider():
    cx_stream = AsyncMock(return_value="codex-ok")
    with patch.object(cp.codex_provider, "stream_chat", new=cx_stream):
        out = await cp.chat_service.stream_codex(
            [{"role": "user", "content": "hi"}],
            _ws(),
            tab_id="tab-cx",
            system_instruction="sys",
            model_id="gpt-6.3-astra",
        )
    assert out == "codex-ok"
    assert cx_stream.await_args.kwargs.get("model") == "gpt-6.3-astra"


# ---------------------------------------------------------------------------
# 6. Chat WebSocket forwarding of model_id and claude_pathway + settings fallback
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_ws_chat_forwards_model_id_and_claude_pathway_with_settings_fallback():
    from fastapi import WebSocketDisconnect
    import routers.chat as chat_router

    claude_calls: list[dict] = []
    gemini_calls: list[dict] = []
    codex_calls: list[dict] = []

    async def fake_stream_anthropic(messages, websocket, **kwargs):
        claude_calls.append(kwargs)
        await websocket.send_json({"type": "token", "data": "c"})
        await websocket.send_json({"type": "done"})
        return "c"

    async def fake_stream_gemini(messages, websocket, **kwargs):
        gemini_calls.append(kwargs)
        await websocket.send_json({"type": "token", "data": "g"})
        await websocket.send_json({"type": "done"})
        return "g"

    async def fake_stream_codex(messages, websocket, **kwargs):
        codex_calls.append(kwargs)
        await websocket.send_json({"type": "token", "data": "x"})
        await websocket.send_json({"type": "done"})
        return "x"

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
            "model": "@claude",
            "tab_id": "t-1",
            "model_id": "claude-opus-4-7",
            "claude_pathway": "api_key",
            "messages": [{"role": "user", "content": "hi claude"}],
        },
        {
            "model": "@claude",
            "tab_id": "t-2",
            "messages": [{"role": "user", "content": "hi claude fallback"}],
        },
        {
            "model": "@gemini",
            "tab_id": "t-3",
            "model_id": "gemini-3.1-pro",
            "gemini_pathway": "gemini_cli",
            "messages": [{"role": "user", "content": "hi gemini"}],
        },
        {
            "model": "@codex",
            "tab_id": "t-4",
            "messages": [{"role": "user", "content": "hi codex fallback"}],
        },
    ])

    stored_settings = {
        "claude_pathway": "claude_plan",
        "claude_model": "claude-sonnet-5-5",
        "gemini_model": "gemini-2.5-pro",
        "codex_model": "gpt-6.3-astra",
    }

    with (
        patch.object(
            chat_router.settings_store,
            "get",
            side_effect=lambda k, d=None: stored_settings.get(k, d),
        ),
        patch.object(chat_router, "MODEL_ALIASES", {**chat_router.MODEL_ALIASES, "codex": "codex"}),
        patch.object(chat_router, "add_chat_context", new=AsyncMock(side_effect=lambda m, *_a, **_k: m)),
        patch.object(chat_router, "_resolve_chat_backend", new=AsyncMock(return_value="claude_code")),
        patch.object(chat_router, "_send_backend_active", new=AsyncMock()),
        patch.object(chat_router, "_handle_memory_trigger", new=AsyncMock()),
        patch.object(chat_router.chat_service, "stream_anthropic", new=fake_stream_anthropic),
        patch.object(chat_router.chat_service, "stream_gemini", new=fake_stream_gemini),
        patch.object(chat_router.chat_service, "stream_codex", new=fake_stream_codex),
        patch("routers.agents.register_chat_session", new=AsyncMock()),
        patch("routers.agents.complete_chat_session", new=AsyncMock()),
    ):
        await chat_router.chat_websocket(ws)

    assert len(claude_calls) == 2
    assert claude_calls[0]["model_id"] == "claude-opus-4-7"
    assert claude_calls[0]["claude_pathway"] == "api_key"
    assert claude_calls[1]["model_id"] == "claude-sonnet-5-5"
    assert claude_calls[1]["claude_pathway"] == "claude_plan"

    assert len(gemini_calls) == 1
    assert gemini_calls[0]["model_id"] == "gemini-3.1-pro"
    assert gemini_calls[0]["gemini_pathway"] == "gemini_cli"

    assert len(codex_calls) == 1
    assert codex_calls[0]["model_id"] == "gpt-6.3-astra"


def test_resolve_codex_dir_honors_codex_home_youros_home_and_dev_profile_isolation(tmp_path, monkeypatch):
    from services import codex_models

    fake_home = tmp_path / "fake-user-home"
    personal_codex = fake_home / ".codex"
    personal_codex.mkdir(parents=True)
    (personal_codex / "models_cache.json").write_text(
        json.dumps(
            {
                "models": [
                    {
                        "slug": "gpt-personal-leak",
                        "display_name": "Personal Leak Model",
                        "visibility": "list",
                        "supported_in_api": True,
                        "priority": 1,
                        "input_modalities": ["text"],
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    (personal_codex / "config.toml").write_text('model = "gpt-personal-leak"\n', encoding="utf-8")
    monkeypatch.setattr(Path, "home", staticmethod(lambda: fake_home))

    explicit_dir = tmp_path / "explicit-codex"
    explicit_dir.mkdir()
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "env-codex-home"))
    assert codex_models._resolve_codex_dir(explicit_dir) == explicit_dir

    # CODEX_HOME set and non-empty wins over YOUROS_HOME and ~/.codex (with ~ expansion).
    env_codex_dir = fake_home / "custom-codex-home"
    env_codex_dir.mkdir(parents=True)
    monkeypatch.setenv("CODEX_HOME", "~/custom-codex-home")
    monkeypatch.setenv("YOUROS_HOME", str(tmp_path / "profile-home"))
    assert codex_models._resolve_codex_dir() == env_codex_dir

    # Blank CODEX_HOME is ignored; when youros_home()/codex-home has models_cache.json or config.toml, use it.
    monkeypatch.setenv("CODEX_HOME", "   ")
    profile_home = tmp_path / "profile-home"
    profile_codex = profile_home / "codex-home"
    profile_codex.mkdir(parents=True)
    (profile_codex / "config.toml").write_text('model = "gpt-profile-model"\n', encoding="utf-8")
    monkeypatch.delenv("YOUROS_RUNTIME_PROFILE", raising=False)
    assert codex_models._resolve_codex_dir() == profile_codex
    assert codex_models.default_codex_model() == "gpt-profile-model"

    (profile_codex / "config.toml").unlink()
    (profile_codex / "models_cache.json").write_text(
        json.dumps(
            {
                "models": [
                    {
                        "slug": "gpt-profile-cached",
                        "display_name": "Profile Cached",
                        "visibility": "list",
                        "supported_in_api": True,
                        "priority": 1,
                        "input_modalities": ["text"],
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    assert codex_models._resolve_codex_dir() == profile_codex
    assert [m["id"] for m in codex_models.list_codex_models()] == ["gpt-profile-cached"]

    # Dev runtime profile with YOUROS_HOME set never leaks ~/.codex even when codex-home is empty.
    empty_dev_home = tmp_path / "dev-youros-home"
    empty_dev_home.mkdir()
    monkeypatch.setenv("YOUROS_HOME", str(empty_dev_home))
    monkeypatch.setenv("YOUROS_RUNTIME_PROFILE", "development")
    assert codex_models._resolve_codex_dir() == empty_dev_home / "codex-home"
    assert codex_models.list_codex_models() == codex_models.FALLBACK_CODEX_MODELS
    assert codex_models.default_codex_model() == codex_models.FALLBACK_CODEX_MODELS[0]["id"]

    # Non-dev profile without cache/config in youros_home()/codex-home falls back to ~/.codex.
    monkeypatch.delenv("YOUROS_RUNTIME_PROFILE", raising=False)
    assert codex_models._resolve_codex_dir() == personal_codex
    assert [m["id"] for m in codex_models.list_codex_models()] == ["gpt-personal-leak"]


@pytest.mark.asyncio
async def test_ws_chat_never_sends_cross_provider_model_id_across_single_multi_and_broadcast():
    from fastapi import WebSocketDisconnect
    import routers.chat as chat_router
    from services import codex_provider

    claude_calls: list[dict] = []
    gemini_calls: list[dict] = []
    codex_calls: list[dict] = []

    async def fake_stream_anthropic(messages, websocket, **kwargs):
        claude_calls.append(kwargs)
        await websocket.send_json({"type": "token", "data": "c-reply"})
        await websocket.send_json({"type": "done"})
        return "c-reply"

    async def fake_stream_gemini(messages, websocket, **kwargs):
        gemini_calls.append(kwargs)
        await websocket.send_json({"type": "token", "data": "g-reply"})
        await websocket.send_json({"type": "done"})
        return "g-reply"

    async def fake_stream_codex(messages, websocket, **kwargs):
        codex_calls.append(kwargs)
        await websocket.send_json({"type": "token", "data": "x-reply"})
        await websocket.send_json({"type": "done"})
        return "x-reply"

    class _InteractiveWS:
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
            if isinstance(data, dict) and data.get("type") == "peer_chat_turns_required":
                await chat_router.start_peer_chat(
                    {"pending_id": data["pending_id"], "turns": 1}
                )

        async def close(self):
            pass

    # Phase 1: no stored fallback models in settings_store.
    # Verify a Claude model_id ("claude-sonnet-4-6") is ONLY forwarded to Claude,
    # never leaked to Gemini or Codex in single-mention, broadcast, or multi-AI turns.
    ws_no_stored = _InteractiveWS([
        {
            "model": "@claude",
            "tab_id": "t-cross-single",
            "model_id": "claude-sonnet-4-6",
            "messages": [{"role": "user", "content": "@gemini quick check"}],
        },
        {
            "model": "@claude",
            "tab_id": "t-cross-broadcast",
            "model_id": "claude-sonnet-4-6",
            "side_by_side": True,
            "messages": [{"role": "user", "content": "hello everyone"}],
        },
        {
            "model": "@claude",
            "tab_id": "t-cross-multi",
            "model_id": "claude-sonnet-4-6",
            "messages": [{"role": "user", "content": "@claude chat with @gemini about tea"}],
        },
    ])

    with (
        patch.object(chat_router.settings_store, "get", side_effect=lambda k, d=None: d),
        patch.object(chat_router, "ALL_MODELS", ("claude", "gemini", "codex")),
        patch.object(chat_router, "MODEL_ALIASES", {**chat_router.MODEL_ALIASES, "codex": "codex"}),
        patch.object(codex_provider, "status", new=AsyncMock(return_value={"state": "ready"})),
        patch.object(chat_router, "add_chat_context", new=AsyncMock(side_effect=lambda m, *_a, **_k: m)),
        patch.object(chat_router, "_resolve_chat_backend", new=AsyncMock(return_value="claude_code")),
        patch.object(chat_router, "_send_backend_active", new=AsyncMock()),
        patch.object(chat_router, "_handle_memory_trigger", new=AsyncMock()),
        patch.object(chat_router.chat_service, "stream_anthropic", new=fake_stream_anthropic),
        patch.object(chat_router.chat_service, "stream_gemini", new=fake_stream_gemini),
        patch.object(chat_router.chat_service, "stream_codex", new=fake_stream_codex),
        patch("routers.agents.register_chat_session", new=AsyncMock()),
        patch("routers.agents.complete_chat_session", new=AsyncMock()),
    ):
        await chat_router.chat_websocket(ws_no_stored)

    # Single @gemini + broadcast + 1-round multi-AI -> 3 gemini calls, 2 claude calls, 1 codex call.
    assert len(claude_calls) == 2
    assert all(c.get("model_id") == "claude-sonnet-4-6" for c in claude_calls)

    assert len(gemini_calls) == 3
    assert all(c.get("model_id") is None for c in gemini_calls)

    assert len(codex_calls) == 1
    assert codex_calls[0].get("model_id") is None

    # Phase 2: Codex o3-mini active in payload while Claude and Gemini have stored models.
    claude_calls.clear()
    gemini_calls.clear()
    codex_calls.clear()

    stored = {
        "claude_model": "claude-opus-4-7",
        "gemini_model": "gemini-3.5-flash",
        "codex_model": "gpt-6.3-astra",
    }
    ws_with_stored = _InteractiveWS([
        {
            "model": "@codex",
            "tab_id": "t-codex-broadcast",
            "model_id": "o3-mini",
            "side_by_side": True,
            "messages": [{"role": "user", "content": "compare approaches"}],
        },
        {
            "model": "@gemini",
            "tab_id": "t-gemini-multi",
            "model_id": "gemini-3.1-pro",
            "messages": [{"role": "user", "content": "@gemini chat with @codex about testing"}],
        },
    ])

    with (
        patch.object(
            chat_router.settings_store,
            "get",
            side_effect=lambda k, d=None: stored.get(k, d),
        ),
        patch.object(chat_router, "ALL_MODELS", ("claude", "gemini", "codex")),
        patch.object(chat_router, "MODEL_ALIASES", {**chat_router.MODEL_ALIASES, "codex": "codex"}),
        patch.object(codex_provider, "status", new=AsyncMock(return_value={"state": "ready"})),
        patch.object(chat_router, "add_chat_context", new=AsyncMock(side_effect=lambda m, *_a, **_k: m)),
        patch.object(chat_router, "_resolve_chat_backend", new=AsyncMock(return_value="claude_code")),
        patch.object(chat_router, "_send_backend_active", new=AsyncMock()),
        patch.object(chat_router, "_handle_memory_trigger", new=AsyncMock()),
        patch.object(chat_router.chat_service, "stream_anthropic", new=fake_stream_anthropic),
        patch.object(chat_router.chat_service, "stream_gemini", new=fake_stream_gemini),
        patch.object(chat_router.chat_service, "stream_codex", new=fake_stream_codex),
        patch("routers.agents.register_chat_session", new=AsyncMock()),
        patch("routers.agents.complete_chat_session", new=AsyncMock()),
    ):
        await chat_router.chat_websocket(ws_with_stored)

    assert len(claude_calls) == 1
    assert claude_calls[0].get("model_id") == "claude-opus-4-7"

    assert len(gemini_calls) == 2
    assert gemini_calls[0].get("model_id") == "gemini-3.5-flash"
    assert gemini_calls[1].get("model_id") == "gemini-3.1-pro"

    assert len(codex_calls) == 2
    assert codex_calls[0].get("model_id") == "o3-mini"
    assert codex_calls[1].get("model_id") == "gpt-6.3-astra"


@pytest.mark.asyncio
async def test_stream_gemini_routes_neon_explicit_and_default_when_antigravity_available():
    """Explicit gemini-4-neon-high and default Antigravity routing both forward gemini-4-neon-high."""
    from services import gemini_models

    ag_stream = AsyncMock(return_value="neon-ok")
    with (
        _settings(),
        patch.object(cp.antigravity_provider, "status", new=AsyncMock(return_value="ready")),
        patch.object(cp.antigravity_provider, "stream_chat", new=ag_stream),
        patch.object(
            gemini_models,
            "discover_antigravity_gemini_models",
            new=AsyncMock(
                return_value=[
                    {"id": "gemini-4-neon-high", "label": "Gemini Neon (High)", "tier": "plan"},
                    {"id": "gemini-4-hydrogen-low", "label": "Gemini Hydrogen (Low)", "tier": "plan"},
                ]
            ),
        ),
    ):
        out_explicit = await cp.chat_service.stream_gemini(
            [{"role": "user", "content": "hi"}],
            _ws(),
            system_instruction="sys",
            tab_id="t-neon-1",
            gemini_pathway="antigravity",
            model_id="gemini-4-neon-high",
        )
        assert out_explicit == "neon-ok"
        assert ag_stream.await_args.kwargs.get("model") == "gemini-4-neon-high"

        out_default = await cp.chat_service.stream_gemini(
            [{"role": "user", "content": "hi"}],
            _ws(),
            system_instruction="sys",
            tab_id="t-neon-2",
            gemini_pathway="auto",
            model_id=None,
        )
        assert out_default == "neon-ok"
        assert ag_stream.await_args.kwargs.get("model") == "gemini-4-neon-high"


@pytest.mark.asyncio
async def test_claude_code_provider_passes_selected_5_6_model_flag():
    """Explicit model=claude-opus-5-6 must override --model in the spawned CLI argv."""
    captured_argv: list[list[str]] = []

    class _FakeProc:
        returncode = 0
        stdin = MagicMock()
        stdout = AsyncMock()
        stderr = AsyncMock()

        def __init__(self):
            self._lines = [
                json.dumps({"type": "result", "result": "ok", "is_error": False}).encode() + b"\n",
                b"",
            ]
            self.stdout.readline = AsyncMock(side_effect=self._lines)
            self.stderr.read = AsyncMock(return_value=b"")

        async def wait(self):
            return 0

    async def _fake_exec(*cmd, **kwargs):
        captured_argv.append(list(cmd))
        return _FakeProc()

    with (
        patch.object(cc, "_find_claude_binary", return_value="/usr/local/bin/claude"),
        patch("asyncio.create_subprocess_exec", side_effect=_fake_exec),
        patch("routers.agents.register_chat_session", new=AsyncMock()),
        patch("routers.agents.complete_chat_session", new=AsyncMock()),
    ):
        await cc.stream_chat(
            [{"role": "user", "content": "hello"}],
            _ws(),
            model="claude-opus-5-6",
        )

    assert captured_argv, "expected claude CLI subprocess invocation"
    argv = captured_argv[0]
    assert "--model" in argv
    assert argv[argv.index("--model") + 1] == "claude-opus-5-6"


@pytest.mark.asyncio
async def test_stream_anthropic_uses_adaptive_thinking_for_claude_4_6_plus():
    """Claude 4.6+ / 5.x models must send adaptive thinking (no budget_tokens); 4.5 keeps budget_tokens."""
    from services.chat_providers import _uses_adaptive_thinking

    assert _uses_adaptive_thinking("claude-opus-5-6") is True
    assert _uses_adaptive_thinking("claude-sonnet-5-6") is True
    assert _uses_adaptive_thinking("claude-opus-5-5") is True
    assert _uses_adaptive_thinking("claude-sonnet-5-5") is True
    assert _uses_adaptive_thinking("claude-opus-4-7") is True
    assert _uses_adaptive_thinking("claude-sonnet-4-6") is True
    assert _uses_adaptive_thinking("claude-haiku-4-5-20251001") is False

    class _FakeThinkingStream:
        def __init__(self):
            self._events = []

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        def __aiter__(self):
            return self

        async def __anext__(self):
            raise StopAsyncIteration

        async def get_final_message(self):
            usage = MagicMock(
                input_tokens=10,
                output_tokens=5,
                cache_creation_input_tokens=0,
                cache_read_input_tokens=0,
            )
            return MagicMock(usage=usage, content=[])

    def _thinking_client(captured_list: list[dict]):
        def _stream(**kwargs):
            captured_list.append(dict(kwargs))
            return _FakeThinkingStream()

        client = MagicMock()
        client.messages.stream = MagicMock(side_effect=_stream)
        return client

    for model_id, expected_thinking in (
        ("claude-opus-5-6", {"type": "adaptive"}),
        ("claude-sonnet-5-6", {"type": "adaptive"}),
        ("claude-haiku-4-5-20251001", {"type": "enabled", "budget_tokens": 10000}),
    ):
        captured: list[dict] = []
        with (
            _settings(),
            patch.object(cp, "_resolve_api_key", new=AsyncMock(return_value="sk-test")),
            patch.object(cp, "_maybe_match_template", new=AsyncMock(return_value=None)),
            patch.object(cp, "_get_anthropic_client", return_value=_thinking_client(captured)),
            patch.object(cp, "safe_record_chat_turn"),
            patch.object(cp, "_log_chat_completion"),
        ):
            await cp.chat_service.stream_anthropic(
                [{"role": "user", "content": "Why does adaptive thinking work better for complex reasoning?"}],
                _ws(),
                model_id=model_id,
                claude_pathway="api_key",
            )
        assert captured, f"expected stream call for {model_id}"
        assert captured[0]["thinking"] == expected_thinking


@pytest.mark.asyncio
async def test_stream_gemini_skips_discovery_when_tools_disallowed_and_drops_ag_model_on_fallbacks(
    monkeypatch,
):
    """Discovery waits for tools_allowed+ready, honors YOUROS_ANTIGRAVITY_MODEL, and strips AG-only IDs on fallbacks."""
    from services import gemini_models
    from services.gemini_cli_provider import resolve_gemini_cli_model

    assert resolve_gemini_cli_model("gemini-4-neon-high") is None
    assert resolve_gemini_cli_model("gemini-4-carbon-high") is None
    assert resolve_gemini_cli_model("gemini-3.1-pro") == "gemini-3.1-pro-preview"

    # 1. Text-only remote device (tools_allowed=False) must never call discover_antigravity_gemini_models.
    discover_mock = AsyncMock(return_value=[{"id": "gemini-4-neon-high", "label": "Gemini Neon (High)", "tier": "plan"}])
    with (
        _settings(),
        patch.object(cp, "remote_tools_allowed", return_value=False),
        patch.object(cp, "_resolve_api_key", new=AsyncMock(return_value="")),
        patch.object(gemini_models, "discover_antigravity_gemini_models", new=discover_mock),
    ):
        await cp.chat_service.stream_gemini(
            [{"role": "user", "content": "hi"}],
            _ws(),
            system_instruction="sys",
            gemini_pathway="antigravity",
        )
    discover_mock.assert_not_awaited()

    # 2. YOUROS_ANTIGRAVITY_MODEL env override is respected without running discovery.
    ag_stream = AsyncMock(return_value="env-ok")
    discover_mock.reset_mock()
    monkeypatch.setenv("YOUROS_ANTIGRAVITY_MODEL", "gemini-4-carbon-high")
    with (
        _settings(),
        patch.object(cp.antigravity_provider, "status", new=AsyncMock(return_value="ready")),
        patch.object(cp.antigravity_provider, "stream_chat", new=ag_stream),
        patch.object(gemini_models, "discover_antigravity_gemini_models", new=discover_mock),
    ):
        out = await cp.chat_service.stream_gemini(
            [{"role": "user", "content": "hi"}],
            _ws(),
            system_instruction="sys",
            gemini_pathway="antigravity",
        )
    assert out == "env-ok"
    assert ag_stream.await_args.kwargs.get("model") == "gemini-4-carbon-high"
    discover_mock.assert_not_awaited()
    monkeypatch.delenv("YOUROS_ANTIGRAVITY_MODEL", raising=False)

    # 3. When Neon High is absent, fall back to the first discovered model.
    ag_stream.reset_mock()
    with (
        _settings(),
        patch.object(cp.antigravity_provider, "status", new=AsyncMock(return_value="ready")),
        patch.object(cp.antigravity_provider, "stream_chat", new=ag_stream),
        patch.object(
            gemini_models,
            "discover_antigravity_gemini_models",
            new=AsyncMock(return_value=[{"id": "gemini-4-carbon-high", "label": "Gemini Carbon (High)", "tier": "plan"}]),
        ),
    ):
        out = await cp.chat_service.stream_gemini(
            [{"role": "user", "content": "hi"}],
            _ws(),
            system_instruction="sys",
            gemini_pathway="antigravity",
        )
    assert out == "env-ok"
    assert ag_stream.await_args.kwargs.get("model") == "gemini-4-carbon-high"

    # 4. Antigravity-only model IDs are dropped when routing to Gemini CLI fallback.
    cli_stream = AsyncMock(return_value="cli-ok")
    with (
        _settings(),
        patch.object(cp.gemini_cli_provider, "is_gemini_cli_available", new=AsyncMock(return_value=True)),
        patch.object(cp.gemini_cli_provider, "stream_chat", new=cli_stream),
    ):
        out = await cp.chat_service.stream_gemini(
            [{"role": "user", "content": "hi"}],
            _ws(),
            system_instruction="sys",
            gemini_pathway="gemini_cli",
            model_id="gemini-4-neon-high",
        )
    assert out == "cli-ok"
    assert "model" not in cli_stream.await_args.kwargs


def test_agents_cost_table_includes_claude_5_6_models():
    """Opus 5.6 and Sonnet 5.6 have explicit rates in _COST_PER_MILLION_TOKENS."""
    from routers.agents import _COST_PER_MILLION_TOKENS, _estimate_cost

    assert _COST_PER_MILLION_TOKENS["claude-opus-5-6"] == 30.0
    assert _COST_PER_MILLION_TOKENS["claude-sonnet-5-6"] == 6.0
    assert _estimate_cost("claude-opus-5-6", 1_000_000) == 30.0
    assert _estimate_cost("claude-sonnet-5-6", 1_000_000) == 6.0
