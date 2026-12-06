"""Coordination lock create/list/release talk to the real ostk lock verb (→3191).

ostk 7.x rejects the old positional form (``ostk lock list``) and needs
``--action`` / ``--name``. The kernel daemon only answers ``list`` over its
socket, so the backend must route ``lock`` through the socket. Before this,
GET /api/agents/locks always came back empty, and the fleet strip's
"Acquire Lock" button posted to a route that did not exist.
"""

import sys
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from httpx import ASGITransport, AsyncClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from main import app  # noqa: E402
from services.ostk import OstkError, OstkService, ostk  # noqa: E402


def test_lock_commands_map_to_the_kernel_socket():
    svc = OstkService()
    assert svc._resolve_socket_tool(("lock", "--action", "list")) == (
        "lock",
        {"action": "list"},
    )
    assert svc._resolve_socket_tool(
        ("lock", "--action", "create", "--name", "app/src/x.ts")
    ) == ("lock", {"action": "create", "name": "app/src/x.ts"})
    assert svc._resolve_socket_tool(
        ("lock", "--action", "release", "--name", "deploy")
    ) == ("lock", {"action": "release", "name": "deploy"})


@pytest.mark.asyncio
async def test_list_locks_uses_action_flag_and_normalizes_kernel_shape():
    svc = OstkService()
    kernel_reply = (
        '{"count": 1, "locks": [{"lock": "app/src/x.ts", "state": "held", '
        '"holder": "agent-1", "held_for_secs": 5, "ttl_remaining_secs": 55}]}'
    )
    mock_run = AsyncMock(return_value=kernel_reply)
    with patch.object(svc, "_run", mock_run):
        locks = await svc.list_locks()
    mock_run.assert_called_once_with("lock", "--action", "list", timeout=5)
    assert locks[0]["name"] == "app/src/x.ts"
    assert locks[0]["holder"] == "agent-1"


@pytest.mark.asyncio
async def test_release_lock_uses_action_flag():
    svc = OstkService()
    mock_run = AsyncMock(return_value='{"lock": "deploy", "status": "released"}')
    with patch.object(svc, "_run", mock_run):
        await svc.release_lock("deploy")
    mock_run.assert_called_once_with(
        "lock", "--action", "release", "--name", "deploy", timeout=5
    )


@pytest.mark.asyncio
async def test_create_lock_uses_action_flag():
    svc = OstkService()
    mock_run = AsyncMock(return_value='{"lock": "app/x.ts", "status": "created"}')
    with patch.object(svc, "_run", mock_run):
        await svc.create_lock("app/x.ts")
    mock_run.assert_called_once_with(
        "lock", "--action", "create", "--name", "app/x.ts", timeout=5
    )


@pytest.mark.asyncio
async def test_post_agents_locks_acquires_lock():
    mock_create = AsyncMock(return_value='{"lock": "app/x.ts", "status": "created"}')
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        with patch.object(ostk, "create_lock", mock_create), \
             patch.object(ostk, "list_locks", AsyncMock(return_value=[])):
            resp = await client.post("/api/agents/locks", json={"name": "app/x.ts"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["lock"] == "app/x.ts"
    assert body["action"] == "acquired"
    mock_create.assert_called_once_with("app/x.ts")


@pytest.mark.asyncio
async def test_post_agents_locks_reports_failure():
    mock_create = AsyncMock(side_effect=OstkError("lock held by agent-2"))
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        with patch.object(ostk, "create_lock", mock_create):
            resp = await client.post("/api/agents/locks", json={"name": "app/x.ts"})
    assert resp.status_code == 409
    assert "agent-2" in resp.json()["detail"]


@pytest.mark.asyncio
async def test_post_agents_locks_rejects_blank_name():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post("/api/agents/locks", json={"name": "   "})
    assert resp.status_code == 400
