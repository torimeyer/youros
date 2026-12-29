"""A phone that drops off can rejoin its reply, stop it, and never lose it."""
from __future__ import annotations

import asyncio

import pytest

from tests.test_chat_multi_device_sync import _AsyncFakeWS, _router_patches


def _ask(tab="tab-1", reply_id="a1", text="hi"):
    return {
        "model": "@claude", "tab_id": tab, "assistant_message_id": reply_id,
        "messages": [{"id": f"u-{reply_id}", "role": "user", "content": text}],
    }


class _Turn:
    """A model that writes one part, waits, then writes the rest."""

    def __init__(self):
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.calls = 0

    async def __call__(self, provider, messages, websocket, *args, **kwargs):
        self.calls += 1
        await websocket.send_json({"type": "token", "data": "Part 1. "})
        self.started.set()
        await self.release.wait()
        await websocket.send_json({"type": "token", "data": "Part 2."})
        await websocket.send_json({"type": "done"})
        return "Part 1. Part 2."


@pytest.fixture
def chat(tmp_path):
    import routers.chat as router
    from services.chat_history_store import ChatHistoryStore

    turn = _Turn()
    store = ChatHistoryStore(tmp_path / "chat_history.json")
    patches = _router_patches(router, turn, store)
    for p in patches:
        p.start()
    router._running_turns.clear()
    yield router, turn, store
    for p in patches:
        p.stop()


async def _drop_mid_reply(router, turn):
    phone = _AsyncFakeWS()
    first = asyncio.create_task(router.chat_websocket(phone))
    await phone.inbox.put(_ask())
    await asyncio.wait_for(turn.started.wait(), 2)
    await phone.inbox.put(None)
    await asyncio.sleep(0.02)
    back = _AsyncFakeWS()
    second = asyncio.create_task(router.chat_websocket(back))
    return first, back, second


def _saved(store):
    return [m for m in store.load()["tabs"][0]["messages"] if m["role"] == "assistant"]


@pytest.mark.asyncio
async def test_rejoining_shows_what_was_written_and_the_rest_live(chat):
    router, turn, store = chat
    first, back, second = await _drop_mid_reply(router, turn)
    await back.inbox.put({"type": "rejoin", "tab_id": "tab-1", "assistant_message_id": "a1"})
    await asyncio.sleep(0.02)
    assert back.sent[0]["data"] == {"running": True, "live": True, "message_id": "a1", "text": "Part 1. "}
    turn.release.set()
    await asyncio.wait_for(first, 2)
    assert [f["type"] for f in back.sent[1:]][:2] == ["token", "done"]
    assert back.sent[1]["data"] == "Part 2."
    assert _saved(store)[0]["content"] == "Part 1. Part 2."
    await back.inbox.put(None)
    await second


@pytest.mark.asyncio
async def test_rejoining_too_late_says_it_is_over(chat):
    router, turn, store = chat
    first, back, second = await _drop_mid_reply(router, turn)
    turn.release.set()
    await asyncio.wait_for(first, 2)
    await back.inbox.put({"type": "rejoin", "tab_id": "tab-1", "assistant_message_id": "a1"})
    await back.inbox.put(None)
    await second
    assert back.sent == [{"type": "rejoin", "tab_id": "tab-1", "data": {"running": False}}]
    assert router._running_turns == {}


@pytest.mark.asyncio
async def test_stop_from_the_new_connection_stops_the_real_reply(chat):
    router, turn, store = chat
    first, back, second = await _drop_mid_reply(router, turn)
    await back.inbox.put({"type": "cancel", "tab_id": "tab-1"})
    await asyncio.wait_for(first, 2)
    assert [f["type"] for f in back.sent] == ["cancelled", "done"]
    assert _saved(store)[0]["content"] == "Part 1. " and _saved(store)[0]["cancelled"] is True
    await back.inbox.put(None)
    await second


@pytest.mark.asyncio
async def test_a_second_message_waits_for_the_first_reply(chat):
    router, turn, store = chat
    first, back, second = await _drop_mid_reply(router, turn)
    await back.inbox.put(_ask(reply_id="a2", text="and this?"))
    await asyncio.sleep(0.05)
    assert turn.calls == 1
    turn.release.set()
    await asyncio.wait_for(first, 2)
    await back.inbox.put(None)
    await asyncio.wait_for(second, 2)
    assert turn.calls == 2


@pytest.mark.asyncio
async def test_a_send_that_fails_before_the_drop_is_noticed_keeps_the_reply(chat):
    router, turn, store = chat
    phone = _AsyncFakeWS()
    task = asyncio.create_task(router.chat_websocket(phone))
    await phone.inbox.put(_ask())
    await asyncio.wait_for(turn.started.wait(), 2)

    async def broken(_data):
        raise RuntimeError("socket is gone")

    phone.send_json = broken
    turn.release.set()
    await asyncio.sleep(0.05)
    await phone.inbox.put(None)
    await asyncio.wait_for(task, 2)
    assert _saved(store)[0]["content"] == "Part 1. Part 2."


@pytest.mark.asyncio
async def test_a_reply_that_ends_during_the_hand_over_still_ends_on_the_new_screen(chat):
    router, turn, store = chat
    first, back, second = await _drop_mid_reply(router, turn)
    plain_send = back.send_json

    async def slow(frame):
        if frame["type"] == "rejoin":
            turn.release.set()  # the rest arrives while this is on its way
            await asyncio.sleep(0.05)
        await plain_send(frame)

    back.send_json = slow
    await back.inbox.put({"type": "rejoin", "tab_id": "tab-1", "assistant_message_id": "a1"})
    await asyncio.wait_for(first, 2)
    assert [(f["type"], f.get("data") if f["type"] == "token" else None) for f in back.sent][:3] == [
        ("rejoin", None), ("token", "Part 2."), ("done", None)]
    assert back.sent[0]["data"]["text"] == "Part 1. "
    await back.inbox.put(None)
    await second


