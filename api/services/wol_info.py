"""Detect the Mac's primary LAN hardware MAC, IPv4 address, and broadcast address for Wake-on-LAN.

All subprocess lookups are best-effort, short-timeout, cached, and non-fatal so
callers in sandboxed, headless, or non-macOS environments receive ``None`` values
without errors.
"""

from __future__ import annotations

import ipaddress
import re
import subprocess
import sys
import time
from typing import Optional

_CACHE_TTL_SECONDS = 300.0
_SUBPROCESS_TIMEOUT_SECONDS = 1.5
_FALLBACK_LAN_INTERFACES = ("en0", "en1", "en2")

_INTERFACE_RE = re.compile(r"^\s*interface:\s*([A-Za-z0-9_.:-]+)\s*$", re.MULTILINE)
_ETHER_RE = re.compile(
    r"\bether\s+([0-9a-fA-F]{2}(?::[0-9a-fA-F]{2}){5})\b"
)
_INET_RE = re.compile(
    r"^\s*inet\s+(\d{1,3}(?:\.\d{1,3}){3})\s+netmask\s+(0x[0-9a-fA-F]+|\d{1,3}(?:\.\d{1,3}){3})(?:\s+broadcast\s+(\d{1,3}(?:\.\d{1,3}){3}))?",
    re.MULTILINE,
)
_STATUS_ACTIVE_RE = re.compile(r"^\s*status:\s*active\s*$", re.MULTILINE)

_INVALID_MACS = {"00:00:00:00:00:00", "ff:ff:ff:ff:ff:ff"}

_cached_result: Optional[dict[str, Optional[str]]] = None
_cached_at: float = 0.0


def clear_wake_on_lan_cache() -> None:
    """Clear the cached Wake-on-LAN detection result (useful in tests)."""
    global _cached_result, _cached_at
    _cached_result = None
    _cached_at = 0.0


def parse_default_interface(route_output: str) -> Optional[str]:
    """Extract the default route interface name from ``route -n get default`` output."""
    if not route_output:
        return None
    match = _INTERFACE_RE.search(route_output)
    if not match:
        return None
    iface = match.group(1).strip()
    return iface or None


def _compute_broadcast(ip_str: str, netmask_str: str) -> Optional[str]:
    """Compute a directed IPv4 broadcast address from an IP and hex/dotted netmask."""
    try:
        if netmask_str.lower().startswith("0x"):
            mask_int = int(netmask_str, 16)
            if mask_int < 0 or mask_int > 0xFFFFFFFF:
                return None
            mask_dotted = str(ipaddress.IPv4Address(mask_int))
        else:
            mask_dotted = netmask_str
        iface = ipaddress.IPv4Interface(f"{ip_str}/{mask_dotted}")
        return str(iface.network.broadcast_address)
    except Exception:
        return None


def _is_usable_lan_ip(ip_str: str) -> bool:
    """Return True if an IPv4 address is suitable for local LAN Wake-on-LAN."""
    try:
        addr = ipaddress.IPv4Address(ip_str)
    except Exception:
        return False
    if addr.is_loopback or addr.is_link_local or addr.is_unspecified:
        return False
    # Skip Tailscale/CGNAT 100.64.0.0/10 addresses.
    if addr in ipaddress.IPv4Network("100.64.0.0/10"):
        return False
    return True


def parse_ifconfig_output(ifconfig_output: str) -> dict[str, Optional[str]]:
    """Parse hardware MAC address, LAN IPv4 address, and directed IPv4 broadcast from ``ifconfig`` output."""
    if not ifconfig_output:
        return {"wake_mac": None, "wake_broadcast": None, "ip": None}

    wake_mac: Optional[str] = None
    ether_match = _ETHER_RE.search(ifconfig_output)
    if ether_match:
        candidate = ether_match.group(1).lower()
        if candidate not in _INVALID_MACS:
            wake_mac = candidate

    wake_broadcast: Optional[str] = None
    wake_ip: Optional[str] = None
    for inet_match in _INET_RE.finditer(ifconfig_output):
        ip_str, netmask_str, explicit_broadcast = inet_match.groups()
        if not _is_usable_lan_ip(ip_str):
            continue
        wake_ip = str(ipaddress.IPv4Address(ip_str))
        if explicit_broadcast:
            try:
                wake_broadcast = str(ipaddress.IPv4Address(explicit_broadcast))
                break
            except Exception:
                pass
        computed = _compute_broadcast(ip_str, netmask_str)
        if computed:
            wake_broadcast = computed
        break

    return {"wake_mac": wake_mac, "wake_broadcast": wake_broadcast, "ip": wake_ip}


def _run_command(args: list[str]) -> str:
    """Run a short-lived local inspection command, returning stdout or empty string."""
    try:
        completed = subprocess.run(
            args,
            capture_output=True,
            text=True,
            timeout=_SUBPROCESS_TIMEOUT_SECONDS,
            check=False,
        )
        if completed.returncode != 0:
            return ""
        return completed.stdout or ""
    except Exception:
        return ""


def _inspect_interface(iface: str) -> tuple[dict[str, Optional[str]], bool]:
    """Run ``ifconfig <iface>`` and return parsed info plus whether status is active."""
    output = _run_command(["/sbin/ifconfig", iface]) or _run_command(["ifconfig", iface])
    if not output:
        return {"wake_mac": None, "wake_broadcast": None, "ip": None}, False
    parsed = parse_ifconfig_output(output)
    is_active = bool(_STATUS_ACTIVE_RE.search(output))
    return parsed, is_active


def _detect_wake_on_lan_info() -> dict[str, Optional[str]]:
    """Detect primary Mac LAN interface MAC, IPv4 address, and broadcast address on macOS."""
    if sys.platform != "darwin":
        return {"wake_mac": None, "wake_broadcast": None, "ip": None}

    route_out = _run_command(["/sbin/route", "-n", "get", "default"]) or _run_command(
        ["route", "-n", "get", "default"]
    )
    default_iface = parse_default_interface(route_out)

    candidates: list[str] = []
    if default_iface:
        candidates.append(default_iface)
    for fallback in _FALLBACK_LAN_INTERFACES:
        if fallback not in candidates:
            candidates.append(fallback)

    best_mac_only: Optional[dict[str, Optional[str]]] = None
    for iface in candidates:
        info, is_active = _inspect_interface(iface)
        if info["wake_mac"] and (info["wake_broadcast"] or info["ip"]):
            return info
        if info["wake_mac"] and best_mac_only is None and (is_active or iface == default_iface):
            best_mac_only = info

    return best_mac_only or {"wake_mac": None, "wake_broadcast": None, "ip": None}


def get_wake_on_lan_info() -> dict[str, Optional[str]]:
    """Return cached Mac Wake-on-LAN info (``wake_mac``, ``wake_broadcast``, and ``ip``)."""
    global _cached_result, _cached_at
    now = time.monotonic()
    if _cached_result is not None and (now - _cached_at) < _CACHE_TTL_SECONDS:
        return dict(_cached_result)

    try:
        result = _detect_wake_on_lan_info()
    except Exception:
        result = {"wake_mac": None, "wake_broadcast": None, "ip": None}

    _cached_result = dict(result)
    _cached_at = now
    return dict(result)
