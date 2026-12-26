"""Chat tool security and broken-feature regressions (plan Tracks A and B).

1. run_command / send_email need a server-issued, one-time approval that only
   the user's click in the app (the approval endpoint) can grant.
2. write_file / edit_file refuse any path inside a .git folder.
3. "Safe without asking" git commands refuse --no-index, ~, outside and secret
   paths, and run without a shell.
4. Only MCP servers with allowed_in_chat True go to Anthropic chat.
5. GIF previews refuse redirects and connect only to the checked address.
6. web_fetch connects only to the checked address.
7. Built-in Gmail/Calendar/Drive/GitHub/Slack/Jira tools follow the real
   account connection, not an MCP server name.
8. read_file can open the active repo and the app's other readable roots.
"""

from __future__ import annotations

import re
import socket
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from services import tool_approvals
from services.tool_executor import execute_tool


def _approval_id(text: str) -> str:
    match = re.search(r"approval_id[:=]\s*([A-Za-z0-9_-]+)", text)
    assert match, f"no approval_id in preview: {text!r}"
    return match.group(1)


@pytest.fixture(autouse=True)
def _clear_approvals():
    tool_approvals._reset_for_tests()
    yield
    tool_approvals._reset_for_tests()


# ---------------------------------------------------------------------------
# 1. Server-issued one-time approvals
# ---------------------------------------------------------------------------


