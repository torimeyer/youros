"""A phone that drops off can rejoin its reply, stop it, and never lose it."""
from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from starlette.websockets import WebSocketState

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
    router._SEEN_REPLY_IDS.clear()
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
    assert back.sent == [{"type": "rejoin", "tab_id": "tab-1", "reply_id": "a1", "data": {"running": False}}]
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
    monkeypatch.setattr("services.codex_provider.status", AsyncMock(return_value={"state": "not_installed"}))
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


@pytest.mark.asyncio
async def test_waiting_replies_run_one_at_a_time_in_order(chat):
    """Two waiting replies used to start together when the first one ended."""
    router, _turn, _store = chat
    order, running, most = [], 0, 0

    async def answer(provider, messages, websocket, *args, **kwargs):
        nonlocal running, most
        running += 1
        most = max(most, running)
        order.append(messages[-1]["content"])
        await asyncio.sleep(0.03)
        running -= 1
        await websocket.send_json({"type": "done"})
        return "ok"

    with patch.object(router, "call_model", new=answer):
        screens = [_AsyncFakeWS() for _ in range(3)]
        tasks = []
        for n, screen in enumerate(screens):
            tasks.append(asyncio.create_task(router.chat_websocket(screen)))
            await screen.inbox.put(_ask(reply_id=f"a{n}", text=f"question {n}"))
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.2)
        for screen in screens:
            await screen.inbox.put(None)
        await asyncio.wait_for(asyncio.gather(*tasks), 2)
    assert most == 1
    assert [text[-10:] for text in order] == ["question 0", "question 1", "question 2"]
    assert router._chat_lines == {} and router._running_turns == {}


@pytest.mark.asyncio
async def test_a_waiting_reply_can_be_stopped_before_it_starts(chat):
    router, turn, _store = chat
    mac, phone = _AsyncFakeWS(), _AsyncFakeWS()
    first = asyncio.create_task(router.chat_websocket(mac))
    await mac.inbox.put(_ask())
    await asyncio.wait_for(turn.started.wait(), 2)
    second = asyncio.create_task(router.chat_websocket(phone))
    await phone.inbox.put(_ask(reply_id="a2", text="and this?"))
    await asyncio.sleep(0.02)
    await phone.inbox.put({"type": "cancel", "tab_id": "tab-1"})
    await asyncio.sleep(0.02)
    assert [f["type"] for f in phone.sent][-2:] == ["cancelled", "done"]
    turn.release.set()
    await asyncio.sleep(0.05)
    assert turn.calls == 1
    for screen in (mac, phone):
        await screen.inbox.put(None)
    await asyncio.wait_for(asyncio.gather(first, second), 2)
    assert router._chat_lines == {}


@pytest.mark.asyncio
@pytest.mark.parametrize("from_phone", [False, True])
async def test_a_late_stop_never_stops_the_next_reply(chat, from_phone):
    router, turn, _store = chat
    mac, phone = _AsyncFakeWS(), _AsyncFakeWS()
    tasks = [asyncio.create_task(router.chat_websocket(s)) for s in (mac, phone)]
    await mac.inbox.put(_ask(reply_id="a2"))
    await asyncio.wait_for(turn.started.wait(), 2)
    screen = phone if from_phone else mac
    await screen.inbox.put({"type": "cancel", "tab_id": "tab-1", "assistant_message_id": "a1"})
    await asyncio.sleep(0.03)
    # It says which reply is running, so a screen that did not know can show it.
    assert screen.sent[-1] == {"type": "done", "cancelled": True, "still_running": "a2", "tab_id": "tab-1", "reply_id": "a1"}
    assert router._running_turns["tab-1"].message_id == "a2"
    # The right name still stops it.
    await screen.inbox.put({"type": "cancel", "tab_id": "tab-1", "assistant_message_id": "a2"})
    await asyncio.sleep(0.05)
    assert router._running_turns == {} and router._turns_by_reply == {}
    for s in (mac, phone):
        await s.inbox.put(None)
    await asyncio.wait_for(asyncio.gather(*tasks), 2)


@pytest.mark.asyncio
async def test_a_question_that_has_not_started_can_be_stopped(chat):
    """One window has one connection, so a second chat's question waits behind the first."""
    router, turn, _store = chat
    mac = _AsyncFakeWS()
    task = asyncio.create_task(router.chat_websocket(mac))
    await mac.inbox.put(_ask())
    await asyncio.wait_for(turn.started.wait(), 2)
    await mac.inbox.put(_ask(tab="tab-2", reply_id="b1"))
    await mac.inbox.put({"type": "cancel", "tab_id": "tab-2", "assistant_message_id": "b1"})
    await asyncio.sleep(0.03)
    assert mac.sent[-1] == {"type": "done", "cancelled": True, "tab_id": "tab-2", "reply_id": "b1"}
    turn.release.set()
    await mac.inbox.put(None)
    await asyncio.wait_for(task, 2)
    assert turn.calls == 1


@pytest.mark.asyncio
async def test_another_device_can_stop_a_reply_that_is_still_waiting(chat):
    router, turn, _store = chat
    mac, phone, tablet = _AsyncFakeWS(), _AsyncFakeWS(), _AsyncFakeWS()
    tasks = [asyncio.create_task(router.chat_websocket(s)) for s in (mac, phone, tablet)]
    await mac.inbox.put(_ask())
    await asyncio.wait_for(turn.started.wait(), 2)
    await phone.inbox.put(_ask(reply_id="a2", text="and this?"))
    deadline = asyncio.get_running_loop().time() + 2.0
    while not any(
        item.get("assistant_message_id") == "a2"
        for _ws, q in router._not_started
        for item in q
    ):
        if asyncio.get_running_loop().time() >= deadline:
            break
        await asyncio.sleep(0.01)
    await tablet.inbox.put({"type": "cancel", "tab_id": "tab-1", "assistant_message_id": "a2"})
    deadline = asyncio.get_running_loop().time() + 2.0
    while not any(msg.get("type") == "done" for msg in tablet.sent):
        if asyncio.get_running_loop().time() >= deadline:
            break
        await asyncio.sleep(0.01)
    assert router._running_turns["tab-1"].message_id == "a1"
    turn.release.set()
    for s in (mac, phone, tablet):
        await s.inbox.put(None)
    await asyncio.wait_for(asyncio.gather(*tasks), 2)
    assert turn.calls == 1 and tablet.sent[-1]["type"] == "done"


