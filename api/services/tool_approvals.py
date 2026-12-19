"""Server-issued, one-time approvals for risky chat tools.

The model can only ask for an approval (``request_approval``). Granting it
happens through ``approve``, which is reachable only from the approval HTTP
endpoint that the app calls when the user clicks Approve. ``consume`` checks
that the approval was granted, that the tool and arguments match exactly what
the user saw, and burns the id so it can never be used twice.
"""

from __future__ import annotations

import hashlib
import json
import secrets
import threading
import time
from typing import Any

APPROVAL_TTL_SECONDS = 15 * 60
_MAX_PENDING = 200

_lock = threading.Lock()
_pending: dict[str, dict[str, Any]] = {}


def _fingerprint(tool: str, args: dict[str, Any]) -> str:
    payload = json.dumps({"tool": tool, "args": args}, sort_keys=True, default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _prune(now: float) -> None:
    expired = [k for k, v in _pending.items() if now - v["created"] > APPROVAL_TTL_SECONDS]
    for k in expired:
        _pending.pop(k, None)
    while len(_pending) >= _MAX_PENDING:
        oldest = min(_pending, key=lambda k: _pending[k]["created"])
        _pending.pop(oldest, None)


def request_approval(tool: str, args: dict[str, Any]) -> str:
    """Register a pending action and return its approval id (not yet approved)."""
    now = time.time()
    approval_id = secrets.token_urlsafe(18)
    with _lock:
        _prune(now)
        _pending[approval_id] = {
            "tool": tool,
            "fingerprint": _fingerprint(tool, args),
            "created": now,
            "approved": False,
        }
    return approval_id


def approve(approval_id: str) -> bool:
    """Mark a pending action as approved by the user. Returns False if unknown."""
    with _lock:
        _prune(time.time())
        entry = _pending.get(approval_id)
        if entry is None:
            return False
        entry["approved"] = True
        return True


def deny(approval_id: str) -> bool:
    """Drop a pending action. Returns False if unknown."""
    with _lock:
        return _pending.pop(approval_id, None) is not None


def consume(approval_id: str, tool: str, args: dict[str, Any]) -> bool:
    """Use an approval once. True only if approved, unexpired, and args match.

    Any attempt burns the id, so a mismatched or early call cannot be retried.
    """
    if not approval_id:
        return False
    with _lock:
        entry = _pending.get(approval_id)
        if entry is None or not entry["approved"]:
            return False
        _pending.pop(approval_id, None)
        if time.time() - entry["created"] > APPROVAL_TTL_SECONDS:
            return False
        return entry["tool"] == tool and entry["fingerprint"] == _fingerprint(tool, args)


def _reset_for_tests() -> None:
    with _lock:
        _pending.clear()