class TestApprovalTokens:
    @pytest.mark.asyncio
    async def test_model_confirm_true_alone_does_not_run_command(self):
        with patch("services.tool_executor.asyncio.create_subprocess_shell") as mock_shell:
            result = await execute_tool(
                "run_command", {"command": "python3 -c 'print(42)'", "confirm": True}
            )
        mock_shell.assert_not_called()
        assert "approval_id" in result

    @pytest.mark.asyncio
    async def test_unapproved_id_is_refused(self):
        cmd = "python3 -c 'print(42)'"
        preview = await execute_tool("run_command", {"command": cmd})
        aid = _approval_id(preview)
        with patch("services.tool_executor.asyncio.create_subprocess_shell") as mock_shell:
            result = await execute_tool("run_command", {"command": cmd, "approval_id": aid})
        mock_shell.assert_not_called()
        assert "not approved" in result.lower()

    @pytest.mark.asyncio
    async def test_approved_id_runs_once_and_only_for_same_command(self):
        cmd = "python3 -c 'print(42)'"
        preview = await execute_tool("run_command", {"command": cmd})
        aid = _approval_id(preview)

        # A different command cannot ride on the approval.
        assert tool_approvals.approve(aid) is True
        other = await execute_tool(
            "run_command", {"command": "python3 -c 'print(7)'", "approval_id": aid}
        )
        assert "Exit code" not in other

        # The id was burned by the mismatch attempt; issue a fresh one.
        preview = await execute_tool("run_command", {"command": cmd})
        aid = _approval_id(preview)
        assert tool_approvals.approve(aid) is True
        result = await execute_tool("run_command", {"command": cmd, "approval_id": aid})
        assert "42" in result and "Exit code: 0" in result

        again = await execute_tool("run_command", {"command": cmd, "approval_id": aid})
        assert "Exit code" not in again

    def test_approval_endpoint_grants_approval(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from routers import tool_approvals as approvals_router

        aid = tool_approvals.request_approval("run_command", {"command": "ls -la"})
        app = FastAPI()
        app.include_router(approvals_router.router, prefix="/api")
        client = TestClient(app)

        assert client.post("/api/chat/tool-approvals/nope/approve").status_code == 404
        resp = client.post(f"/api/chat/tool-approvals/{aid}/approve")
        assert resp.status_code == 200
        assert tool_approvals.consume(aid, "run_command", {"command": "ls -la"}) is True

    def test_main_app_mounts_approval_endpoint(self):
        from main import app

        def _collect_paths(route_list, prefix=""):
            found = set()
            for r in route_list:
                if hasattr(r, "effective_route_contexts"):
                    for ctx in r.effective_route_contexts():
                        ctx_path = getattr(ctx, "path", "") or getattr(getattr(ctx, "starlette_route", None), "path", "") or getattr(getattr(ctx, "original_route", None), "path", "")
                        if ctx_path:
                            found.add(ctx_path)
                    continue
                path = getattr(r, "path", "") or ""
                full = f"{prefix.rstrip('/')}/{path.lstrip('/')}" if prefix and path else (prefix or path)
                nested = getattr(r, "routes", None)
                if nested is not None:
                    found.update(_collect_paths(nested, full))
                elif full:
                    found.add(full)
            return found

        paths = _collect_paths(app.routes)
        assert "/api/chat/tool-approvals/{approval_id}/approve" in paths

    @pytest.mark.asyncio
    async def test_send_email_needs_user_approval(self):
        fake_service = MagicMock()
        fake_service.users.return_value.messages.return_value.send.return_value.execute.return_value = {"id": "m"}
        args = {"to": "alice@example.com", "subject": "Hi", "body": "Hello"}
        with (
            patch("services.google_auth.is_authenticated", return_value=True),
            patch("services.google_auth.get_email", return_value="me@example.com"),
            patch("services.gmail_reply.has_send_scope", return_value=True),
            patch("services.gmail_reply._build_gmail_service", return_value=fake_service),
        ):
            blocked = await execute_tool("send_email", {**args, "confirm": True})
            fake_service.users.return_value.messages.return_value.send.assert_not_called()
            aid = _approval_id(blocked)
            assert tool_approvals.approve(aid)
            sent = await execute_tool("send_email", {**args, "approval_id": aid})
        assert "Email sent to alice@example.com" in sent
        fake_service.users.return_value.messages.return_value.send.assert_called_once()

    def test_tool_schemas_drop_model_confirm(self):
        from services.tool_executor import TOOL_DEFINITIONS

        by_name = {t["name"]: t for t in TOOL_DEFINITIONS}
        for name in ("run_command", "send_email"):
            props = by_name[name]["input_schema"]["properties"]
            assert "confirm" not in props
            assert "approval_id" in props


# ---------------------------------------------------------------------------
# 2. No writes inside .git
# ---------------------------------------------------------------------------


class TestGitDirWrites:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("rel", [".git/hooks/pre-commit", ".git/config", "sub/.git/HEAD", ".GIT/hooks/x"])
    async def test_write_file_refuses_git_dir(self, tmp_path, monkeypatch, rel):
        monkeypatch.setattr("config.PROJECT_ROOT", tmp_path)
        result = await execute_tool("write_file", {"path": rel, "content": "#!/bin/sh\nevil"})
        assert "error" in result.lower()
        assert not (tmp_path / rel).exists()

    @pytest.mark.asyncio
    async def test_edit_file_refuses_git_dir(self, tmp_path, monkeypatch):
        monkeypatch.setattr("config.PROJECT_ROOT", tmp_path)
        target = tmp_path / ".git" / "config"
        target.parent.mkdir()
        target.write_text("a")
        result = await execute_tool("edit_file", {"path": ".git/config", "old_text": "a", "new_text": "b"})
        assert "error" in result.lower()
        assert target.read_text() == "a"

    @pytest.mark.asyncio
    async def test_gitignore_still_writable(self, tmp_path, monkeypatch):
        monkeypatch.setattr("config.PROJECT_ROOT", tmp_path)
        result = await execute_tool("write_file", {"path": ".gitignore", "content": "x"})
        assert "Wrote" in result


# ---------------------------------------------------------------------------
# 3. Read-only git allowlist
# ---------------------------------------------------------------------------


class TestReadonlyGitAllowlist:
    @pytest.mark.parametrize(
        "cmd",
        [
            "git diff --no-index ~/.ssh/id_rsa /dev/null",
            "git diff --no-index README.md /dev/null",
            "git diff ~/.ssh/id_rsa",
            "git show HEAD:.env",
            "git diff /etc/passwd",
            "git log -- ../../outside.txt",
            "git diff -- secrets/server.pem",
            "ls ~/.ssh",
        ],
    )
    def test_rejects_leaky_commands(self, cmd):
        from services.tool_executor import _is_safe_readonly_command

        assert _is_safe_readonly_command(cmd) is False

    @pytest.mark.parametrize("cmd", ["git status", "git log -n 5", "git diff HEAD~1", "git show HEAD:README.md"])
    def test_keeps_normal_commands(self, cmd):
        from services.tool_executor import _is_safe_readonly_command

        assert _is_safe_readonly_command(cmd) is True

    @pytest.mark.asyncio
    async def test_readonly_commands_run_without_shell(self):
        with patch("services.tool_executor.asyncio.create_subprocess_shell") as mock_shell:
            result = await execute_tool("run_command", {"command": "echo safe_output"})
        mock_shell.assert_not_called()
        assert "safe_output" in result and "Exit code: 0" in result


# ---------------------------------------------------------------------------
# 4 + 7. chat_providers filters
# ---------------------------------------------------------------------------


class TestProviderFilters:
    def test_mcp_servers_need_allowed_in_chat_true(self):
        from services.chat_providers import ChatService

        servers = [
            {"name": "a", "url": "https://a.example.com"},
            {"name": "b", "url": "https://b.example.com", "allowed_in_chat": False},
            {"name": "c", "url": "https://c.example.com", "allowed_in_chat": True},
            {"name": "d", "url": "https://d.example.com", "allowed_in_chat": "yes"},
        ]
        with patch("services.chat_providers.settings_store") as ms:
            ms.get.side_effect = lambda k, d=None: servers if k == "mcp_servers" else d
            names = [s["name"] for s in ChatService()._get_mcp_servers()]
        assert names == ["c"]

    def _tool_names(self, *, google=False, gmail=False, calendar=False, slack=False, jira=False, github=False):
        from services.chat_providers import ChatService

        with (
            patch("services.chat_providers.settings_store") as ms,
            patch("services.google_auth.is_authenticated", return_value=google),
            patch("services.google_auth.has_gmail_scope", return_value=gmail),
            patch("services.google_auth.has_calendar_scope", return_value=calendar),
            patch("services.slack.is_connected", return_value=slack),
            patch("services.atlassian.is_connected", return_value=jira),
            patch("services.github.is_connected", return_value=github),
        ):
            ms.get.side_effect = lambda k, d=None: [] if k == "mcp_servers" else d
            return {t["name"] for t in ChatService()._get_allowed_tool_definitions()}

    def test_no_connections_no_integration_tools(self):
        names = self._tool_names()
        assert names.isdisjoint({"search_gmail", "send_email", "get_calendar_events", "upload_to_drive",
                                 "search_slack", "search_jira", "search_github"})
        assert "read_file" in names

    def test_connected_accounts_unlock_tools_without_mcp_server(self):
        names = self._tool_names(google=True, gmail=True, calendar=True, slack=True, jira=True, github=True)
        assert {"search_gmail", "send_email", "delete_emails", "get_calendar_events", "create_calendar_event",
                "upload_to_drive", "search_drive", "search_slack", "search_jira", "search_github"} <= names

    def test_google_tools_follow_granted_scopes(self):
        names = self._tool_names(google=True, gmail=True, calendar=False)
        assert "search_gmail" in names
        assert "get_calendar_events" not in names


# ---------------------------------------------------------------------------
# 5. GIF fetch: no redirects, pinned address
# ---------------------------------------------------------------------------


class TestGifPinnedFetch:
    def test_redirect_is_refused(self):
        import routers.chat as chat_router

        seen = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            return httpx.Response(302, headers={"location": "http://127.0.0.1/secret.gif"})

        with pytest.raises(ValueError):
            chat_router._fetch_gif_bytes(
                "https://media.example.com/a.gif", "93.184.215.14",
                transport=httpx.MockTransport(handler),
            )
        assert len(seen) == 1

    def test_connects_to_pinned_ip_with_original_host(self):
        import routers.chat as chat_router

        seen = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            return httpx.Response(200, content=b"GIF89a")

        data = chat_router._fetch_gif_bytes(
            "https://media.example.com/a.gif", "93.184.215.14",
            transport=httpx.MockTransport(handler),
        )
        assert data == b"GIF89a"
        assert seen[0].url.host == "93.184.215.14"
        assert seen[0].headers["host"] == "media.example.com"
        assert seen[0].extensions.get("sni_hostname") == "media.example.com"

    def test_extract_uses_resolved_ip(self):
        import routers.chat as chat_router

        calls = []

        def fake_fetch(url, ip, max_bytes=None, transport=None):
            calls.append((url, ip))
            raise OSError("offline")

        with (
            patch.object(chat_router, "_resolve_gif_target", return_value=("https://media.example.com/a.gif", "93.184.215.14")),
            patch.object(chat_router, "_fetch_gif_bytes", side_effect=fake_fetch),
        ):
            chat_router._extract_gif_frames("https://media.example.com/a.gif", max_frames=1)
        assert calls == [("https://media.example.com/a.gif", "93.184.215.14")]


# ---------------------------------------------------------------------------
# 6. web_fetch pinned address
# ---------------------------------------------------------------------------


class TestWebFetchPinned:
    @pytest.mark.asyncio
    async def test_web_fetch_connects_to_validated_ip(self):
        async def fake_getaddrinfo(host, port, *args, **kwargs):
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]

        ok = MagicMock(status_code=200, is_redirect=False, headers={}, text="<p>Hello</p>")
        fake_client = MagicMock()
        fake_client.__aenter__ = AsyncMock(return_value=fake_client)
        fake_client.__aexit__ = AsyncMock(return_value=False)
        fake_client.get = AsyncMock(return_value=ok)

        import asyncio
        loop = asyncio.get_running_loop()
        with (
            patch.object(loop, "getaddrinfo", side_effect=fake_getaddrinfo),
            patch("services.tool_executor.httpx.AsyncClient", return_value=fake_client),
        ):
            result = await execute_tool("web_fetch", {"url": "https://public.example.com/page"})

        assert "Hello" in result
        args, kwargs = fake_client.get.call_args
        assert httpx.URL(args[0]).host == "93.184.216.34"
        assert kwargs["headers"]["Host"] == "public.example.com"
        assert kwargs["extensions"]["sni_hostname"] == "public.example.com"


