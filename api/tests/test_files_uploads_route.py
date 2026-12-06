"""GET /files/uploads lists the files the user uploaded (→3191).

The chat attachment picker's "My Uploads" tab called /files/list, which
never existed. The user's uploads live in the Source Library
(~/.youros/sources/default/<id>.<ext> plus a <id>.json sidecar), so this
route lists those in the same shape as /files/timeline.
"""

import json
import sys
from pathlib import Path
from unittest.mock import patch

import pytest
from httpx import ASGITransport, AsyncClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from main import app  # noqa: E402


def _write_source(d: Path, sid: str, title: str, ext: str, upload_time: str, body: bytes = b"x") -> Path:
    content = d / f"{sid}.{ext}"
    content.write_bytes(body)
    (d / f"{sid}.json").write_text(json.dumps({
        "id": sid, "title": title, "type": ext, "size": len(body),
        "tags": [], "source_url": "", "upload_time": upload_time,
    }))
    return content


@pytest.mark.asyncio
async def test_lists_uploaded_files_newest_first_with_real_paths(tmp_path):
    d = tmp_path / "default"
    d.mkdir()
    older = _write_source(d, "aaa11111", "brief.pdf", "pdf", "2026-12-01T10:00:00+00:00", b"12345")
    newer = _write_source(d, "bbb22222", "notes.md", "md", "2026-12-05T10:00:00+00:00")
    # A pasted link is a source, not an upload, so it stays out.
    (d / "ccc33333.txt").write_text("page text")
    (d / "ccc33333.json").write_text(json.dumps({
        "id": "ccc33333", "title": "https://example.com", "type": "url",
        "size": 9, "tags": [], "source_url": "https://example.com",
        "upload_time": "2026-12-06T10:00:00+00:00",
    }))

    with patch("services.source_library.SOURCES_BASE", tmp_path):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.get("/api/files/uploads")

    assert resp.status_code == 200
    files = resp.json()["files"]
    assert [f["name"] for f in files] == ["notes.md", "brief.pdf"]
    assert files[0]["id"] == "bbb22222"
    assert files[0]["path"] == str(newer)
    assert files[1]["path"] == str(older)
    assert files[1]["size"] == 5
    assert files[1]["mime_type"] == "application/pdf"
    assert files[1]["modified_at"] == "2026-12-01T10:00:00+00:00"


@pytest.mark.asyncio
async def test_returns_empty_list_when_nothing_uploaded(tmp_path):
    with patch("services.source_library.SOURCES_BASE", tmp_path / "missing"):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.get("/api/files/uploads")
    assert resp.status_code == 200
    assert resp.json() == {"files": []}


@pytest.mark.asyncio
async def test_skips_sidecar_whose_file_is_gone(tmp_path):
    d = tmp_path / "default"
    d.mkdir()
    (d / "ddd44444.json").write_text(json.dumps({
        "id": "ddd44444", "title": "gone.pdf", "type": "pdf", "size": 1,
        "tags": [], "source_url": "", "upload_time": "2026-12-01T10:00:00+00:00",
    }))
    with patch("services.source_library.SOURCES_BASE", tmp_path):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.get("/api/files/uploads")
    assert resp.json() == {"files": []}
