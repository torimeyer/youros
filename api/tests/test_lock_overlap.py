"""Spawn locks and manual locks refuse each other, folders included (→3232)."""

import asyncio
from unittest.mock import AsyncMock, patch

import pytest

from services import spawn_isolation as si
from services.ostk import ostk


@pytest.fixture(autouse=True)
def _clean():
    si._spawn_lock_holders.clear()
    yield
    si._spawn_lock_holders.clear()


@pytest.mark.parametrize(
    "a, b, clash",
    [
        ("app/src/Files.tsx", "app/src/Files.tsx", True),
        ("app/src", "app/src/pages/Files.tsx", True),
        ("app/src/", "/app/src/pages/", True),
        ("app/**", "app/src/pages/Files.tsx", True),
        ("app/src/*.tsx", "app/src/Files.tsx", True),
        ("app/src/*.tsx", "app/src/pages/Files.tsx", False),
        ("**/Files.tsx", "app/src/Files.tsx", True),
        ("app/src/*.tsx", "app/src/*.ts", False),
        ("app/src/File*", "app/src/*.tsx", True),
        ("app/src", "app/src2/x.ts", False),
        ("app/src/a.ts", "app/src/b.ts", False),
        ("tasks/task-1", "tasks/task-12", False),
        ("deploy", "app/src/a.ts", False),
        ("*", "app/src/a.ts", False),
        ("", "app", False),
    ],
)
def test_paths_overlap(a, b, clash):
    assert si.paths_overlap(a, b) is clash
    assert si.paths_overlap(b, a) is clash


def test_a_spawn_cannot_take_a_file_inside_a_locked_folder():
    assert si.acquire_spawn_locks(spawn_id="one", locks=["app/src"])[0]
    ok, keys, contenders = si.acquire_spawn_locks(
        spawn_id="two", locks=["api/main.py", "app/src/pages/Files.tsx"]
    )
    assert not ok and keys == []
    assert contenders == [("app/src/pages/Files.tsx", "one", "app/src")]
    # Nothing half-taken, and one agent may overlap itself.
    assert si.acquire_spawn_locks(spawn_id="three", locks=["api/main.py"])[0]
    assert si.acquire_spawn_locks(spawn_id="one", locks=["app/src/pages/Files.tsx"])[0]


@pytest.mark.asyncio
async def test_manual_lock_is_refused_while_an_agent_holds_the_path(client):
    create = AsyncMock(return_value="{}")
    with patch.object(ostk, "create_lock", create):
        si.acquire_spawn_locks(spawn_id="painter", locks=["app/src"])
        await asyncio.sleep(0)  # let the kernel copy of that lock go out
        create.reset_mock()
        resp = await client.post("/api/agents/locks", json={"name": "app/src/App.tsx"})
        create.assert_not_called()
        free = await client.post("/api/agents/locks", json={"name": "docs/readme.md"})
    assert resp.status_code == 409
    assert "painter" in resp.json()["detail"]
    assert free.status_code == 200


MANUAL = [
    {"name": "app/src/App.tsx", "state": "held", "holder": "someone"},
    {"name": "api/old.py", "state": "stale", "holder": "cli:1"},
    {"name": "spawn-painter-path-docs", "state": "held", "holder": "myos-api"},
]


@pytest.mark.asyncio
async def test_live_manual_locks_block_a_spawn_but_stale_ones_do_not():
    with patch.object(ostk, "list_locks", AsyncMock(return_value=MANUAL)):
        assert await si.manual_lock_conflicts(["app/**", "api/old.py", "docs"]) == [
            ("app/**", "someone", "app/src/App.tsx")
        ]
        assert await si.manual_lock_conflicts(["*"]) == []
        assert await si.manual_lock_conflicts(None) == []


@pytest.mark.asyncio
async def test_unreadable_lock_list_does_not_stop_agents():
    with patch.object(ostk, "list_locks", AsyncMock(side_effect=TypeError("odd reply"))):
        assert await si.manual_lock_conflicts(["app/src"]) == []


@pytest.mark.asyncio
async def test_preflight_reports_both_kinds(client):
    si.acquire_spawn_locks(spawn_id="painter", locks=["docs"])
    with patch.object(ostk, "list_locks", AsyncMock(return_value=MANUAL)):
        resp = await client.get("/api/agents/spawn-preflight?paths=app/src,docs/a.md")
    assert {c["held_by_spawn"] for c in resp.json()["conflicts"]} == {"painter", "someone"}


@pytest.mark.asyncio
async def test_spawn_is_refused_while_a_manual_lock_is_held(client):
    with patch.object(ostk, "list_locks", AsyncMock(return_value=MANUAL)):
        resp = await client.post(
            "/api/agents/spawn",
            json={"name": "lock-overlap-spawn", "prompt": "Implement the thing",
                  "model": "sonnet", "budget": 1.0, "isolation": "worktree",
                  "locks": ["app/src"]},
        )
    assert resp.status_code == 409, resp.text
    assert "someone" in str(resp.json()["detail"])
    assert si._spawn_lock_holders == {}


@pytest.mark.asyncio
async def test_renewal_retakes_the_kernel_copy_of_held_locks():
    create, release = AsyncMock(), AsyncMock()
    with patch.object(ostk, "create_lock", create), patch.object(ostk, "release_lock", release):
        si.acquire_spawn_locks(spawn_id="painter", locks=["docs"])
        await asyncio.sleep(0)
        create.reset_mock()
        await si.renew_kernel_locks()
    release.assert_awaited_once_with("spawn-painter-path-docs")
    create.assert_awaited_once_with("spawn-painter-path-docs")
