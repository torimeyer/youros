"""Per-spawn kernel locks use the real ostk service methods (→3199).

ostk 7.x rejects ``ostk lock create --name X`` (it needs ``--action``).
spawn_isolation used to call a raw command string on the services.ostk
module (which has no ``_run``), and the failure was swallowed, so the
kernel locks were never taken. They must go through
``OstkService.create_lock`` / ``release_lock``.
"""

import asyncio
import sys
from pathlib import Path
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from services import spawn_isolation  # noqa: E402
from services.ostk import OstkService, ostk  # noqa: E402


def test_create_lock_goes_through_service_with_action_form():
    async def go():
        with patch.object(ostk, "create_lock", new=AsyncMock(return_value="ok")) as create:
            spawn_isolation._schedule_ostk_lock_create("agent-a", ["k1", "k2"])
            await asyncio.sleep(0.05)
        return create

    create = asyncio.run(go())
    names = [c.args[0] for c in create.await_args_list]
    assert names == ["spawn-agent-a-path-k1", "spawn-agent-a-path-k2"]


def test_release_lock_goes_through_service():
    async def go():
        with patch.object(ostk, "release_lock", new=AsyncMock(return_value="ok")) as rel:
            spawn_isolation._schedule_ostk_lock_release("agent-a", ["k1"])
            await asyncio.sleep(0.05)
        return rel

    rel = asyncio.run(go())
    assert [c.args[0] for c in rel.await_args_list] == ["spawn-agent-a-path-k1"]


def test_real_commands_use_action_flag():
    async def go():
        svc = OstkService()
        with patch.object(svc, "_run", new=AsyncMock(return_value="")) as run:
            await svc.create_lock("n")
            await svc.release_lock("n")
        return run

    run = asyncio.run(go())
    for call in run.await_args_list:
        assert "--action" in call.args
