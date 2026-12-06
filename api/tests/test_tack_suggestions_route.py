"""GET /tack/suggestions feeds the chat box tack autocomplete (→3191).

The frontend called /tack/suggestions but no route existed, so the
dropdown only ever showed its five hard-coded fallbacks. ``ostk tack
--json`` already resolves an expression and returns close matches, so the
route asks the kernel and returns ``[{value, type}]``.
"""

import json
import sys
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from httpx import ASGITransport, AsyncClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from main import app  # noqa: E402
from services.ostk import OstkError, ostk  # noqa: E402


async def _get(q: str):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        return await client.get("/api/tack/suggestions", params={"q": q})


@pytest.mark.asyncio
async def test_unresolved_command_returns_kernel_suggestions():
    reply = json.dumps({
        "resolved": False, "verb": "comp", "intent": "command",
        "suggestions": [":post", ":reap", ":compile"],
    })
    mock_run = AsyncMock(return_value=reply)
    with patch.object(ostk, "_run", mock_run):
        resp = await _get(":comp")
    assert resp.status_code == 200
    assert resp.json() == [
        {"value": ":post", "type": "command"},
        {"value": ":reap", "type": "command"},
        {"value": ":compile", "type": "command"},
    ]
    # "--" keeps inputs like "->12" from being read as flags.
    mock_run.assert_called_once_with("tack", "--json", "--", ":comp", timeout=3)


@pytest.mark.asyncio
async def test_resolved_expression_returns_itself_with_its_kind():
    reply = json.dumps({"resolved": True, "intent": "needle_ref", "suggestions": []})
    with patch.object(ostk, "_run", AsyncMock(return_value=reply)):
        resp = await _get("→43")
    assert resp.json() == [{"value": "→43", "type": "needle"}]

    reply = json.dumps({"resolved": True, "intent": "escalate", "suggestions": []})
    with patch.object(ostk, "_run", AsyncMock(return_value=reply)):
        resp = await _get("::agent-1")
    assert resp.json() == [{"value": "::agent-1", "type": "focus"}]


@pytest.mark.asyncio
async def test_not_a_tack_expression_returns_empty_list():
    with patch.object(ostk, "_run", AsyncMock(side_effect=OstkError("not a tack expression: /he"))):
        resp = await _get("/he")
    assert resp.status_code == 200
    assert resp.json() == []


@pytest.mark.asyncio
async def test_plain_text_never_calls_the_kernel():
    mock_run = AsyncMock()
    with patch.object(ostk, "_run", mock_run):
        resp = await _get("hello")
    assert resp.json() == []
    mock_run.assert_not_called()
