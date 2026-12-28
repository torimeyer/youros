"""Tests for safe local file preview endpoints (/api/chat/preview and /api/chat/preview/raw)."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch
from urllib.parse import quote

import pytest

from services.remote_access import (
    REMOTE_REQUEST_CTX,
    is_remote_http_route_allowed,
)


def _patch_roots(workspace: Path, home_dir: Path, youros_dir: Path):
    """Patch workspace root, home directory, and youros_home for isolated tests."""
    return (
        patch("routers.chat_preview._get_workspace_root", return_value=workspace),
        patch("routers.chat_preview.youros_home", return_value=youros_dir),
        patch("routers.chat_preview.Path.home", return_value=home_dir),
    )


@pytest.mark.asyncio
async def test_preview_markdown_relative_and_file_uri_with_line_anchor(client, tmp_path):
    workspace = tmp_path / "ws"
    home_dir = tmp_path / "home"
    youros_dir = home_dir / ".youros"
    workspace.mkdir()
    youros_dir.mkdir(parents=True)

    doc = workspace / "notes.md"
    doc.write_text("# Hello\n\nLine 2\n", encoding="utf-8")

    p1, p2, p3 = _patch_roots(workspace, home_dir, youros_dir)
    with p1, p2, p3:
        # Relative path
        resp = await client.get("/api/chat/preview", params={"path": "notes.md"})
        assert resp.status_code == 200
        data = resp.json()
        assert data["kind"] == "markdown"
        assert data["name"] == "notes.md"
        assert data["path"] == str(doc.resolve())
        assert data["content"] == "# Hello\n\nLine 2\n"
        assert data["truncated"] is False

        # file:// prefix + #L10-L20 line anchor
        uri = f"file://{doc.resolve()}#L10-L20"
        resp2 = await client.get("/api/chat/preview", params={"path": uri})
        assert resp2.status_code == 200
        data2 = resp2.json()
        assert data2["kind"] == "markdown"
        assert data2["name"] == "notes.md"
        assert data2["content"] == "# Hello\n\nLine 2\n"
        assert data2["truncated"] is False

        # Single line anchor #L5
        uri_single = f"file://{doc.resolve()}#L5"
        resp3 = await client.get("/api/chat/preview", params={"path": uri_single})
        assert resp3.status_code == 200
        assert resp3.json()["name"] == "notes.md"


@pytest.mark.asyncio
async def test_preview_text_truncation_at_512kb(client, tmp_path):
    workspace = tmp_path / "ws"
    home_dir = tmp_path / "home"
    youros_dir = home_dir / ".youros"
    workspace.mkdir()
    youros_dir.mkdir(parents=True)

    big_txt = workspace / "big.txt"
    big_txt.write_bytes(b"a" * (512 * 1024 + 100))

    p1, p2, p3 = _patch_roots(workspace, home_dir, youros_dir)
    with p1, p2, p3:
        resp = await client.get("/api/chat/preview", params={"path": "big.txt"})

    assert resp.status_code == 200
    data = resp.json()
    assert data["kind"] == "text"
    assert data["name"] == "big.txt"
    assert data["truncated"] is True
    assert len(data["content"].encode("utf-8")) == 512 * 1024


@pytest.mark.asyncio
async def test_preview_allowed_extra_roots(client, tmp_path, monkeypatch):
    from unittest.mock import AsyncMock
    from routers import projects as projects_router

    workspace = tmp_path / "ws"
    home_dir = tmp_path / "home"
    youros_dir = home_dir / ".youros"
    youros_plans = youros_dir / "plans"
    youros_specs = youros_dir / "specs"
    youros_research = youros_dir / "research"
    youros_journal = youros_dir / "journal"
    claude_dir = home_dir / ".claude"
    brain_dir = home_dir / ".gemini" / "antigravity" / "brain" / "conv-1"
    codex_dir = home_dir / ".codex"
    desktop_dir = home_dir / "Desktop"
    other_repo = tmp_path / "other-repo"
    other_repo_plans = other_repo / "plans"
    evil_repo = tmp_path / "evil-repo"
    outside_plans = tmp_path / "outside_plans"

    for d in (
        workspace,
        youros_plans,
        youros_specs,
        youros_research,
        youros_journal,
        claude_dir,
        brain_dir,
        codex_dir,
        desktop_dir,
        other_repo_plans,
        evil_repo,
        outside_plans,
    ):
        d.mkdir(parents=True)
    (evil_repo / "plans").symlink_to(outside_plans)

    allowed_files = [
        youros_plans / "plan.md",
        youros_specs / "spec.md",
        youros_research / "notes.md",
        claude_dir / "note.md",
        brain_dir / "artifact.markdown",
        codex_dir / "summary.txt",
        other_repo_plans / "repo-plan.md",
    ]
    blocked_files = [
        youros_dir / "root-note.md",
        youros_journal / "private.md",
        desktop_dir / "demo.png",
        outside_plans / "leaked.md",
    ]
    for f in allowed_files + blocked_files:
        f.write_bytes(b"sample")

    monkeypatch.setattr(
        projects_router,
        "list_git_repos",
        AsyncMock(
            return_value={
                "repos": [
                    {"name": "other-repo", "path": str(other_repo), "canonical_repo_path": str(other_repo)},
                    {"name": "evil-repo", "path": str(evil_repo), "canonical_repo_path": str(evil_repo)},
                ]
            }
        ),
    )

    p1, p2, p3 = _patch_roots(workspace, home_dir, youros_dir)
    with p1, p2, p3:
        for f in allowed_files:
            resp = await client.get("/api/chat/preview", params={"path": str(f)})
            assert resp.status_code == 200, f"Expected 200 for {f}, got {resp.status_code}: {resp.text}"
        for f in blocked_files:
            resp = await client.get("/api/chat/preview", params={"path": str(f)})
            assert resp.status_code == 403, f"Expected 403 for {f}, got {resp.status_code}: {resp.text}"
        # Symlinked plans/ folder escaping evil_repo must also be rejected
        resp_evil = await client.get(
            "/api/chat/preview", params={"path": str(evil_repo / "plans" / "leaked.md")}
        )
        assert resp_evil.status_code == 403


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "filename,expected_kind,expected_mime,payload",
    [
        ("photo.png", "image", "image/png", b"\x89PNG\r\n\x1a\nfake"),
        ("clip.mp4", "video", "video/mp4", b"\x00\x00\x00\x18ftypmp42fakevideo"),
        ("doc.pdf", "pdf", "application/pdf", b"%PDF-1.4\n%fake\n"),
    ],
)
async def test_preview_binary_metadata_and_raw_streaming(
    client, tmp_path, filename, expected_kind, expected_mime, payload
):
    workspace = tmp_path / "ws"
    home_dir = tmp_path / "home"
    youros_dir = home_dir / ".youros"
    workspace.mkdir()
    youros_dir.mkdir(parents=True)

    target = workspace / filename
    target.write_bytes(payload)

    p1, p2, p3 = _patch_roots(workspace, home_dir, youros_dir)
    with p1, p2, p3:
        meta_resp = await client.get("/api/chat/preview", params={"path": str(target)})
        assert meta_resp.status_code == 200
        meta = meta_resp.json()
        assert meta["kind"] == expected_kind
        assert meta["name"] == filename
        assert meta["path"] == str(target.resolve())
        assert meta["raw_url"] == f"/api/chat/preview/raw?path={quote(str(target.resolve()), safe='')}"

        raw_resp = await client.get(meta["raw_url"])
        assert raw_resp.status_code == 200
        assert raw_resp.content == payload
        assert raw_resp.headers["content-type"].startswith(expected_mime)
        assert raw_resp.headers["x-content-type-options"] == "nosniff"
        assert raw_resp.headers["content-disposition"] == "inline"

        # Verify Range header support on /raw for video seeking
        if expected_kind == "video":
            range_resp = await client.get(meta["raw_url"], headers={"Range": "bytes=0-7"})
            assert range_resp.status_code == 206
            assert range_resp.content == payload[:8]
            assert range_resp.headers["x-content-type-options"] == "nosniff"


@pytest.mark.asyncio
async def test_preview_raw_rejects_text_files(client, tmp_path):
    workspace = tmp_path / "ws"
    home_dir = tmp_path / "home"
    youros_dir = home_dir / ".youros"
    workspace.mkdir()
    youros_dir.mkdir(parents=True)

    doc = workspace / "readme.md"
    doc.write_text("# hi", encoding="utf-8")

    p1, p2, p3 = _patch_roots(workspace, home_dir, youros_dir)
    with p1, p2, p3:
        resp = await client.get("/api/chat/preview/raw", params={"path": str(doc)})
    assert resp.status_code == 403


@pytest.mark.asyncio
async def test_preview_rejects_path_traversal(client, tmp_path):
    workspace = tmp_path / "ws"
    home_dir = tmp_path / "home"
    youros_dir = home_dir / ".youros"
    workspace.mkdir()
    youros_dir.mkdir(parents=True)

    p1, p2, p3 = _patch_roots(workspace, home_dir, youros_dir)
    with p1, p2, p3:
        resp = await client.get("/api/chat/preview", params={"path": "../../etc/passwd"})
        assert resp.status_code == 403

        raw_resp = await client.get("/api/chat/preview/raw", params={"path": "../../etc/passwd"})
        assert raw_resp.status_code == 403

        outside = tmp_path / "outside.md"
        outside.write_text("nope", encoding="utf-8")
        resp_outside = await client.get("/api/chat/preview", params={"path": str(outside)})
        assert resp_outside.status_code == 403


@pytest.mark.asyncio
async def test_preview_rejects_symlink_escaping_allowed_roots(client, tmp_path):
    workspace = tmp_path / "ws"
    home_dir = tmp_path / "home"
    youros_dir = home_dir / ".youros"
    workspace.mkdir()
    youros_dir.mkdir(parents=True)

    outside_secret = tmp_path / "outside.md"
    outside_secret.write_text("top secret outside", encoding="utf-8")
    link = workspace / "escape.md"
    link.symlink_to(outside_secret)

    outside_img = tmp_path / "outside.png"
    outside_img.write_bytes(b"\x89PNG")
    img_link = workspace / "escape.png"
    img_link.symlink_to(outside_img)

    p1, p2, p3 = _patch_roots(workspace, home_dir, youros_dir)
    with p1, p2, p3:
        resp = await client.get("/api/chat/preview", params={"path": str(link)})
        assert resp.status_code == 403

        raw_resp = await client.get("/api/chat/preview/raw", params={"path": str(img_link)})
        assert raw_resp.status_code == 403


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "filename",
    [
        ".env",
        ".env.local",
        "credentials.json",
        "my_credentials.txt",
        "id_rsa.pem",
        "id_ed25519",
        "api_token.md",
        "client_secret.txt",
        "tls.key",
        "bundle.p12",
        "auth.json",
        "chatgpt_sign_in.json",
        "settings.json",
    ],
)
async def test_preview_rejects_secret_files(client, tmp_path, filename):
    workspace = tmp_path / "ws"
    home_dir = tmp_path / "home"
    youros_dir = home_dir / ".youros"
    workspace.mkdir()
    youros_dir.mkdir(parents=True)

    secret_file = workspace / filename
    secret_file.write_text("SUPER_SECRET=1", encoding="utf-8")

    p1, p2, p3 = _patch_roots(workspace, home_dir, youros_dir)
    with p1, p2, p3:
        resp = await client.get("/api/chat/preview", params={"path": str(secret_file)})
        assert resp.status_code == 403

        raw_resp = await client.get("/api/chat/preview/raw", params={"path": str(secret_file)})
        assert raw_resp.status_code == 403


@pytest.mark.asyncio
@pytest.mark.parametrize("filename", ["script.py", "run.sh", "data.sqlite", "config.json"])
async def test_preview_rejects_unsupported_extensions(client, tmp_path, filename):
    workspace = tmp_path / "ws"
    home_dir = tmp_path / "home"
    youros_dir = home_dir / ".youros"
    workspace.mkdir()
    youros_dir.mkdir(parents=True)

    target = workspace / filename
    target.write_text("print(1)", encoding="utf-8")

    p1, p2, p3 = _patch_roots(workspace, home_dir, youros_dir)
    with p1, p2, p3:
        resp = await client.get("/api/chat/preview", params={"path": str(target)})
        assert resp.status_code == 403
        assert "Unsupported preview file type" in resp.json()["detail"]


@pytest.mark.asyncio
async def test_preview_missing_file_returns_404(client, tmp_path):
    workspace = tmp_path / "ws"
    home_dir = tmp_path / "home"
    youros_dir = home_dir / ".youros"
    workspace.mkdir()
    youros_dir.mkdir(parents=True)

    p1, p2, p3 = _patch_roots(workspace, home_dir, youros_dir)
    with p1, p2, p3:
        resp = await client.get("/api/chat/preview", params={"path": "does-not-exist.md"})
        assert resp.status_code == 404

        raw_resp = await client.get("/api/chat/preview/raw", params={"path": "does-not-exist.png"})
        assert raw_resp.status_code == 404


@pytest.mark.asyncio
async def test_preview_blocks_remote_view_and_interact_phones(client, tmp_path):
    # Middleware-level remote route policy matches live_chats: only 'control' allowed.
    for path in ("/api/chat/preview", "/api/chat/preview/raw"):
        assert is_remote_http_route_allowed("GET", path, "view") is False
        assert is_remote_http_route_allowed("GET", path, "interact") is False
        assert is_remote_http_route_allowed("GET", path, "control") is True

    # Handler-level defense-in-depth check via REMOTE_REQUEST_CTX.
    workspace = tmp_path / "ws"
    home_dir = tmp_path / "home"
    youros_dir = home_dir / ".youros"
    workspace.mkdir()
    youros_dir.mkdir(parents=True)

    doc = workspace / "plan.md"
    doc.write_text("# Plan", encoding="utf-8")
    img = workspace / "img.png"
    img.write_bytes(b"\x89PNG")

    p1, p2, p3 = _patch_roots(workspace, home_dir, youros_dir)
    with p1, p2, p3:
        for perm in ("view", "interact"):
            tok = REMOTE_REQUEST_CTX.set({"is_remote": True, "permission": perm})
            try:
                resp = await client.get("/api/chat/preview", params={"path": str(doc)})
                assert resp.status_code == 403
                raw_resp = await client.get("/api/chat/preview/raw", params={"path": str(img)})
                assert raw_resp.status_code == 403
            finally:
                REMOTE_REQUEST_CTX.reset(tok)

        tok = REMOTE_REQUEST_CTX.set({"is_remote": True, "permission": "control"})
        try:
            resp = await client.get("/api/chat/preview", params={"path": str(doc)})
            assert resp.status_code == 200
            raw_resp = await client.get("/api/chat/preview/raw", params={"path": str(img)})
            assert raw_resp.status_code == 200
        finally:
            REMOTE_REQUEST_CTX.reset(tok)


@pytest.mark.asyncio
async def test_antigravity_artifacts_returns_task_and_plan_and_preview_allows_them(client, tmp_path):
    workspace = tmp_path / "ws"
    home_dir = tmp_path / "home"
    youros_dir = home_dir / ".youros"
    session_id = "12345678-1234-4abc-8def-1234567890ab"
    session_dir = home_dir / ".gemini" / "antigravity" / "brain" / session_id
    workspace.mkdir()
    youros_dir.mkdir(parents=True)
    session_dir.mkdir(parents=True)

    task_file = session_dir / "task.md"
    plan_file = session_dir / "implementation_plan.md"
    task_file.write_text("# Tasks\n- [x] Done\n", encoding="utf-8")
    plan_file.write_text("# Plan\nShip it.\n", encoding="utf-8")

    p1, p2, p3 = _patch_roots(workspace, home_dir, youros_dir)
    with p1, p2, p3:
        resp = await client.get(
            "/api/chat/antigravity-artifacts", params={"session_id": session_id}
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["artifacts"] == [
            {
                "path": str(task_file.resolve()),
                "name": "task.md",
                "label": "Task",
                "kind": "markdown",
            },
            {
                "path": str(plan_file.resolve()),
                "name": "implementation_plan.md",
                "label": "Plan",
                "kind": "markdown",
            },
        ]

        # Confirm /api/chat/preview allows every returned artifact path.
        for artifact in data["artifacts"]:
            preview_resp = await client.get(
                "/api/chat/preview", params={"path": artifact["path"]}
            )
            assert preview_resp.status_code == 200
            preview = preview_resp.json()
            assert preview["kind"] == "markdown"
            assert preview["name"] == artifact["name"]
            assert preview["content"]


@pytest.mark.asyncio
async def test_antigravity_artifacts_missing_session_returns_empty_list(client, tmp_path):
    workspace = tmp_path / "ws"
    home_dir = tmp_path / "home"
    youros_dir = home_dir / ".youros"
    workspace.mkdir()
    youros_dir.mkdir(parents=True)

    p1, p2, p3 = _patch_roots(workspace, home_dir, youros_dir)
    with p1, p2, p3:
        resp = await client.get(
            "/api/chat/antigravity-artifacts",
            params={"session_id": "missing-session-12345"},
        )
    assert resp.status_code == 200
    assert resp.json() == {"artifacts": []}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "bad_id",
    [
        "../outside",
        "../../etc/passwd",
        "valid1234/sub",
        "short",
        "has space 1234",
        "a" * 129,
    ],
)
async def test_antigravity_artifacts_rejects_invalid_and_traversal_session_ids(
    client, tmp_path, bad_id
):
    workspace = tmp_path / "ws"
    home_dir = tmp_path / "home"
    youros_dir = home_dir / ".youros"
    workspace.mkdir()
    youros_dir.mkdir(parents=True)

    p1, p2, p3 = _patch_roots(workspace, home_dir, youros_dir)
    with p1, p2, p3:
        resp = await client.get(
            "/api/chat/antigravity-artifacts", params={"session_id": bad_id}
        )
    assert resp.status_code == 400


@pytest.mark.asyncio
async def test_antigravity_artifacts_skips_symlinks_escaping_session_dir(client, tmp_path):
    workspace = tmp_path / "ws"
    home_dir = tmp_path / "home"
    youros_dir = home_dir / ".youros"
    session_id = "abcdef12-3456-7890-abcd-ef1234567890"
    session_dir = home_dir / ".gemini" / "antigravity" / "brain" / session_id
    workspace.mkdir()
    youros_dir.mkdir(parents=True)
    session_dir.mkdir(parents=True)

    outside = tmp_path / "outside.md"
    outside.write_text("secret", encoding="utf-8")
    (session_dir / "task.md").symlink_to(outside)

    plan_file = session_dir / "implementation_plan.md"
    plan_file.write_text("# Safe Plan", encoding="utf-8")

    p1, p2, p3 = _patch_roots(workspace, home_dir, youros_dir)
    with p1, p2, p3:
        resp = await client.get(
            "/api/chat/antigravity-artifacts", params={"session_id": session_id}
        )
    assert resp.status_code == 200
    assert resp.json() == {
        "artifacts": [
            {
                "path": str(plan_file.resolve()),
                "name": "implementation_plan.md",
                "label": "Plan",
                "kind": "markdown",
            }
        ]
    }