@pytest.mark.asyncio
async def test_a_second_screen_never_freezes_the_first(chat):
    router, turn, store = chat
    mac, phone = _AsyncFakeWS(), _AsyncFakeWS()
    first = asyncio.create_task(router.chat_websocket(mac))
    await mac.inbox.put(_ask())
    await asyncio.wait_for(turn.started.wait(), 2)
    second = asyncio.create_task(router.chat_websocket(phone))
    await phone.inbox.put({"type": "rejoin", "tab_id": "tab-1", "assistant_message_id": "a1"})
    await asyncio.sleep(0.02)
    turn.release.set()
    await asyncio.sleep(0.05)
    for screen in (mac, phone):
        assert [f["type"] for f in screen.sent][-2:] == ["token", "done"]
        assert screen.sent[-2]["data"] == "Part 2."
        await screen.inbox.put(None)
    await asyncio.wait_for(asyncio.gather(first, second), 2)


@pytest.mark.asyncio
async def test_stopping_on_the_phone_also_ends_it_on_the_mac(chat):
    router, turn, store = chat
    mac, phone = _AsyncFakeWS(), _AsyncFakeWS()
    first = asyncio.create_task(router.chat_websocket(mac))
    await mac.inbox.put(_ask())
    await asyncio.wait_for(turn.started.wait(), 2)
    second = asyncio.create_task(router.chat_websocket(phone))
    await phone.inbox.put({"type": "cancel", "tab_id": "tab-1"})
    await asyncio.sleep(0.05)
    for screen in (mac, phone):
        assert [f["type"] for f in screen.sent][-2:] == ["cancelled", "done"]
        await screen.inbox.put(None)
    await asyncio.wait_for(asyncio.gather(first, second), 2)


@pytest.mark.asyncio
@pytest.mark.parametrize("phone_drops", [False, True])
async def test_each_part_of_a_group_reply_is_saved_on_its_own(chat, monkeypatch, phone_drops):
    """Both answers used to be saved together inside the first bubble."""
    router, _turn, store = chat
    started, release = asyncio.Event(), asyncio.Event()

    async def group(*, websocket, models, **_):
        for model in models:
            await websocket.send_json({"type": "multi_ai_turn_start", "data": {"model": model, "round": 1}})
        await websocket.send_json({"type": "token", "data": "I am ", "model": models[0]})
        await websocket.send_json({"type": "token", "data": "And I am ", "model": models[1]})
        started.set()
        await release.wait()
        for model in models:
            await websocket.send_json({"type": "token", "data": model, "model": model})
        await websocket.send_json({"type": "done"})

    monkeypatch.setattr(router, "stream_group_broadcast", group)
    phone = _AsyncFakeWS()
    task = asyncio.create_task(router.chat_websocket(phone))
    await phone.inbox.put({**_ask(text="hello"), "side_by_side": True})
    await asyncio.wait_for(started.wait(), 2)
    if phone_drops:
        await phone.inbox.put(None)
        await asyncio.sleep(0.02)
    release.set()
    await asyncio.sleep(0.05)
    if not phone_drops:
        await phone.inbox.put(None)
    await asyncio.wait_for(task, 2)

    names = [f["data"]["message_id"] for f in phone.sent if f["type"] == "multi_ai_turn_start"]
    saved = _saved(store)
    assert [m["id"] for m in saved] == names[:2] == ["a1", "a1-2"]
    assert [m["content"] for m in saved] == [f"I am {saved[0]['model']}", f"And I am {saved[1]['model']}"]
    assert [m["role"] for m in store.load()["tabs"][0]["messages"]] == ["user", "assistant", "assistant"]


REAL = {"id": "a1", "role": "assistant", "content": "The real answer.", "server_saved": True}


@pytest.mark.parametrize("stale", [
    {"content": "Connection error: Connection error. Please try again.", "isError": True},
    {"content": "Connection error", "isError": True, "server_saved": True},
    {"content": "The real", "cancelled": True},
    {"content": ""},
])
def test_an_old_phone_copy_never_replaces_a_saved_reply(stale):
    from services.chat_revision import _merge_single_message

    merged = _merge_single_message(REAL, {"id": "a1", "role": "assistant", **stale})
    assert merged["content"] == "The real answer."
    assert not merged.get("isError") and not merged.get("cancelled")


def test_the_saved_reply_replaces_an_error_that_got_there_first():
    from services.chat_revision import _merge_single_message

    error = {"id": "a1", "role": "assistant", "content": "Connection error", "isError": True, "cancelled": True}
    merged = _merge_single_message(error, REAL)
    assert merged["content"] == "The real answer."
    assert "isError" not in merged and "cancelled" not in merged


def test_a_real_stop_and_a_real_error_still_save():
    from services.chat_revision import _merge_single_message

    stopped = _merge_single_message({**REAL, "cancelled": True}, {**REAL, "cancelled": True})
    assert stopped["cancelled"] is True
    fresh = _merge_single_message(
        {"id": "a2", "role": "assistant", "content": ""},
        {"id": "a2", "role": "assistant", "content": "Gemini is signed out.", "isError": True},
    )
    assert fresh["isError"] is True and fresh["content"] == "Gemini is signed out."
