"""yourOS never moves a chat from someone's plan to a paid key on its own."""
from __future__ import annotations

import json
import time
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from services import chat_providers as cp
from services import claude_code_provider as cc

IMAGE = {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "AAAA"}}


def _settings(**values):
    return patch.object(cp.settings_store, "get", side_effect=lambda k, d=None: values.get(k, d))


def _ws():
    ws = MagicMock()
    ws.send_json = AsyncMock()
    return ws


def _sent(ws):
    return [c.args[0] for c in ws.send_json.call_args_list]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "available,unclear,seen,allow,expected",
    [
        (True, False, False, False, "claude_code"),
        # The key is this person's only sign-in, so using it is no surprise.
        (False, False, False, False, "anthropic_api"),
        # Signed out, or the check itself failed: stay on the plan and say so.
        (False, False, True, False, "claude_code"),
        (False, True, False, False, "claude_code"),
        # They said a key may step in.
        (False, True, True, True, "anthropic_api"),
    ],
)
async def test_which_claude_sign_in_is_used(available, unclear, seen, allow, expected):
    with _settings(claude_plan_seen=seen, allow_paid_fallback=allow), patch.object(
        cp.settings_store, "update"
    ), patch.object(cc, "is_claude_code_available", new=AsyncMock(return_value=available)), patch.object(
        cc, "sign_in_check_failed", return_value=unclear
    ):
        assert await cp._resolve_chat_backend() == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("settings_page", ["auto", "claude_code", "anthropic_api"])
@pytest.mark.parametrize("picker", ["auto", "claude_plan", "api_key"])
@pytest.mark.parametrize("asked", [None, "auto", "claude_plan", "api_key"])
@pytest.mark.parametrize("signed_in", [True, False])
@pytest.mark.parametrize("backup", [True, False])
async def test_choosing_the_subscription_anywhere_never_costs_money(settings_page, picker, asked, signed_in, backup):
    """Chat, group replies, background jobs and drafts all honor the one choice."""
    from services import ai_backend

    if settings_page != "claude_code" and picker != "claude_plan":
        pytest.skip("the subscription was not chosen")
    key = AsyncMock(return_value="sk-saved")
    hello = [{"role": "user", "content": "hi"}]
    with _settings(
        chat_backend_preference=settings_page, claude_pathway=picker, allow_paid_fallback=backup
    ), patch.object(cp.settings_store, "update"), patch.object(cp, "_resolve_api_key", new=key), patch.object(
        cc, "is_claude_code_available", new=AsyncMock(return_value=signed_in)
    ), patch.object(cc, "complete", new=AsyncMock(return_value="a draft")), patch.object(
        cc, "stream_chat", new=AsyncMock(return_value="ok")
    ), patch("anthropic.AsyncAnthropic", side_effect=AssertionError("used the paid key")):
        assert (await ai_backend.resolve_ai_backend())["kind"] == "claude_code"
        await cp.chat_service.stream_anthropic(hello, _ws(), claude_pathway=asked)
        await cp.chat_service.stream_anthropic(hello, _ws(), claude_pathway=asked, force_api=True, disable_tools=True)
        await cp.chat_service.agent_anthropic(hello, _ws(), claude_pathway=asked, tab_id="t")
        try:
            await ai_backend._draft_claude_readonly("hi", "", 100, allow_paid_fallback=backup)
        except RuntimeError as problem:
            assert not signed_in and "not connected" in str(problem)
    key.assert_not_awaited()


