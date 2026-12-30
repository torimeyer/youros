"""A picture that never left can be sent again, and overlapping sign-in checks stay honest."""
from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, patch

import pytest

from services import claude_code_provider as cc


@pytest.mark.asyncio
async def test_a_picture_that_never_left_can_be_sent_again():
    """The second try used to resume a chat that was never started, and fail too."""
    tries = []

    async def no_process(tab_id, args, **_):
        tries.append(args)
        raise OSError("could not start")

    ws = AsyncMock()
    picture = [{"role": "user", "content": [{"type": "image", "source": {}}, {"type": "text", "text": "what is this?"}]}]
    cc._known_sessions.discard(cc._session_id_for_tab("new-tab"))
    with (
        patch.object(cc, "_find_claude_binary", return_value="/usr/bin/true"),
        patch.object(cc, "is_claude_code_available", new=AsyncMock(return_value=True)),
        patch.object(cc, "_get_or_start_warm_proc", new=no_process),
        patch("asyncio.create_subprocess_exec", side_effect=AssertionError("must not answer without the picture")),
    ):
        for _ in range(2):
            assert await cc.stream_chat(picture, ws, tab_id="new-tab") == ""
    errors = [c.args[0] for c in ws.send_json.await_args_list if c.args[0].get("type") == "error"]
    assert [e["category"] for e in errors] == ["picture_not_sent"] * 2
    assert len(tries) == 2
    assert all("--session-id" in args and "--resume" not in args for args in tries)


@pytest.mark.asyncio
async def test_a_check_in_progress_does_not_hide_that_another_failed(monkeypatch):
    """If it did, a chat could fall through to the paid key."""
    monkeypatch.setattr(cc, "_find_claude_binary", lambda: "/usr/bin/true")
    answers = [asyncio.Event(), asyncio.Event()]
    calls = iter(answers)

    async def status(_path):
        gate = next(calls)
        await gate.wait()
        return None if gate is answers[0] else {"loggedIn": True, "apiProvider": "firstParty"}

    monkeypatch.setattr(cc, "_run_auth_status", status)
    seen = {}

    async def chat():
        seen["ok"] = await cc.is_claude_code_available(force=True)
        seen["failed"] = cc.sign_in_check_failed()

    first = asyncio.create_task(chat())
    await asyncio.sleep(0)
    settings_page = asyncio.create_task(cc.is_claude_code_available(force=True))
    await asyncio.sleep(0)
    answers[0].set()
    await first
    assert seen == {"ok": False, "failed": True}
    answers[1].set()
    assert await settings_page is True
    cc.clear_detection_cache()
