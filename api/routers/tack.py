"""Tack autocomplete for the chat box (→3191).

The chat input's TackAutocomplete asks GET /api/tack/suggestions?q=...
while the person types something that starts like a tack expression
(":compile", "→437", "::agent"). ``ostk tack --json`` resolves the
expression and returns close matches for a command it does not know, so
this route passes those through as ``[{value, type}]``. An empty list
tells the frontend to show its built-in starter list.
"""

from __future__ import annotations

import json
import logging

from fastapi import APIRouter, Query

from services.ostk import OstkError, ostk

logger = logging.getLogger(__name__)

router = APIRouter(tags=["tack"])

# Same prefixes the frontend uses to decide when to ask.
_TRIGGERS = (":", "/", "->", "→", "::")

_INTENT_TYPES = {
    "command": "command",
    "needle_ref": "needle",
    "escalate": "focus",
}


def _type_for_value(value: str) -> str:
    if value.startswith("::"):
        return "focus"
    if value.startswith(":"):
        return "command"
    if value.startswith("→") or value.startswith("->"):
        return "needle"
    return "query"


@router.get("/tack/suggestions")
async def tack_suggestions(q: str = Query("", max_length=200)) -> list[dict]:
    text = q.strip()
    if not text or not text.startswith(_TRIGGERS):
        return []

    try:
        raw = await ostk._run("tack", "--json", "--", text, timeout=3)
        data = json.loads(raw)
    except OstkError:
        # "not a tack expression" and similar: nothing to suggest.
        return []
    except ValueError:
        logger.warning("tack suggestions: ostk tack returned non-JSON for %r", text)
        return []

    if not isinstance(data, dict):
        return []

    if data.get("resolved"):
        intent = str(data.get("intent") or "")
        return [{"value": text, "type": _INTENT_TYPES.get(intent, _type_for_value(text))}]

    out: list[dict] = []
    for value in data.get("suggestions") or []:
        if isinstance(value, str) and value:
            out.append({"value": value, "type": _type_for_value(value)})
    return out