@pytest.mark.parametrize("before, change, after", [
    ({}, {"chat_backend_preference": "claude_code"}, ("claude_code", "claude_plan")),
    ({"claude_pathway": "api_key"}, {"chat_backend_preference": "claude_code"}, ("claude_code", "claude_plan")),
    ({"claude_pathway": "claude_plan"}, {"chat_backend_preference": "auto"}, ("auto", "auto")),
    ({}, {"chat_backend_preference": "anthropic_api"}, ("anthropic_api", "api_key")),
    ({}, {"claude_pathway": "claude_plan"}, ("claude_code", "claude_plan")),
    # "API key" in the chat picker is for chats. Background work stays on Auto.
    ({"chat_backend_preference": "claude_code"}, {"claude_pathway": "api_key"}, ("auto", "api_key")),
    ({"chat_backend_preference": "anthropic_api"}, {"claude_pathway": "auto"}, ("auto", "auto")),
    ({"chat_backend_preference": "claude_code"}, {"dark_mode": True}, ("claude_code", "auto")),
])
@pytest.mark.parametrize("method", ["patch", "put"])
def test_settings_and_the_chat_picker_stay_in_step(before, change, after, method):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from routers import settings as settings_router

    app = FastAPI()
    app.include_router(settings_router.router)
    cp.settings_store.update({"chat_backend_preference": "auto", "claude_pathway": "auto", **before})
    assert getattr(TestClient(app), method)("/settings", json=change).status_code == 200
    saved = cp.settings_store.load()
    assert (saved["chat_backend_preference"], saved["claude_pathway"]) == after


@pytest.mark.asyncio
async def test_a_working_plan_is_remembered():
    with _settings(), patch.object(cp.settings_store, "update") as update, patch.object(
        cc, "is_claude_code_available", new=AsyncMock(return_value=True)
    ):
        await cp._resolve_chat_backend()
    update.assert_called_once_with({"claude_plan_seen": True})


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "messages,kwargs",
    [
        ([{"role": "user", "content": "hi"}], {"force_api": True, "disable_tools": True}),
        ([{"role": "user", "content": [IMAGE, {"type": "text", "text": "what is this"}]}], {"tab_id": "t"}),
    ],
    ids=["all-mode", "picture"],
)
async def test_all_mode_and_pictures_stay_on_the_plan(messages, kwargs):
    stream = AsyncMock(return_value="ok")
    with _settings(), patch.object(
        cp, "_resolve_chat_backend", new=AsyncMock(return_value="claude_code")
    ), patch.object(cp, "_resolve_api_key", new=AsyncMock(return_value="sk-saved")), patch.object(
        cp, "_maybe_match_template", new=AsyncMock(return_value=None)
    ), patch.object(cp, "_get_anthropic_client", side_effect=AssertionError("used the paid key")), patch.object(
        cc, "stream_chat", new=stream
    ):
        assert await cp.chat_service.stream_anthropic(messages, _ws(), **kwargs) == "ok"
    stream.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("allow", [False, True])
async def test_gemini_plan_failure_asks_before_using_the_key(allow):
    ws = _ws()
    key = AsyncMock(return_value="")
    with _settings(allow_paid_fallback=allow), patch(
        "services.provider_detection.detect_vertex_gemini", new=AsyncMock(return_value={"available": False})
    ), patch.object(cp.gemini_cli_provider, "is_gemini_cli_available", new=AsyncMock(return_value=True)), patch.object(
        cp.gemini_cli_provider, "stream_chat", new=AsyncMock(side_effect=RuntimeError("UNSUPPORTED_CLIENT"))
    ), patch.object(cp, "_resolve_api_key", new=key):
        await cp.chat_service.stream_gemini([{"role": "user", "content": "hi"}], ws, system_instruction="x")
    asked_for_gemini_key = any(c.args == ("gemini_api_key",) for c in key.await_args_list)
    assert asked_for_gemini_key is allow
    if not allow:
        text = _sent(ws)[-1]["data"]
        assert "Antigravity" in text and "Settings" in text


def test_bad_key_is_not_called_a_usage_limit():
    raw = "400 INVALID_ARGUMENT. API key not valid. request id 8c429f"
    assert "missing or invalid" in cp._friendly_gemini_error(raw)


@pytest.mark.parametrize("raw", ["429 RESOURCE_EXHAUSTED", "Error code: 429 Too Many Requests"])
def test_real_usage_limits_still_say_so(raw):
    assert "usage limit" in cp._friendly_gemini_error(raw)


def test_429_inside_another_number_is_not_a_usage_limit():
    assert "usage limit" not in cp._friendly_gemini_error("503 upstream, trace 94291")


