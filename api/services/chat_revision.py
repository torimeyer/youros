"""Tell whether a program's own session still matches the chat.

Claude, Gemini, and others can continue a session they already hold, which is
faster than resending the whole chat. That is only right when nothing changed
since: no other model spoke, and nothing was edited, deleted, or regenerated.
Comparing a fingerprint of the chat catches all of those the same way.
"""
from __future__ import annotations

import hashlib
import json
from contextvars import ContextVar
from typing import Optional

# The chat as the person sees it, before yourOS adds background information.
# Set once per turn; tasks started for that turn inherit it.
current_chat: ContextVar[Optional[list[dict]]] = ContextVar("current_chat", default=None)


def fingerprint(messages: list[dict]) -> str:
    rows = [
        (m.get("role", ""), m.get("model") or "", m.get("content", ""))
        for m in messages
    ]
    return hashlib.sha256(json.dumps(rows, sort_keys=True, default=str).encode()).hexdigest()


def before_newest(chat: list[dict]) -> str:
    """Fingerprint of everything before the message being answered."""
    return fingerprint(chat[:-1])


def after_reply(chat: list[dict], model: str, reply: str) -> str:
    """Fingerprint the chat will have once this reply is part of it."""
    return fingerprint([*chat, {"role": "assistant", "model": model, "content": reply}])