@pytest.mark.asyncio
async def test_a_question_waiting_on_one_device_can_be_stopped_from_another(chat):
    """The other device used to hear "stopped", and then the question ran anyway."""
    router, turn, _store = chat
    mac, phone = _AsyncFakeWS(), _AsyncFakeWS()
    tasks = [asyncio.create_task(router.chat_websocket(s)) for s in (mac, phone)]
    await mac.inbox.put(_ask())
    await asyncio.wait_for(turn.started.wait(), 2)
    await mac.inbox.put(_ask(tab="tab-2", reply_id="b1"))
    await asyncio.sleep(0.02)
    await phone.inbox.put({"type": "rejoin", "tab_id": "tab-2", "assistant_message_id": "b1"})
    await asyncio.sleep(0.02)
    assert phone.sent[-1]["data"] == {"running": True, "live": False}
    await phone.inbox.put({"type": "cancel", "tab_id": "tab-2", "assistant_message_id": "b1"})
    await asyncio.sleep(0.02)
    for screen in (mac, phone):
        assert screen.sent[-1] == {"type": "done", "cancelled": True, "tab_id": "tab-2", "reply_id": "b1"}
    turn.release.set()
    for screen in (mac, phone):
        await screen.inbox.put(None)
    await asyncio.wait_for(asyncio.gather(*tasks), 2)
    assert turn.calls == 1 and router._not_started == []


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", ["plan_confirm", "plan_revise"])
async def test_a_plan_cancelled_while_it_waits_never_runs(chat, answer):
    from services.plan_mode_store import plan_mode_store

    router, turn, _store = chat
    mac = _AsyncFakeWS()
    task = asyncio.create_task(router.chat_websocket(mac))
    waiting = {"messages": [{"role": "user", "content": "hi"}], "tab_id": "tab-2", "model": "claude"}
    with patch.object(type(plan_mode_store), "consume", return_value=waiting):
        await mac.inbox.put(_ask())
        await asyncio.wait_for(turn.started.wait(), 2)
        await mac.inbox.put({"type": answer, "id": "p", "assistant_message_id": "b1"})
        await mac.inbox.put({"type": "cancel", "tab_id": "tab-2", "assistant_message_id": "b1"})
        await asyncio.sleep(0.03)
        assert mac.sent[-1] == {"type": "done", "cancelled": True, "tab_id": "tab-2", "reply_id": "b1"}
        turn.release.set()
        await asyncio.sleep(0.05)
        await mac.inbox.put(None)
        await asyncio.wait_for(task, 2)
    assert turn.calls == 1


@pytest.mark.asyncio
async def test_a_question_still_waiting_when_the_phone_drops_is_answered(chat):
    router, turn, store = chat
    phone = _AsyncFakeWS()
    task = asyncio.create_task(router.chat_websocket(phone))
    await phone.inbox.put(_ask())
    await asyncio.wait_for(turn.started.wait(), 2)
    await phone.inbox.put(_ask(tab="tab-2", reply_id="b1"))
    await asyncio.sleep(0.02)
    phone.client_state = WebSocketState.DISCONNECTED
    await phone.inbox.put(None)
    await asyncio.sleep(0.02)
    turn.release.set()
    await asyncio.wait_for(task, 2)
    assert turn.calls == 2
    assert {t["id"] for t in store.load()["tabs"]} == {"tab-1", "tab-2"}


@pytest.mark.asyncio
async def test_an_error_nobody_heard_reaches_the_next_screen(chat):
    import routers.chat as router

    gone, phone = _AsyncFakeWS(), _AsyncFakeWS()
    gone.send_json = AsyncMock(side_effect=RuntimeError("closed"))
    reply = router._TerminalTrackingWS(gone, tab_id="tab-1")
    await reply.send_json({"type": "error", "message": "The model is busy"})
    assert reply.terminal_sent is False
    await reply.hand_over(phone, "a1")
    assert [f["type"] for f in phone.sent] == ["rejoin", "error"] and reply.terminal_sent is True


@pytest.mark.asyncio
async def test_two_screens_that_join_during_the_ending_both_hear_it():
    import routers.chat as router

    mac, tablet, phone = _AsyncFakeWS(), _AsyncFakeWS(), _AsyncFakeWS()
    on_its_way, gate, plain_send = asyncio.Event(), asyncio.Event(), mac.send_json

    async def slow(frame):
        on_its_way.set()
        await gate.wait()
        await plain_send(frame)

    mac.send_json = slow
    reply = router._TerminalTrackingWS(mac, tab_id="tab-1")
    ending = asyncio.create_task(reply.send_json({"type": "done"}))
    await on_its_way.wait()
    await reply.hand_over(tablet, "a1")
    await reply.hand_over(phone, "a1")
    gate.set()
    await ending
    for screen in (mac, tablet, phone):
        assert [f["type"] for f in screen.sent].count("done") == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", ["plan_confirm", "plan_revise"])
async def test_the_reply_after_a_plan_can_be_stopped_by_name(chat, answer):
    from services.plan_mode_store import plan_mode_store

    router, turn, _store = chat
    mac = _AsyncFakeWS()
    task = asyncio.create_task(router.chat_websocket(mac))
    waiting = {"messages": [{"role": "user", "content": "hi"}], "tab_id": "tab-1", "model": "claude"}
    with patch.object(type(plan_mode_store), "consume", return_value=waiting):
        await mac.inbox.put({"type": answer, "id": "p", "assistant_message_id": "a9"})
        await asyncio.wait_for(turn.started.wait(), 2)
        await mac.inbox.put({"type": "cancel", "tab_id": "tab-1", "assistant_message_id": "a9"})
        await asyncio.sleep(0.03)
    assert [f["type"] for f in mac.sent][-2:] == ["cancelled", "done"]
    assert router._running_turns == {} and router._turns_by_reply == {}
    await mac.inbox.put(None)
    await asyncio.wait_for(task, 2)


@pytest.mark.asyncio
async def test_a_screen_that_joins_while_another_hears_the_ending_hears_it_too():
    import routers.chat as router

    mac, tablet, phone = _AsyncFakeWS(), _AsyncFakeWS(), _AsyncFakeWS()
    reply = router._TerminalTrackingWS(mac, tab_id="tab-1")
    await reply.hand_over(tablet, "a1")  # the Mac keeps watching
    on_its_way, gate, plain_send = asyncio.Event(), asyncio.Event(), mac.send_json

    async def slow(frame):
        on_its_way.set()
        await gate.wait()
        await plain_send(frame)

    mac.send_json = slow
    ending = asyncio.create_task(reply.send_json({"type": "done"}))
    await on_its_way.wait()
    await reply.hand_over(phone, "a1")
    gate.set()
    await ending
    for screen in (mac, tablet, phone):
        assert [f["type"] for f in screen.sent].count("done") == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("ending", [
    {"type": "done"},
    {"type": "error", "message": "The model is busy"},
    {"type": "done", "cancelled": True},
])
async def test_a_screen_whose_turn_to_join_came_late_gets_the_real_ending(ending):
    import routers.chat as router

    mac, tablet, phone = _AsyncFakeWS(), _AsyncFakeWS(), _AsyncFakeWS()
    reply = router._TerminalTrackingWS(mac, tab_id="tab-1")
    gate, plain_send = asyncio.Event(), tablet.send_json

    async def slow(frame):
        await gate.wait()
        await plain_send(frame)

    tablet.send_json = slow
    joining = [asyncio.create_task(reply.hand_over(tablet, "a1"))]
    await asyncio.sleep(0)
    finishing = asyncio.create_task(reply.send_json(dict(ending)))
    joining.append(asyncio.create_task(reply.hand_over(phone, "a1")))
    await asyncio.sleep(0)
    gate.set()
    await asyncio.gather(finishing, *joining)
    for screen in (tablet, phone):
        assert [f["type"] for f in screen.sent] == ["rejoin", ending["type"]]
        assert screen.sent[-1] == {**ending, "tab_id": "tab-1"}


