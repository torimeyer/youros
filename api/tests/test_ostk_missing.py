"""yourOS must work on a computer where ostk is not installed."""
from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

from services.ostk import OstkError, ostk


@pytest.fixture
def no_ostk(monkeypatch, tmp_path):
    empty = tmp_path / "no-programs-here"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    with patch.object(type(ostk), "_try_socket", new=AsyncMock(return_value=None)):
        yield


@pytest.mark.asyncio
async def test_missing_ostk_is_an_ostk_error(no_ostk):
    with pytest.raises(OstkError, match="not installed"):
        await ostk._run("secret", "get", "ANTHROPIC_API_KEY")


@pytest.mark.asyncio
async def test_looking_up_a_key_without_ostk_finds_nothing(no_ostk):
    assert await ostk.secret_get("ANTHROPIC_API_KEY") == ""
    assert await ostk.secret_list() == []
