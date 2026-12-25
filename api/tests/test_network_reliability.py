"""A dead IPv6 route or slow Google calls must never hold up chat."""
from __future__ import annotations

import asyncio
import socket
import threading
import time

import pytest

from services import network_route, network_pool

V6 = (socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("2001:db8::1", 443, 0, 0))
V4 = (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.0.2.1", 443))


@pytest.fixture(autouse=True)
def _reset_route():
    network_route.reset_for_tests()
    yield
    network_route.reset_for_tests()


def test_ipv4_goes_first_when_ipv6_is_dead():
    network_route.set_ipv6_working(False)
    assert network_route.order_addresses([V6, V4]) == [V4, V6]


def test_order_is_untouched_when_ipv6_works():
    network_route.set_ipv6_working(True)
    assert network_route.order_addresses([V6, V4]) == [V6, V4]


def test_ipv6_only_hosts_are_kept_when_ipv6_is_dead():
    network_route.set_ipv6_working(False)
    assert network_route.order_addresses([V6]) == [V6]


def test_installed_lookup_uses_the_order(monkeypatch):
    monkeypatch.setattr(network_route, "_system_getaddrinfo", lambda *a, **k: [V6, V4])
    network_route.set_ipv6_working(False)
    assert network_route.getaddrinfo("example.com", 443)[0] == V4


@pytest.mark.parametrize(
    "v6_ok,v4_ok,expected",
    [(True, True, True), (False, True, False), (False, False, True)],
)
def test_check_only_blames_ipv6_when_ipv4_works(monkeypatch, v6_ok, v4_ok, expected):
    """With no network at all, neither route is preferred."""
    monkeypatch.setattr(
        network_route, "_can_connect", lambda family: v6_ok if family == socket.AF_INET6 else v4_ok
    )
    assert network_route.check_ipv6() is expected


@pytest.mark.asyncio
async def test_stuck_google_calls_do_not_block_other_work():
    release = threading.Event()
    stuck = [
        asyncio.ensure_future(network_pool.run_network(release.wait, 10))
        for _ in range(network_pool.MAX_WORKERS + 20)
    ]
    try:
        await asyncio.sleep(0.05)
        start = time.monotonic()
        await asyncio.wait_for(asyncio.to_thread(lambda: None), 2)
        assert time.monotonic() - start < 1
    finally:
        release.set()
        await asyncio.gather(*stuck)


@pytest.mark.asyncio
async def test_slow_context_is_skipped_not_waited_for(monkeypatch):
    from routers import chat

    monkeypatch.setattr(chat, "CONTEXT_STEP_TIMEOUT_S", 0.05)

    async def slow():
        await asyncio.sleep(5)
        return "late"

    start = time.monotonic()
    assert await chat.gather_context_step("calendar", slow(), default="") == ""
    assert time.monotonic() - start < 1


@pytest.mark.asyncio
async def test_a_failing_context_step_does_not_break_chat():
    from routers import chat

    async def boom():
        raise RuntimeError("nope")

    assert await chat.gather_context_step("tasks", boom(), default="") == ""


@pytest.mark.asyncio
async def test_context_lookups_run_side_by_side_and_keep_their_order(monkeypatch):
    from routers import chat

    def slow(value):
        async def run(*_a, **_k):
            await asyncio.sleep(0.2)
            return value
        return run

    monkeypatch.setattr(chat, "build_memory_context", slow([{"role": "user", "content": "memory"}]))
    monkeypatch.setattr(chat.context_provider, "build", slow("services"))
    monkeypatch.setattr(chat, "build_baseline_context", slow("workspace"))
    start = time.monotonic()
    out = await chat.add_chat_context([{"role": "user", "content": "hi"}], "hi", tab_id="t", use_tools=False)
    assert time.monotonic() - start < 0.45
    assert [m["content"] for m in out] == ["memory", "services", "workspace", "hi"]