@pytest.mark.asyncio
async def test_the_same_follow_up_sent_twice_is_answered_once(chat):
    router, turn, _store = chat
    turn.release.set()
    mac, phone = _AsyncFakeWS(), _AsyncFakeWS()
    tasks = []
    for n, screen in enumerate((mac, phone)):
        tasks.append(asyncio.create_task(router.chat_websocket(screen)))
        await screen.inbox.put({**_ask(reply_id=f"a{n}"), "follow_up_of": "approval-only-once"})
        await asyncio.sleep(0.03)
        await screen.inbox.put(None)
    await asyncio.wait_for(asyncio.gather(*tasks), 2)
    assert turn.calls == 1
    assert phone.sent == [{"type": "done", "cancelled": True, "tab_id": "tab-1", "reply_id": "a1"}]


@pytest.mark.asyncio
async def test_a_word_on_its_way_is_never_shown_twice():
    import routers.chat as router

    mac, phone = _AsyncFakeWS(), _AsyncFakeWS()
    gate, plain_send = asyncio.Event(), mac.send_json

    async def slow(frame):
        await gate.wait()
        await plain_send(frame)

    mac.send_json = slow
    reply = router._TerminalTrackingWS(mac, tab_id="tab-1")
    sending = asyncio.create_task(reply.send_json({"type": "token", "data": "found"}))
    await asyncio.sleep(0)
    await reply.hand_over(phone, "a1")
    gate.set()
    await sending
    await reply.send_json({"type": "done"})
    assert [f.get("data") for f in mac.sent if f["type"] == "token"] == ["found"]
    assert phone.sent[0]["data"]["text"] == "found"
    assert [f["type"] for f in phone.sent] == ["rejoin", "done"]
    assert [f["type"] for f in mac.sent] == ["token", "done"]


@pytest.mark.parametrize("copy", [
    {"content": "The real answer. And a lot more.", "cancelled": False},
    {"content": "The real answer. And a lot more."},
    {"content": "Connection error", "isError": True, "cancelled": False},
])
def test_a_real_stop_is_never_undone_by_another_device(copy):
    from services.chat_revision import _merge_single_message

    stopped = {**REAL, "cancelled": True}
    merged = _merge_single_message(stopped, {"id": "a1", "role": "assistant", **copy})
    assert merged["cancelled"] is True and merged["content"] == REAL["content"]
    assert not merged.get("isError")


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


PLAN = {"messages": [{"role": "user", "content": "Build it"}], "tab_id": "tab-1", "model": "claude"}


def _plan(answer="plan_confirm", name="p1"):
    return {"type": answer, "id": "plan", "assistant_message_id": name}


def _plans():
    from services.plan_mode_store import plan_mode_store

    return patch.object(type(plan_mode_store), "consume", return_value=PLAN)


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", ["plan_confirm", "plan_revise"])
async def test_an_approved_plan_can_be_stopped_after_the_phone_reconnects(chat, answer):
    """Approve, start, drop, reconnect, Stop. It used to say stopped and carry on."""
    router, turn, store = chat
    phone, back = _AsyncFakeWS(), _AsyncFakeWS()
    with _plans():
        first = asyncio.create_task(router.chat_websocket(phone))
        await phone.inbox.put(_plan(answer))
        await asyncio.wait_for(turn.started.wait(), 2)
        await phone.inbox.put(None)
        await asyncio.sleep(0.02)
        second = asyncio.create_task(router.chat_websocket(back))
        await back.inbox.put({"type": "rejoin", "tab_id": "tab-1", "assistant_message_id": "p1"})
        await asyncio.sleep(0.02)
        assert back.sent[0]["data"] == {"running": True, "live": True, "message_id": "p1", "text": "Part 1. "}
        await back.inbox.put({"type": "cancel", "tab_id": "tab-1", "assistant_message_id": "p1"})
        await asyncio.wait_for(first, 2)
    assert [f["type"] for f in back.sent][-2:] == ["cancelled", "done"]
    assert router._running_turns == {}
    turn.release.set()
    await asyncio.sleep(0.02)
    saved = _saved(store)[0]
    assert saved["id"] == "p1" and saved["content"] == "Part 1. " and saved["cancelled"] is True
    await back.inbox.put(None)
    await second


@pytest.mark.asyncio
async def test_a_plan_that_finishes_with_nobody_connected_is_saved(chat):
    router, turn, store = chat
    phone = _AsyncFakeWS()
    with _plans():
        task = asyncio.create_task(router.chat_websocket(phone))
        await phone.inbox.put(_ask(tab="tab-2", reply_id="a1"))
        await asyncio.wait_for(turn.started.wait(), 2)
        await phone.inbox.put(_plan())  # waits behind the other chat
        await asyncio.sleep(0.02)
        phone.client_state = WebSocketState.DISCONNECTED
        phone.send_json = AsyncMock(side_effect=RuntimeError("closed"))
        await phone.inbox.put(None)
        await asyncio.sleep(0.02)
        turn.release.set()
        await asyncio.wait_for(task, 2)
    saved = {t["id"]: t["messages"][-1] for t in store.load()["tabs"]}
    assert saved["tab-1"]["id"] == "p1" and saved["tab-1"]["content"] == "Part 1. Part 2."


@pytest.mark.asyncio
@pytest.mark.parametrize("from_phone", [False, True])
@pytest.mark.parametrize("works", [True, False])
async def test_stop_during_an_email_ends_the_reply_and_says_what_happened(chat, from_phone, works):
    """The email is seen through. The assistant used to carry on to its next step after it."""
    import threading

    from services import tool_approvals, tool_executor

    router, _turn, store = chat
    sending, let_go = threading.Event(), threading.Event()
    google = MagicMock()

    def send():
        sending.set()
        let_go.wait(5)
        if not works:
            raise ConnectionRefusedError("refused")

    google.users().messages().send().execute.side_effect = send
    email = {"to": "sam@example.com", "subject": "Hi", "body": "Hello"}
    approval = tool_approvals.request_approval("send_email", email)
    tool_approvals.approve(approval)

    async def model(provider, messages, websocket, *args, **kwargs):
        with tool_executor.tool_turn_context(websocket=websocket, tab_id="tab-1", provider="claude"):
            result = await tool_executor.execute_tool("send_email", {**email, "approval_id": approval})
            await websocket.send_json({"type": "token", "data": f"NEXT STEP {result}"})
        await websocket.send_json({"type": "done"})
        return "NEXT STEP"

    mac, phone = _AsyncFakeWS(), _AsyncFakeWS()
    with patch.object(router, "call_model", new=model), patch(
        "services.google_auth.is_authenticated", return_value=True
    ), patch("services.google_auth.get_email", return_value="me@example.com"), patch(
        "services.gmail_reply.has_send_scope", return_value=True
    ), patch("services.gmail_reply._build_gmail_service", return_value=google):
        tasks = [asyncio.create_task(router.chat_websocket(s)) for s in (mac, phone)]
        await mac.inbox.put(_ask())
        await asyncio.to_thread(sending.wait, 5)
        stopper = phone if from_phone else mac
        await stopper.inbox.put({"type": "cancel", "tab_id": "tab-1", "assistant_message_id": "a1"})
        await asyncio.sleep(0.03)
        let_go.set()
        await asyncio.sleep(0.1)
        assert [f["type"] for f in stopper.sent][-2:] == ["cancelled", "done"]
        for screen in (mac, phone):
            await screen.inbox.put(None)
        await asyncio.wait_for(asyncio.gather(*tasks), 2)
    reply = _saved(store)[0]
    assert "NEXT STEP" not in reply["content"] and reply["cancelled"] is True
    assert f"The email to sam@example.com was {'sent before you stopped' if works else 'not sent'}." in reply["content"]


