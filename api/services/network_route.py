"""Prefer the internet route that works.

Some home networks hand out an IPv6 address but never deliver IPv6 traffic.
Browsers try both routes at once and hide the problem. Most Python clients
(httplib2, requests, urllib) try addresses in order and wait out each dead
IPv6 one, which made a single Google call take over a minute.

``install()`` wraps the system address lookup so IPv4 addresses come first
while IPv6 is known to be dead. Nothing is removed: an IPv6-only host still
works, and when IPv6 recovers the system's own order returns.
"""
from __future__ import annotations

import asyncio
import logging
import socket
from concurrent.futures import ThreadPoolExecutor

logger = logging.getLogger(__name__)

CONNECT_TIMEOUT_S = 1.5
RECHECK_SECONDS = 300.0

# Public DNS resolvers, addressed directly so the check needs no name lookup.
_CHECK_HOSTS = {
    socket.AF_INET6: ("2606:4700:4700::1111", 443),
    socket.AF_INET: ("1.1.1.1", 443),
}

_system_getaddrinfo = socket.getaddrinfo
_ipv6_working = True


def set_ipv6_working(working: bool) -> None:
    global _ipv6_working
    if working != _ipv6_working:
        logger.info(
            "network_route ipv6=%s", "working" if working else "not responding, trying IPv4 first"
        )
    _ipv6_working = working


def reset_for_tests() -> None:
    global _ipv6_working
    _ipv6_working = True


def order_addresses(infos: list) -> list:
    """Put IPv4 first while IPv6 is dead. The sort is stable and drops nothing."""
    if _ipv6_working:
        return infos
    return sorted(infos, key=lambda info: info[0] == socket.AF_INET6)


def getaddrinfo(*args, **kwargs):
    return order_addresses(_system_getaddrinfo(*args, **kwargs))


def _can_connect(family: int) -> bool:
    try:
        with socket.socket(family, socket.SOCK_STREAM) as sock:
            sock.settimeout(CONNECT_TIMEOUT_S)
            sock.connect(_CHECK_HOSTS[family])
        return True
    except OSError:
        return False


def check_ipv6() -> bool:
    """False only when IPv4 connects and IPv6 does not.

    When neither connects the computer is offline, which says nothing about
    IPv6, so the system order is left alone.
    """
    with ThreadPoolExecutor(max_workers=2) as pool:
        v6 = pool.submit(_can_connect, socket.AF_INET6)
        v4 = pool.submit(_can_connect, socket.AF_INET)
        return v6.result() or not v4.result()


def install() -> None:
    """Route every Python address lookup through ``order_addresses``."""
    if socket.getaddrinfo is not getaddrinfo:
        socket.getaddrinfo = getaddrinfo


async def watch() -> None:
    """Check now, then every few minutes, since laptops change networks."""
    from services.network_pool import run_network

    while True:
        try:
            set_ipv6_working(await run_network(check_ipv6))
        except Exception:
            logger.warning("network_route check failed", exc_info=True)
        await asyncio.sleep(RECHECK_SECONDS)