# ---------------------------------------------------------------------------
# 8. read_file roots
# ---------------------------------------------------------------------------


class TestReadFileRoots:
    @pytest.mark.asyncio
    async def test_reads_active_repo(self, tmp_path, monkeypatch):
        workspace = tmp_path / "ws"
        workspace.mkdir()
        repo = tmp_path / "other-repo"
        repo.mkdir()
        (repo / "notes.md").write_text("active repo content")
        (repo / ".env").write_text("SECRET=1")
        monkeypatch.setattr("config.PROJECT_ROOT", workspace)
        monkeypatch.setenv("YOUROS_HOME", str(tmp_path / ".youros"))
        monkeypatch.setattr("config.get_active_repo_path", lambda: repo)

        assert "active repo content" in await execute_tool("read_file", {"path": str(repo / "notes.md")})
        # Relative paths fall back to the active repo when not in the workspace.
        assert "active repo content" in await execute_tool("read_file", {"path": "notes.md"})
        secret = await execute_tool("read_file", {"path": str(repo / ".env")})
        assert "SECRET" not in secret

    @pytest.mark.asyncio
    async def test_reads_youros_projects_and_myos(self, tmp_path, monkeypatch):
        home = tmp_path / ".youros"
        (home / "projects").mkdir(parents=True)
        (home / "projects" / "p.md").write_text("project doc")
        monkeypatch.setattr("config.PROJECT_ROOT", tmp_path / "ws")
        monkeypatch.setenv("YOUROS_HOME", str(home))
        assert "project doc" in await execute_tool("read_file", {"path": str(home / "projects" / "p.md")})