@pytest.mark.asyncio
async def test_a_reply_that_is_already_stopping_is_not_offered_again(chat):
    router, turn, _store = chat
    screen = _AsyncFakeWS()
    stopping = router._RunningTurn(tab_id="tab-1", message_id="a1", ws=None, task=asyncio.create_task(asyncio.sleep(5)), can_rejoin=True)
    stopping.stop_requested = True
    with patch.dict(router._running_turns, {"tab-1": stopping}):
        await router._stop_reply(screen, "tab-1", "a2")
    stopping.task.cancel()
    assert screen.sent[-1] == {"type": "done", "cancelled": True, "tab_id": "tab-1", "reply_id": "a2"}


@pytest.mark.asyncio
async def test_a_plan_nobody_saw_is_shown_to_the_screen_that_comes_back(chat):
    from services.plan_mode_store import plan_mode_store

    router, _turn, _store = chat
    gone, back = _AsyncFakeWS(), _AsyncFakeWS()
    plan_mode_store.store("p9", [], "tab-9", "claude", plan="The better plan")
    reply = router._TerminalTrackingWS(gone, tab_id="tab-9", reply_id="r9")
    reply.client_gone = True
    await reply.send_json({"type": "plan_banner", "data": {"id": "p9", "plan": "The better plan"}})
    await router._rejoin_turn(back, "tab-9", "another-reply")
    assert back.sent[-1]["data"] == {"running": False}
    await router._rejoin_turn(back, "tab-9", "r9")
    assert back.sent[-1]["data"] == {"running": False, "plan": {"id": "p9", "plan": "The better plan"}}
    plan_mode_store.consume("p9")  # answered
    await router._rejoin_turn(back, "tab-9", "r9")
    assert back.sent[-1]["data"] == {"running": False}


@pytest.mark.asyncio
async def test_a_plan_is_answered_in_its_own_chat_whichever_one_is_open(chat):
    from services.plan_mode_store import plan_mode_store

    router, _turn, _store = chat
    screen = _AsyncFakeWS()
    task = asyncio.create_task(router.chat_websocket(screen))
    plan_mode_store.store("p8", [{"role": "user", "content": "hi"}], "tab-a", "claude", plan="x")
    await screen.inbox.put({"type": "plan_cancel", "id": "p8", "tab_id": "tab-b", "assistant_message_id": "r8"})
    await asyncio.sleep(0.03)
    assert [f["type"] for f in screen.sent[-2:]] == ["token", "done"]
    assert {(f["tab_id"], f["reply_id"]) for f in screen.sent[-2:]} == {("tab-a", "r8")}
    await screen.inbox.put(None)
    await asyncio.wait_for(task, 2)


@pytest.mark.asyncio
@pytest.mark.parametrize("comment", ["Skip step two.", ""])
async def test_plan_revise_keeps_plan_mode_with_real_call_model(tmp_path, monkeypatch, comment):
    import routers.chat as router
    from services import chat_place, chat_revision
    from services.chat_history_store import ChatHistoryStore
    from services.plan_mode_store import plan_mode_store

    store = ChatHistoryStore(tmp_path / "chat_history.json")
    captured: dict = {}
    agent_called = False

    async def fake_stream_anthropic(messages, websocket, **kwargs):
        captured["messages"] = list(messages)
        captured["kwargs"] = dict(kwargs)
        captured["tab"] = chat_place.current_tab.get()
        captured["chat_snapshot"] = chat_revision.current_chat.get()
        await websocket.send_json({"type": "token", "data": "<plan>Revised step 1</plan>"})
        return "<plan>Revised step 1</plan>"

    async def fake_agent_anthropic(*args, **kwargs):
        nonlocal agent_called
        agent_called = True
        return "should not run"

    monkeypatch.setattr(router, "chat_history_store", store)
    monkeypatch.setattr(router.chat_service, "stream_anthropic", fake_stream_anthropic)
    monkeypatch.setattr(router.chat_service, "agent_anthropic", fake_agent_anthropic)
    monkeypatch.setattr(router, "remote_tools_allowed", lambda: True)
    monkeypatch.delenv("YOUROS_MOCK_LLM", raising=False)

    plan_mode_store.store(
        "p-rev",
        [{"role": "user", "content": "Refactor the settings panel"}],
        "tab-plan",
        "claude",
        plan="1. Read file\n2. Edit file\n3. Run tests",
    )

    before_tab = chat_place.current_tab.get()
    before_chat = chat_revision.current_chat.get()

    screen = _AsyncFakeWS()
    task = asyncio.create_task(router.chat_websocket(screen))
    await screen.inbox.put({
        "type": "plan_revise",
        "id": "p-rev",
        "tab_id": "tab-plan",
        "assistant_message_id": "r-rev",
        "comment": comment,
    })
    await asyncio.sleep(0.05)
    await screen.inbox.put(None)
    await asyncio.wait_for(task, 2)

    assert agent_called is False
    assert captured["kwargs"].get("disable_tools") is True
    assert captured["tab"] == "tab-plan"
    assert isinstance(captured["chat_snapshot"], list) and len(captured["chat_snapshot"]) == 3
    assert any(
        m.get("role") == "assistant" and "1. Read file" in m.get("content", "")
        for m in captured["messages"]
    )
    expected_user = comment or "Please revise the plan."
    assert expected_user in captured["messages"][-1]["content"]
    banner = next((f for f in screen.sent if f.get("type") == "plan_banner"), None)
    assert banner is not None and banner["data"]["plan"] == "Revised step 1"
    assert chat_place.current_tab.get() == before_tab
    assert chat_revision.current_chat.get() == before_chat


@pytest.mark.asyncio
async def test_plan_approve_includes_proposed_plan_and_resets_context(tmp_path, monkeypatch):
    import routers.chat as router
    from services import chat_place, chat_revision
    from services.chat_history_store import ChatHistoryStore
    from services.plan_mode_store import plan_mode_store

    store = ChatHistoryStore(tmp_path / "chat_history.json")
    captured: dict = {}

    async def fake_call_model(provider, messages, websocket, **kwargs):
        captured["provider"] = provider
        captured["messages"] = list(messages)
        captured["kwargs"] = dict(kwargs)
        captured["tab"] = chat_place.current_tab.get()
        captured["chat_snapshot"] = chat_revision.current_chat.get()
        await websocket.send_json({"type": "token", "data": "Done executing."})
        await websocket.send_json({"type": "done"})
        return "Done executing."

    monkeypatch.setattr(router, "chat_history_store", store)
    monkeypatch.setattr(router, "call_model", fake_call_model)
    plan_mode_store.store(
        "p-ok",
        [{"role": "user", "content": "Build the widget"}],
        "tab-ok",
        "claude",
        plan="Step A: create widget\nStep B: wire tests",
    )

    before_tab = chat_place.current_tab.get()
    before_chat = chat_revision.current_chat.get()

    screen = _AsyncFakeWS()
    task = asyncio.create_task(router.chat_websocket(screen))
    await screen.inbox.put({
        "type": "plan_confirm",
        "id": "p-ok",
        "tab_id": "tab-ok",
        "assistant_message_id": "r-ok",
    })
    await asyncio.sleep(0.05)
    await screen.inbox.put(None)
    await asyncio.wait_for(task, 2)

    assert captured["kwargs"].get("plan_mode") is False
    assert captured["kwargs"].get("use_tools") is True
    assert captured["tab"] == "tab-ok"
    assert [m["role"] for m in captured["messages"]] == ["user", "assistant", "user"]
    assert "Step A: create widget" in captured["messages"][1]["content"]
    assert captured["messages"][2]["content"] == "Plan approved. Please proceed."
    assert chat_place.current_tab.get() == before_tab
    assert chat_revision.current_chat.get() == before_chat


