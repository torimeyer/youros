"""An unblocked task really starts an agent, and says so only when it did."""
from unittest.mock import patch

import pytest

from routers.tasks import _default_auto_spawn_unblocked
from services.spawn_isolation import validate_locks_for_spawn

TASK = {"id": "\u219212", "title": "Fix the save"}


@pytest.mark.asyncio
@pytest.mark.parametrize("review_on", [True, False])
async def test_the_request_is_one_that_startup_accepts(review_on):
    sent = []

    async def spawn(body):
        sent.append(body)

    with patch("services.settings_store.is_review_gate_enabled", return_value=review_on), \
         patch("routers.agents.spawn_agent", new=spawn):
        assert await _default_auto_spawn_unblocked(TASK) == "auto-task-12"
    ok, why = validate_locks_for_spawn(isolation=sent[0].isolation, locks=sent[0].locks)
    assert ok, why
    assert sent[0].locks == ["tasks/12"]


@pytest.mark.asyncio
async def test_a_refused_start_is_not_reported_as_started():
    async def spawn(body):
        raise RuntimeError("no")

    with patch("routers.agents.spawn_agent", new=spawn):
        assert await _default_auto_spawn_unblocked(TASK) is None