@pytest.mark.asyncio
@patch("services.native_approval.platform", new="darwin")
@patch("services.native_approval._active_console", new=lambda: True)
@patch("services.native_approval._authenticate", new=lambda reason: True)
async def test_saving_a_key_forgets_the_old_one():
    from routers import secrets

    cp._API_KEY_CACHE["gemini_api_key"] = (time.monotonic(), "old")
    cp._GEMINI_CLIENT_CACHE[("old", "m")] = object()
    with patch.object(secrets.ostk, "secret_set", new=AsyncMock()):
        await secrets.set_secret(secrets.SecretSetRequest(key="GEMINI_API_KEY", value="new"))
    assert not cp._API_KEY_CACHE and not cp._GEMINI_CLIENT_CACHE


# --- what Claude receives on the plan path -------------------------------------


async def _claude_input(messages, *, resume):
    """Return the content blocks yourOS would hand to the Claude program."""
    captured = []

    class Stop(BaseException):
        pass

    def write(raw):
        captured.append(json.loads(raw)["message"]["content"])
        raise Stop

    proc = MagicMock(returncode=None)
    proc.stdin.write = write
    tab = f"billing-test-{resume}"
    session = cc._session_id_for_tab(tab)
    (cc._known_sessions.add if resume else cc._known_sessions.discard)(session)
    try:
        with patch.object(cc, "_find_claude_binary", return_value="/x/claude"), patch.object(
            cc, "_get_or_start_warm_proc", new=AsyncMock(return_value=proc)
        ):
            await cc.stream_chat(cp._transform_messages_for_provider(messages, "claude"), _ws(), tab_id=tab)
    except Stop:
        pass
    finally:
        cc._known_sessions.discard(session)
        cc._warm_proc_locks.pop(tab, None)
    return captured[0]


@pytest.mark.asyncio
async def test_a_picture_reaches_claude_on_the_plan():
    blocks = await _claude_input(
        [{"role": "user", "content": [IMAGE, {"type": "text", "text": "what is this"}]}], resume=False
    )
    assert IMAGE in blocks
    assert "what is this" in blocks[-1]["text"]


CHAT = [
    {"role": "user", "content": "Code one is MARZIPAN"},
    {"role": "assistant", "content": "noted", "model": "claude"},
    {"role": "user", "content": "Code two is LANTERN"},
    {"role": "assistant", "content": "I have LANTERN", "model": "gemini"},
    {"role": "user", "content": "What are both codes?"},
]


@pytest.mark.asyncio
async def test_switching_back_sends_only_what_claude_missed():
    text = (await _claude_input(CHAT, resume=True))[0]["text"]
    assert "LANTERN" in text and "What are both codes?" in text
    assert "MARZIPAN" not in text


@pytest.mark.asyncio
async def test_after_a_restart_claude_gets_the_whole_chat():
    text = (await _claude_input(CHAT, resume=False))[0]["text"]
    assert "MARZIPAN" in text and "LANTERN" in text and "What are both codes?" in text


# --- Gemini through Antigravity ------------------------------------------------


async def _gemini(plan, *, allow=False, seen=True, answer=None):
    ws, key = _ws(), AsyncMock(return_value="")
    stream = AsyncMock(return_value="hi") if answer is None else AsyncMock(side_effect=answer)
    with _settings(allow_paid_fallback=allow, gemini_plan_seen=seen), patch.object(
        cp.antigravity_provider, "status", new=AsyncMock(return_value=plan)
    ), patch.object(cp.antigravity_provider, "stream_chat", new=stream), patch(
        "services.provider_detection.detect_vertex_gemini", new=AsyncMock(return_value={"available": False})
    ), patch.object(cp.gemini_cli_provider, "is_gemini_cli_available", new=AsyncMock(return_value=False)), patch.object(
        cp, "_resolve_api_key", new=key
    ):
        out = await cp.chat_service.stream_gemini(
            [{"role": "user", "content": "hi"}], ws, system_instruction="x", tab_id="t9"
        )
    used_key = any(c.args == ("gemini_api_key",) for c in key.await_args_list)
    return out, ws, used_key, stream


@pytest.mark.asyncio
async def test_gemini_uses_the_google_plan_first():
    out, _, used_key, stream = await _gemini("ready")
    assert out == "hi" and not used_key
    assert stream.await_args.kwargs["tab_id"] == "t9"