@pytest.mark.asyncio
async def test_rejoin_echoes_reply_id_across_all_four_paths(chat):
    router, turn, _store = chat
    screen = _AsyncFakeWS()

    # 1. Done / not running
    await router._rejoin_turn(screen, "tab-1", "r-done")
    assert screen.sent[-1]["reply_id"] == "r-done"
    assert screen.sent[-1]["data"] == {"running": False}

    # 2. Live running turn (hand_over) and 3. Non-live running turn (different message_id)
    mac = _AsyncFakeWS()
    first = asyncio.create_task(router.chat_websocket(mac))
    await mac.inbox.put(_ask(tab="tab-1", reply_id="r-live"))
    await asyncio.wait_for(turn.started.wait(), 2)

    # Queue a second turn so path 4 (not started) is also exercised
    await mac.inbox.put(_ask(tab="tab-2", reply_id="r-queued"))
    await asyncio.sleep(0.02)

    await router._rejoin_turn(screen, "tab-2", "r-queued")
    assert screen.sent[-1]["reply_id"] == "r-queued"
    assert screen.sent[-1]["data"] == {"running": True, "live": False}

    await router._rejoin_turn(screen, "tab-1", "r-live-2")
    assert screen.sent[-1]["reply_id"] == "r-live-2"
    assert screen.sent[-1]["data"] == {"running": True, "live": False, "message_id": "r-live"}

    await router._rejoin_turn(screen, "tab-1", "r-live")
    assert screen.sent[-1]["reply_id"] == "r-live"
    assert screen.sent[-1]["data"]["live"] is True

    turn.release.set()
    await mac.inbox.put(None)
    await asyncio.wait_for(first, 2)


@pytest.mark.asyncio
async def test_cancelling_group_broadcast_and_multi_ai_never_emits_bare_done(monkeypatch):
    from services import chat_providers

    started = asyncio.Event()
    never = asyncio.Event()

    async def slow_stream(messages, ws, **kwargs):
        started.set()
        await never.wait()
        return ""

    monkeypatch.setattr(chat_providers.chat_service, "stream_anthropic", slow_stream)
    monkeypatch.setattr(chat_providers.chat_service, "stream_gemini", slow_stream)
    monkeypatch.setattr(chat_providers, "remote_tools_allowed", lambda: True)
    monkeypatch.delenv("YOUROS_MOCK_LLM", raising=False)

    # 1. stream_group_broadcast
    ws1 = _AsyncFakeWS()
    task1 = asyncio.create_task(chat_providers.stream_group_broadcast(
        websocket=ws1,
        models=["claude", "gemini"],
        messages=[{"role": "user", "content": "hi"}],
    ))
    await asyncio.wait_for(started.wait(), 2)
    task1.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task1
    assert not any(f.get("type") == "done" and not f.get("cancelled") for f in ws1.sent)

    # 2. stream_multi_ai_conversation
    started.clear()

    async def slow_multi_turn(**kwargs):
        started.set()
        await never.wait()
        return ""

    monkeypatch.setattr(chat_providers, "_run_multi_ai_turn", slow_multi_turn)
    ws2 = _AsyncFakeWS()
    task2 = asyncio.create_task(chat_providers.stream_multi_ai_conversation(
        websocket=ws2,
        models=["claude", "gemini"],
        user_message="discuss",
    ))
    await asyncio.wait_for(started.wait(), 2)
    task2.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task2
    assert not any(f.get("type") == "done" and not f.get("cancelled") for f in ws2.sent)


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["plan_confirm", "plan_revise"])
@pytest.mark.parametrize("explicit_model", [True, False])
async def test_plan_preserves_saved_model_and_uses_live_pathway_across_settings_changes(
    tmp_path, monkeypatch, action, explicit_model
):
    import routers.chat as router
    from services.chat_history_store import ChatHistoryStore

    store = ChatHistoryStore(tmp_path / "chat_history.json")
    captured: list[dict] = []

    async def fake_stream_anthropic(messages, websocket, **kwargs):
        captured.append({"stage": "propose", "kwargs": dict(kwargs)})
        await websocket.send_json({"type": "token", "data": "<plan>Step 1: check config</plan>"})
        return "<plan>Step 1: check config</plan>"

    monkeypatch.setattr(router, "chat_history_store", store)
    monkeypatch.setattr(router.chat_service, "stream_anthropic", fake_stream_anthropic)
    monkeypatch.setattr(router, "remote_tools_allowed", lambda: True)
    monkeypatch.delenv("YOUROS_MOCK_LLM", raising=False)
    monkeypatch.setattr(router, "_resolve_ws_model_id", lambda raw, provider: "claude-opus-4-6")

    # 1. Propose a plan with either an explicit model_id or the default model (None)
    #    while paid api_key is active.
    propose_ws = _AsyncFakeWS()
    await router.call_model(
        "claude",
        [{"role": "user", "content": "Refactor the authentication service to support refresh tokens"}],
        propose_ws,
        tab_id="tab-saved",
        plan_mode=True,
        model_id="claude-opus-4-6" if explicit_model else None,
        claude_tier="opus",
        claude_pathway="api_key",
        gemini_pathway="api_key",
    )
    banner = next(f for f in propose_ws.sent if f.get("type") == "plan_banner")
    plan_id = banner["data"]["id"]

    # 2. Change global default model and switch from paid api_key to subscription pathways
    #    before Approve / Revise.
    monkeypatch.setattr(router, "_resolve_ws_model_id", lambda raw, provider: "claude-sonnet-4-6")
    monkeypatch.setattr(router, "_resolve_ws_claude_pathway", lambda raw: "claude_plan")
    monkeypatch.setattr(router, "_resolve_ws_gemini_pathway", lambda raw: "gemini_cli")

    answered: dict = {}

    async def fake_call_model(provider, messages, websocket, **kwargs):
        answered["provider"] = provider
        answered["kwargs"] = dict(kwargs)
        await websocket.send_json({"type": "token", "data": "OK"})
        await websocket.send_json({"type": "done"})
        return "OK"

    monkeypatch.setattr(router, "call_model", fake_call_model)

    screen = _AsyncFakeWS()
    task = asyncio.create_task(router.chat_websocket(screen))
    payload = {
        "type": action,
        "id": plan_id,
        "tab_id": "tab-saved",
        "assistant_message_id": "r-saved",
    }
    if action == "plan_revise":
        payload["comment"] = "Keep it shorter"
    await screen.inbox.put(payload)
    await asyncio.sleep(0.05)
    await screen.inbox.put(None)
    await asyncio.wait_for(task, 2)

    assert answered["provider"] == "claude"
    assert answered["kwargs"]["model_id"] == "claude-opus-4-6"
    assert answered["kwargs"]["claude_tier"] == "opus"
    assert answered["kwargs"]["claude_pathway"] == "claude_plan"
    assert answered["kwargs"]["gemini_pathway"] == "gemini_cli"


