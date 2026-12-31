"""People can see damaged files, and only the Mac owner can start fresh."""
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from services import damaged_files as df


@pytest.fixture
def damaged(tmp_path, monkeypatch):
    monkeypatch.setenv("YOUROS_HOME", str(tmp_path))
    path = tmp_path / "start_records.json"
    path.write_text("{bad")
    with pytest.raises(df.DamagedFileError):
        df.load_json(path, {})
    return path


@pytest.mark.asyncio
async def test_list_then_start_fresh(client, damaged, monkeypatch):
    approve = AsyncMock(return_value="Mac owner")
    monkeypatch.setattr("services.native_approval.authorize", approve)
    files = (await client.get("/api/damaged-files")).json()
    assert [f["file"] for f in files] == ["start_records.json"]
    body = {"file": "start_records.json"}
    assert (await client.post("/api/damaged-files/start-fresh", json=body)).status_code == 200
    approve.assert_awaited_once_with("storage.fresh", "start_records.json")
    assert (await client.get("/api/damaged-files")).json() == []
    assert open(files[0]["kept_at"]).read() == "{bad"
    assert (await client.post("/api/damaged-files/start-fresh", json=body)).status_code == 404


@pytest.mark.asyncio
async def test_nothing_changes_without_approval(client, damaged, monkeypatch):
    monkeypatch.setattr("services.native_approval.authorize", AsyncMock(side_effect=HTTPException(403, "Denied")))
    result = await client.post("/api/damaged-files/start-fresh", json={"file": "start_records.json"})
    assert result.status_code == 403
    assert len(df.list_damaged()) == 1


@pytest.mark.asyncio
async def test_a_damaged_file_anywhere_is_explained(client, damaged, monkeypatch):
    monkeypatch.setattr("routers.damaged_files.list_damaged", lambda: df.load_json(damaged, {}))
    result = await client.get("/api/damaged-files")
    assert result.status_code == 503
    assert result.json()["detail"].startswith("start_records.json was damaged, so nothing new will start from it.")


@pytest.mark.asyncio
async def test_an_unlisted_file_never_reaches_the_approval_prompt(client):
    from unittest.mock import AsyncMock, patch

    with patch("services.native_approval.authorize", new=AsyncMock()) as ask:
        resp = await client.post("/api/damaged-files/start-fresh", json={"file": "anything at all"})
    assert resp.status_code == 404
    ask.assert_not_awaited()