@pytest.mark.asyncio
@pytest.mark.parametrize("allow", [False, True])
async def test_a_google_plan_limit_only_uses_the_key_with_permission(allow):
    err = cp.antigravity_provider.AntigravityError("Your Google plan has reached its limit")
    _, ws, used_key, _ = await _gemini("ready", allow=allow, answer=err)
    assert used_key is allow
    if not allow:
        assert _sent(ws)[-1] == {"type": "error", "data": "Your Google plan has reached its limit"}


@pytest.mark.asyncio
@pytest.mark.parametrize("plan", ["needs_sign_in", "not_installed", "unknown"])
async def test_a_lost_google_sign_in_is_explained(plan):
    _, ws, used_key, stream = await _gemini(plan)
    assert not used_key and "Antigravity" in _sent(ws)[-1]["data"]
    stream.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_key_still_works_for_someone_who_never_had_a_google_plan():
    _, _, used_key, _ = await _gemini("not_installed", seen=False)
    assert used_key


# --- Item 12: limited phone never spends on Gemini key unexpectedly ------------


@pytest.mark.asyncio
@pytest.mark.parametrize("pathway", ["auto", "antigravity", "gemini_cli"])
@pytest.mark.parametrize("permission", ["view", "interact"])
async def test_limited_phone_never_spends_on_gemini_key_without_permission(pathway, permission):
    from services.remote_access import REMOTE_REQUEST_CTX

    ws = _ws()
    key = AsyncMock(return_value="AIza-saved-paid-key")
    tok = REMOTE_REQUEST_CTX.set(
        {"is_remote": True, "device_id": "dev_limited", "permission": permission}
    )
    try:
        with _settings(allow_paid_fallback=False, gemini_plan_seen=False), patch(
            "services.provider_detection.detect_vertex_gemini",
            new=AsyncMock(return_value={"available": False}),
        ), patch.object(cp, "_resolve_api_key", new=key):
            out = await cp.chat_service.stream_gemini(
                [{"role": "user", "content": "hi"}],
                ws,
                system_instruction="x",
                gemini_pathway=pathway,
            )
    finally:
        REMOTE_REQUEST_CTX.reset(tok)

    assert out == ""
    asked_for_key = any(c.args == ("gemini_api_key",) for c in key.await_args_list)
    assert not asked_for_key, f"limited phone ({permission}) silently used gemini_api_key on pathway={pathway}"
    assert any(m.get("type") == "error" and "Full control" in str(m.get("data", "")) for m in _sent(ws))


@pytest.mark.asyncio
async def test_limited_phone_can_use_gemini_key_when_explicitly_picked():
    from services.remote_access import REMOTE_REQUEST_CTX

    ws = _ws()
    key = AsyncMock(return_value="")
    tok = REMOTE_REQUEST_CTX.set(
        {"is_remote": True, "device_id": "dev_limited", "permission": "interact"}
    )
    try:
        with _settings(allow_paid_fallback=False), patch.object(cp, "_resolve_api_key", new=key):
            await cp.chat_service.stream_gemini(
                [{"role": "user", "content": "hi"}],
                ws,
                system_instruction="x",
                gemini_pathway="api_key",
            )
    finally:
        REMOTE_REQUEST_CTX.reset(tok)

    assert any(c.args == ("gemini_api_key",) for c in key.await_args_list)


@pytest.mark.asyncio
@pytest.mark.parametrize("pathway", ["auto", "antigravity", "gemini_cli"])
async def test_limited_phone_can_use_gemini_key_when_paid_fallback_allowed(pathway):
    from services.remote_access import REMOTE_REQUEST_CTX

    ws = _ws()
    key = AsyncMock(return_value="")
    tok = REMOTE_REQUEST_CTX.set(
        {"is_remote": True, "device_id": "dev_limited", "permission": "interact"}
    )
    try:
        with _settings(allow_paid_fallback=True), patch(
            "services.provider_detection.detect_vertex_gemini",
            new=AsyncMock(return_value={"available": False}),
        ), patch.object(cp, "_resolve_api_key", new=key):
            await cp.chat_service.stream_gemini(
                [{"role": "user", "content": "hi"}],
                ws,
                system_instruction="x",
                gemini_pathway=pathway,
            )
    finally:
        REMOTE_REQUEST_CTX.reset(tok)

    assert any(c.args == ("gemini_api_key",) for c in key.await_args_list)