@pytest.mark.asyncio
async def test_rejoin_finds_running_reply_by_reply_id_when_tab_id_changed(chat):
    router, turn, store = chat
    first, back, second = await _drop_mid_reply(router, turn)

    # Group bubble suffix also resolves by reply_id under a re-keyed tab_id.
    probe = _AsyncFakeWS()
    await router._rejoin_turn(probe, "tab-rekeyed", "a1-2")
    assert probe.sent[-1] == {
        "type": "rejoin",
        "tab_id": "tab-rekeyed",
        "reply_id": "a1-2",
        "data": {"running": True, "live": False, "message_id": "a1"},
    }

    # Exact reply_id hands over live and echoes the requested re-keyed tab_id.
    await back.inbox.put({"type": "rejoin", "tab_id": "tab-rekeyed", "assistant_message_id": "a1"})
    await asyncio.sleep(0.02)
    assert back.sent[0] == {
        "type": "rejoin",
        "tab_id": "tab-rekeyed",
        "reply_id": "a1",
        "data": {"running": True, "live": True, "message_id": "a1", "text": "Part 1. "},
    }
    turn.release.set()
    await asyncio.wait_for(first, 2)
    assert [f["type"] for f in back.sent[1:]][:2] == ["token", "done"]
    assert back.sent[1]["data"] == "Part 2."
    assert _saved(store)[0]["content"] == "Part 1. Part 2."
    await back.inbox.put(None)
    await second


@pytest.mark.asyncio
@pytest.mark.parametrize("same_socket", [True, False])
@pytest.mark.parametrize("cancel_reply_id", ["a1", "a1-2"])
async def test_stop_cancels_running_reply_by_reply_id_when_tab_id_changed(
    chat, same_socket, cancel_reply_id
):
    router, turn, store = chat
    mac = _AsyncFakeWS()
    first = asyncio.create_task(router.chat_websocket(mac))
    await mac.inbox.put(_ask(tab="tab-old", reply_id="a1"))
    await asyncio.wait_for(turn.started.wait(), 2)

    if same_socket:
        stopper = mac
        await mac.inbox.put({
            "type": "cancel",
            "tab_id": "tab-rekeyed",
            "assistant_message_id": cancel_reply_id,
        })
        await asyncio.sleep(0.05)
        await mac.inbox.put(None)
        await asyncio.wait_for(first, 2)
    else:
        phone = _AsyncFakeWS()
        stopper = phone
        second = asyncio.create_task(router.chat_websocket(phone))
        await phone.inbox.put({
            "type": "cancel",
            "tab_id": "tab-rekeyed",
            "assistant_message_id": cancel_reply_id,
        })
        await asyncio.sleep(0.05)
        for screen in (mac, phone):
            await screen.inbox.put(None)
        await asyncio.wait_for(asyncio.gather(first, second), 2)

    assert [f["type"] for f in stopper.sent][-2:] == ["cancelled", "done"]
    assert router._running_turns == {} and router._turns_by_reply == {}
    saved = _saved(store)[0]
    assert saved["content"] == "Part 1. " and saved["cancelled"] is True


@pytest.mark.asyncio
async def test_multi_ai_turn_tags_tokens_with_model_and_message_id():
    import routers.chat as router
    from services.chat_providers import _MultiAiTurnWebSocket

    # 1. _MultiAiTurnWebSocket tags tokens with model without exposing sequential errors.
    inner = _AsyncFakeWS()
    proxy = _MultiAiTurnWebSocket(inner, model="claude")
    await proxy.send_json({"type": "token", "data": "hello "})
    await proxy.send_json({"type": "token", "data": "world", "model": "gemini"})
    await proxy.send_json({"type": "error", "data": "transient"})
    await proxy.send_json({"type": "done"})
    assert inner.sent == [
        {"type": "token", "data": "hello ", "model": "claude"},
        {"type": "token", "data": "world", "model": "gemini"},
    ]

    # 2. _TerminalTrackingWS attaches message_id for sequential and parallel multi-AI bubbles.
    out = _AsyncFakeWS()
    tracked = router._TerminalTrackingWS(out, tab_id="tab-multi", reply_id="a1")
    await tracked.send_json({"type": "multi_ai_turn_start", "data": {"model": "claude", "round": 1}})
    await tracked.send_json({"type": "token", "data": "Hi from Claude", "model": "claude"})
    await tracked.send_json({"type": "multi_ai_turn_start", "data": {"model": "gemini", "round": 1}})
    await tracked.send_json({"type": "token", "data": "Hi from Gemini", "model": "gemini"})
    # Parallel broadcast interleaving: Claude token after Gemini bubble opened still routes to a1.
    await tracked.send_json({"type": "token", "data": " more Claude", "model": "claude"})

    tokens = [f for f in out.sent if f.get("type") == "token"]
    assert [(t["model"], t["message_id"]) for t in tokens] == [
        ("claude", "a1"),
        ("gemini", "a1-2"),
        ("claude", "a1"),
    ]

    # 3. Single-agent replies (no multi_ai_turn_start) do not inject message_id on tokens.
    single_out = _AsyncFakeWS()
    single = router._TerminalTrackingWS(single_out, tab_id="tab-1", reply_id="s1")
    await single.send_json({"type": "token", "data": "solo"})
    assert "message_id" not in single_out.sent[0]


def test_clear_history_tombstones_all_tabs_so_stale_device_cannot_resurrect(tmp_path):
    from services.chat_history_store import ChatHistoryStore

    store = ChatHistoryStore(tmp_path / "chat_history.json")
    store.save({
        "tabs": [
            {"id": "tab-a", "name": "A", "messages": [{"id": "m1", "role": "user", "content": "hi"}]},
            {"id": "tab-b", "name": "B", "messages": [{"id": "m2", "role": "user", "content": "yo"}]},
        ],
        "active_tab_id": "tab-a",
        "deleted_tab_ids": {"tab-old": "2026-12-01T00:00:00Z"},
    })

    cleared = store.clear()
    assert cleared["tabs"] == []
    assert cleared["active_tab_id"] == ""
    assert "tab-a" in cleared["deleted_tab_ids"]
    assert "tab-b" in cleared["deleted_tab_ids"]
    assert "tab-old" in cleared["deleted_tab_ids"]

    # A stale device pushing its pre-clear tabs must not resurrect them.
    after_stale = store.save({
        "tabs": [
            {"id": "tab-a", "name": "A", "messages": [{"id": "m1", "role": "user", "content": "hi"}]},
            {"id": "tab-b", "name": "B", "messages": [{"id": "m2", "role": "user", "content": "yo"}]},
        ],
        "active_tab_id": "tab-a",
    })
    assert after_stale["tabs"] == []
    assert after_stale["active_tab_id"] == ""


@pytest.mark.asyncio
async def test_delete_chat_history_cancels_running_turn_and_prevents_writeback(chat):
    router, turn, store = chat
    store.save({
        "tabs": [{"id": "tab-1", "name": "First", "messages": [{"id": "u-a1", "role": "user", "content": "hi"}]}],
        "active_tab_id": "tab-1",
    })
    phone = _AsyncFakeWS()
    ws_task = asyncio.create_task(router.chat_websocket(phone))
    await phone.inbox.put(_ask(tab="tab-1", reply_id="a1"))
    await asyncio.wait_for(turn.started.wait(), 2)
    assert "tab-1" in router._running_turns

    result = await router.clear_chat_history()
    assert result == {"result": "cleared"}
    assert router._running_turns == {}
    assert router._turns_by_reply == {}

    await phone.inbox.put(None)
    await asyncio.wait_for(ws_task, 2)

    loaded = store.load()
    assert loaded["tabs"] == []
    assert "tab-1" in loaded["deleted_tab_ids"]


