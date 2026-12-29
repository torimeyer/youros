import json
import tempfile
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

from services.ostk import OstkService, OstkError


# --- Service-level tests ---


class TestSearchTasks:
    """Typing a number, or words from any task, must find it."""

    STORE = [
        {"id": "→3236", "title": "Review the coin payouts", "priority": "P0", "status": "closed"},
        {"id": "→3237", "title": "Monthly item drops", "priority": "P2", "status": "open",
         "description": "Kids spend each coin on them"},
        {"id": "→3240", "title": "Coin sounds", "priority": "P2", "status": "open"},
        {"id": "→323", "title": "Old chore", "priority": "P2", "status": "closed"},
        {"id": "→9001", "title": "e2e-crud-1", "priority": "P2", "status": "open"},
    ]

    async def _search(self, query):
        svc = OstkService(cwd=tempfile.mkdtemp())
        with patch.object(svc, "_run", new=AsyncMock(side_effect=AssertionError("no command"))), \
             patch.object(svc, "list_tasks", new=AsyncMock(return_value=self.STORE)):
            return (await svc.search_near(query))["tasks"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("query", ["3236", "→3236", "#3236", "#→3236", " 3236 "])
    async def test_number_finds_the_task_even_when_closed(self, query):
        assert await self._search(query) == [
            {"id": "→3236", "title": "Review the coin payouts", "priority": "P0", "status": "closed"}
        ]

    @pytest.mark.asyncio
    async def test_partial_number_lists_exact_match_first(self):
        assert [t["id"] for t in await self._search("323")] == ["→323", "→3237", "→3236"]

    @pytest.mark.asyncio
    async def test_words_match_titles_first_then_descriptions(self):
        assert [t["id"] for t in await self._search("coin")] == ["→3240", "→3236", "→3237"]

    @pytest.mark.asyncio
    async def test_words_match_in_any_order(self):
        assert [t["id"] for t in await self._search("Payouts coin")] == ["→3236"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("query", ["9001", "crud", "nothing like this", "   "])
    async def test_hidden_rows_and_misses_return_nothing(self, query):
        assert await self._search(query) == []


# --- API endpoint tests ---


@pytest.mark.asyncio
async def test_search_endpoint_returns_results(client):
    mock_results = {
        "tasks": [{"id": "→086", "priority": "P1", "title": "Add concept search"}],
        "query": "search",
    }
    with patch("routers.search.ostk") as mock_ostk:
        mock_ostk.search_near = AsyncMock(return_value=mock_results)
        resp = await client.get("/api/search?q=search")

    assert resp.status_code == 200
    data = resp.json()
    assert len(data["tasks"]) == 1
    assert data["tasks"][0]["id"] == "→086"
    assert data["query"] == "search"


@pytest.mark.asyncio
async def test_search_endpoint_empty_query_rejected(client):
    """Empty query string should return 422 (validation error)."""
    resp = await client.get("/api/search?q=")
    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_search_endpoint_missing_query_rejected(client):
    """Missing q parameter should return 422."""
    resp = await client.get("/api/search")
    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_search_endpoint_no_results(client):
    mock_results = {"tasks": [], "query": "xyznonexistent"}
    with patch("routers.search.ostk") as mock_ostk:
        mock_ostk.search_near = AsyncMock(return_value=mock_results)
        resp = await client.get("/api/search?q=xyznonexistent")

    assert resp.status_code == 200
    data = resp.json()
    assert data["tasks"] == []


@pytest.mark.asyncio
async def test_search_endpoint_ostk_error(client):
    with patch("routers.search.ostk") as mock_ostk:
        mock_ostk.search_near = AsyncMock(side_effect=OstkError("search failed"))
        resp = await client.get("/api/search?q=broken")

    assert resp.status_code == 500


@pytest.mark.asyncio
async def test_search_endpoint_calls_search_near(client):
    mock_results = {"tasks": [], "ideas": [], "query": "agents"}
    with patch("routers.search.ostk") as mock_ostk:
        mock_ostk.search_near = AsyncMock(return_value=mock_results)
        resp = await client.get("/api/search?q=agents")

    assert resp.status_code == 200
    mock_ostk.search_near.assert_called_once_with("agents")


# --- Conversations ---


@pytest.mark.asyncio
async def test_recall_names_dates_and_quotes_the_conversation(client, tmp_path):
    folder = tmp_path / "projects" / "-Users-someone-app"
    folder.mkdir(parents=True)
    (folder / "abc-123.jsonl").write_text(
        json.dumps({
            "type": "user",
            "timestamp": "2026-12-01T10:00:00Z",
            "message": {"content": "Plan the winter festival. Snow should repeat every year."},
        }) + "\n"
    )
    (folder / "from-youros.jsonl").write_text(json.dumps({
        "type": "user", "timestamp": "2026-12-02T10:00:00Z", "entrypoint": "sdk-cli",
        "message": {"content": "Which kite is best?"},
    }) + "\n")
    with patch("routers.transcripts.PROJECTS_DIR", tmp_path / "projects"), \
         patch("routers.transcripts.SESSIONS_DIR", tmp_path / "sessions"), \
         patch("routers.transcripts.TITLE_CACHE_PATH", tmp_path / "titles.json"):
        ours = await client.get("/api/search/recall?q=kite")
        assert ours.json()["hits"][0]["app"] == "youros"
        resp = await client.get("/api/search/recall?q=snow repeat")
        miss = await client.get("/api/search/recall?q=volcano")

    hit = resp.json()["hits"][0]
    assert hit["session_id"] == "abc-123"
    assert "winter festival" in hit["title"]
    assert "Snow should repeat every year" in hit["snippet"]
    assert hit["date"] == "2026-12-01T10:00:00Z"
    assert hit["app"] == "claude"
    assert miss.json()["hits"] == []


@pytest.mark.asyncio
async def test_recall_filters_before_it_limits_and_survives_a_deleted_chat(client, tmp_path):
    """One old match used to vanish behind fifty new ones."""
    folder = tmp_path / "projects" / "-Users-someone-app"
    folder.mkdir(parents=True)

    def chat(name, when, **extra):
        path = folder / f"{name}.jsonl"
        path.write_text(json.dumps({"type": "user", "timestamp": when, "message": {"content": "Buy a kite"}, **extra}) + "\n")
        return path

    chat("old", "2026-01-05T10:00:00Z")
    for n in range(12):
        chat(f"new-{n}", f"2026-12-0{n % 9 + 1}T10:00:00Z", entrypoint="sdk-cli")
    with patch("routers.transcripts.PROJECTS_DIR", tmp_path / "projects"), \
         patch("routers.transcripts.SESSIONS_DIR", tmp_path / "sessions"), \
         patch("routers.transcripts.TITLE_CACHE_PATH", tmp_path / "titles.json"):
        async def ids(extra):
            hits = (await client.get(f"/api/search/recall?q=kite&limit=5{extra}")).json()["hits"]
            return [h["session_id"] for h in hits]

        assert "old" not in await ids("")
        assert await ids("&app=claude") == ["old"]
        assert await ids("&until=2026-02-01T00:00:00Z") == ["old"]
        assert await ids("&until=2026-02-01") == ["old"]  # a plain date, without a time zone
        assert await ids("&since=2026-01-01T00:00:00Z&until=2026-02-01T00:00:00Z&app=youros") == []
        with patch("routers.transcripts._written_in", side_effect=FileNotFoundError("gone")):
            assert await ids("") == []