@pytest.mark.asyncio
async def test_rejoin_with_rescued_tab_id_saves_completed_reply_to_rescued_tab(chat):
    router, turn, store = chat
    store.save({
        "tabs": [{"id": "tab-1", "name": "First", "messages": [{"id": "u-a1", "role": "user", "content": "hi"}]}],
        "active_tab_id": "tab-1",
    })
    first, back, second = await _drop_mid_reply(router, turn)

    # Another device deletes tab-1 while the reply is still streaming.
    store.delete_tab_tombstone("tab-1")
    assert "tab-1" in store.load()["deleted_tab_ids"]

    # Phone rescues the live chat onto a fresh tab id and rejoins by reply_id.
    await back.inbox.put({"type": "rejoin", "tab_id": "tab-rescued", "assistant_message_id": "a1"})
    await asyncio.sleep(0.02)
    assert back.sent[0]["tab_id"] == "tab-rescued"

    turn.release.set()
    await asyncio.wait_for(first, 2)
    await back.inbox.put(None)
    await second

    loaded = store.load()
    assert "tab-1" in loaded["deleted_tab_ids"]
    rescued_tabs = [t for t in loaded["tabs"] if t["id"] == "tab-rescued"]
    assert len(rescued_tabs) == 1
    assistant_msgs = [m for m in rescued_tabs[0]["messages"] if m["role"] == "assistant"]
    assert len(assistant_msgs) == 1
    assert assistant_msgs[0]["content"] == "Part 1. Part 2."


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["plan_confirm", "plan_revise"])
async def test_plan_preserves_builtin_default_none_model_across_settings_changes(
    tmp_path, monkeypatch, action
):
    import routers.chat as router
    from services.chat_history_store import ChatHistoryStore
    from services.plan_mode_store import plan_mode_store

    store = ChatHistoryStore(tmp_path / "chat_history.json")

    async def fake_stream_anthropic(messages, websocket, **kwargs):
        await websocket.send_json({"type": "token", "data": "<plan>Step 1: ship it</plan>"})
        return "<plan>Step 1: ship it</plan>"

    monkeypatch.setattr(router, "chat_history_store", store)
    monkeypatch.setattr(router.chat_service, "stream_anthropic", fake_stream_anthropic)
    monkeypatch.setattr(router, "remote_tools_allowed", lambda: True)
    monkeypatch.delenv("YOUROS_MOCK_LLM", raising=False)
    # Built-in provider default: _resolve_ws_model_id returns None.
    monkeypatch.setattr(router, "_resolve_ws_model_id", lambda raw, provider: None)

    propose_ws = _AsyncFakeWS()
    await router.call_model(
        "claude",
        [{"role": "user", "content": "Implement token refresh for the auth service"}],
        propose_ws,
        tab_id="tab-builtin",
        plan_mode=True,
        model_id=None,
    )
    banner = next(f for f in propose_ws.sent if f.get("type") == "plan_banner")
    plan_id = banner["data"]["id"]
    stored = plan_mode_store._plans[plan_id]
    assert "model_id" in stored
    assert stored["model_id"] is None

    # User configures a specific model in Settings before clicking Approve / Revise.
    monkeypatch.setattr(router, "_resolve_ws_model_id", lambda raw, provider: "claude-sonnet-4-6")

    answered: dict = {}

    async def fake_call_model(provider, messages, websocket, **kwargs):
        answered["provider"] = provider
        answered["kwargs"] = dict(kwargs)
        await websocket.send_json({"type": "token", "data": "Done."})
        await websocket.send_json({"type": "done"})
        return "Done."

    monkeypatch.setattr(router, "call_model", fake_call_model)

    screen = _AsyncFakeWS()
    task = asyncio.create_task(router.chat_websocket(screen))
    payload = {
        "type": action,
        "id": plan_id,
        "tab_id": "tab-builtin",
        "assistant_message_id": "r-builtin",
    }
    if action == "plan_revise":
        payload["comment"] = "Make it tighter"
    await screen.inbox.put(payload)
    await asyncio.sleep(0.05)
    await screen.inbox.put(None)
    await asyncio.wait_for(task, 2)

    assert answered["provider"] == "claude"
    assert answered["kwargs"].get("model_id") is None


def test_chat_history_clear_records_and_preserves_cleared_at(tmp_path):
    from services.chat_history_store import ChatHistoryStore

    store = ChatHistoryStore(tmp_path / "chat_history.json")
    assert "cleared_at" not in store.load()

    store.save({
        "tabs": [{"id": "tab-old", "name": "Old", "messages": [{"id": "u1", "role": "user", "content": "hi"}]}],
        "active_tab_id": "tab-old",
    })
    cleared = store.clear()
    cleared_at = cleared.get("cleared_at")
    assert isinstance(cleared_at, str) and cleared_at

    loaded = store.load()
    assert loaded.get("cleared_at") == cleared_at
    assert loaded["tabs"] == []
    assert "tab-old" in loaded["deleted_tab_ids"]

    # Subsequent saves and server turns preserve cleared_at for other devices syncing later.
    saved = store.save({
        "tabs": [{"id": "tab-new", "name": "New", "messages": [{"id": "u2", "role": "user", "content": "fresh"}]}],
        "active_tab_id": "tab-new",
    })
    assert saved.get("cleared_at") == cleared_at

    appended = store.append_server_turn(
        "tab-new",
        {"id": "u2", "role": "user", "content": "fresh"},
        {"id": "a2", "role": "assistant", "content": "hello"},
    )
    assert appended.get("cleared_at") == cleared_at

    # Fresh store instance reading from disk still sees cleared_at.
    reloaded = ChatHistoryStore(tmp_path / "chat_history.json").load()
    assert reloaded.get("cleared_at") == cleared_at


@pytest.mark.asyncio
async def test_clear_chat_history_clears_pending_plans(chat):
    from services.plan_mode_store import plan_mode_store

    router, _turn, _store = chat
    plan_mode_store.store(
        "plan-old",
        [{"role": "user", "content": "Refactor the auth layer"}],
        "tab-1",
        "claude",
        plan="Step 1: rewrite auth",
    )
    plan_mode_store.came_with("plan-old", "reply-old")
    assert plan_mode_store.waiting_from("reply-old") == {"id": "plan-old", "plan": "Step 1: rewrite auth"}

    result = await router.clear_chat_history()
    assert result == {"result": "cleared"}
    assert plan_mode_store.waiting_from("reply-old") is None
    assert plan_mode_store.consume("plan-old") is None


@pytest.mark.asyncio
async def test_same_socket_rejoin_updates_save_tab_id_mid_stream_without_disrupting_stream(chat):
    router, turn, store = chat
    store.save({
        "tabs": [{"id": "tab-1", "name": "First", "messages": [{"id": "u-a1", "role": "user", "content": "hi"}]}],
        "active_tab_id": "tab-1",
    })
    phone = _AsyncFakeWS()
    ws_task = asyncio.create_task(router.chat_websocket(phone))
    await phone.inbox.put(_ask(tab="tab-1", reply_id="a1"))
    await asyncio.wait_for(turn.started.wait(), 2)

    # Another device deletes tab-1 while the reply is streaming on this live socket.
    store.delete_tab_tombstone("tab-1")
    sent_count_before = len(phone.sent)

    # Same live socket rescues the tab onto a fresh id and notifies the server via rejoin.
    await phone.inbox.put({"type": "rejoin", "tab_id": "tab-rescued", "assistant_message_id": "a1"})
    await asyncio.sleep(0.03)

    # save_tab_id updated immediately without emitting a disruptive rejoin frame.
    assert router._running_turns["tab-1"].save_tab_id == "tab-rescued"
    assert len(phone.sent) == sent_count_before
    assert not any(f.get("type") == "rejoin" for f in phone.sent)

    # Even if the socket disconnects before the turn finishes, the reply saves under tab-rescued.
    await phone.inbox.put(None)
    await asyncio.sleep(0.02)
    turn.release.set()
    await asyncio.wait_for(ws_task, 2)

    loaded = store.load()
    assert "tab-1" in loaded["deleted_tab_ids"]
    rescued_tabs = [t for t in loaded["tabs"] if t["id"] == "tab-rescued"]
    assert len(rescued_tabs) == 1
    assistant_msgs = [m for m in rescued_tabs[0]["messages"] if m["role"] == "assistant"]
    assert len(assistant_msgs) == 1
    assert assistant_msgs[0]["content"] == "Part 1. Part 2."


@pytest.mark.asyncio
async def test_duplicate_assistant_message_id_rejoins_while_running_and_acks_done_after_completion(chat):
    router, turn, store = chat
    first_ws = _AsyncFakeWS()
    first_task = asyncio.create_task(router.chat_websocket(first_ws))
    await first_ws.inbox.put(_ask(tab="tab-1", reply_id="dup-1", text="run once"))
    await asyncio.wait_for(turn.started.wait(), 2)
    assert turn.calls == 1

    # Duplicate send on a second socket while the first turn is still running:
    # must rejoin the live turn instead of invoking the provider a second time.
    second_ws = _AsyncFakeWS()
    second_task = asyncio.create_task(router.chat_websocket(second_ws))
    await second_ws.inbox.put(_ask(tab="tab-1", reply_id="dup-1", text="run once"))
    await asyncio.sleep(0.03)
    assert turn.calls == 1
    assert second_ws.sent[0]["type"] == "rejoin"
    assert second_ws.sent[0]["data"]["running"] is True
    assert second_ws.sent[0]["data"]["live"] is True
    assert second_ws.sent[0]["data"]["text"] == "Part 1. "

    # Let the single turn finish; both sockets receive the remaining tokens and done.
    turn.release.set()
    await asyncio.sleep(0.05)
    assert turn.calls == 1
    assert any(f["type"] == "token" and f["data"] == "Part 2." for f in second_ws.sent)
    assert any(f["type"] == "done" for f in second_ws.sent)

    # Duplicate send AFTER completion: must ack done immediately and never invoke the provider again.
    third_ws = _AsyncFakeWS()
    third_task = asyncio.create_task(router.chat_websocket(third_ws))
    await third_ws.inbox.put(_ask(tab="tab-1", reply_id="dup-1", text="run once"))
    await third_ws.inbox.put(None)
    await asyncio.wait_for(third_task, 2)
    assert turn.calls == 1
    assert third_ws.sent == [{"type": "done", "tab_id": "tab-1", "reply_id": "dup-1"}]

    for ws in (first_ws, second_ws):
        await ws.inbox.put(None)
    await asyncio.wait_for(asyncio.gather(first_task, second_task), 2)
    assert len(_saved(store)) == 1
    assert _saved(store)[0]["content"] == "Part 1. Part 2."

    # Clear history clears the seen reply id table as well.
    await router.clear_chat_history()
    assert len(router._SEEN_REPLY_IDS) == 0


@pytest.mark.asyncio
async def test_broadcast_turn_rejoin_returns_bubbles_snapshot_and_streams_live(chat, monkeypatch):
    """A reconnecting socket can rejoin a live All-mode broadcast and keep streaming all 3 columns."""
    router, _turn, store = chat
    started, release = asyncio.Event(), asyncio.Event()

    async def group(*, websocket, models, **_):
        for model in models:
            await websocket.send_json({"type": "multi_ai_turn_start", "data": {"model": model, "round": 1}})
        for model in models:
            await websocket.send_json({"type": "token", "data": f"{model} part 1. ", "model": model})
        started.set()
        await release.wait()
        for model in models:
            await websocket.send_json({"type": "token", "data": f"{model} part 2.", "model": model})
        await websocket.send_json({"type": "done"})

    monkeypatch.setattr(router, "stream_group_broadcast", group)
    monkeypatch.setattr("services.codex_provider.status", AsyncMock(return_value={"state": "ready"}))

    first_ws = _AsyncFakeWS()
    first_task = asyncio.create_task(router.chat_websocket(first_ws))
    await first_ws.inbox.put({**_ask(tab="tab-1", reply_id="a1", text="hi all"), "side_by_side": True})
    await asyncio.wait_for(started.wait(), 2)

    # First connection drops mid-broadcast.
    await first_ws.inbox.put(None)
    await asyncio.sleep(0.02)

    # Reconnect and rejoin the running broadcast turn.
    back_ws = _AsyncFakeWS()
    back_task = asyncio.create_task(router.chat_websocket(back_ws))
    await back_ws.inbox.put({"type": "rejoin", "tab_id": "tab-1", "assistant_message_id": "a1"})
    await asyncio.sleep(0.03)

    rejoin_frame = back_ws.sent[0]
    assert rejoin_frame["type"] == "rejoin"
    assert rejoin_frame["data"]["running"] is True
    assert rejoin_frame["data"]["live"] is True
    assert rejoin_frame["data"]["message_id"] == "a1"
    bubbles = rejoin_frame["data"]["bubbles"]
    assert len(bubbles) == 3
    assert [b["id"] for b in bubbles] == ["a1", "a1-2", "a1-3"]
    assert [b["model"] for b in bubbles] == ["claude", "gemini", "codex"]
    assert [b["text"] for b in bubbles] == ["claude part 1. ", "gemini part 1. ", "codex part 1. "]

    # Release the broadcast; live tokens for all 3 columns and done stream to back_ws.
    release.set()
    await asyncio.wait_for(first_task, 2)
    live_tokens = [f for f in back_ws.sent[1:] if f.get("type") == "token"]
    assert [(f["model"], f["data"], f["message_id"]) for f in live_tokens] == [
        ("claude", "claude part 2.", "a1"),
        ("gemini", "gemini part 2.", "a1-2"),
        ("codex", "codex part 2.", "a1-3"),
    ]
    assert any(f.get("type") == "done" for f in back_ws.sent[1:])

    await back_ws.inbox.put(None)
    await asyncio.wait_for(back_task, 2)
    saved = _saved(store)
    assert len(saved) == 3
    assert [m["content"] for m in saved] == [
        "claude part 1. claude part 2.",
        "gemini part 1. gemini part 2.",
        "codex part 1. codex part 2.",
    ]
