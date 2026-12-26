"""Regression tests for Anthropic API-key chat tool guardrails.

Covers:
1. Filtering external integration tools in chat_providers based on Settings'
   per-integration ``allowed_in_chat`` flag.
2. Removal of leftover iMessage send/read tools from TOOL_DEFINITIONS,
   execute_tool dispatch, and the system prompt.
3. Workspace + allowed user-subdir scoping and strict secret denylist in
   ``_read_file``.
4. Approval gating (preview first, execute only with a server-issued
   approval id the user approved in the app) for ``run_command``
   (non-read-only) and ``send_email``.
5. SSRF protection in ``_web_fetch`` blocking private, loopback, link-local,
   IPv6 ULA, DNS rebinding, and redirects to internal addresses.
"""

from __future__ import annotations

import os
import socket
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from services.tool_executor import TOOL_DEFINITIONS, execute_tool


def _make_text_block(text: str):
    return SimpleNamespace(type="text", text=text)


def _make_tool_use_block(tool_id: str, name: str, input_data: dict):
    return SimpleNamespace(type="tool_use", id=tool_id, name=name, input=input_data)


def _make_response(content_blocks, stop_reason="end_turn", input_tokens=20, output_tokens=10):
    return SimpleNamespace(
        content=content_blocks,
        stop_reason=stop_reason,
        usage=SimpleNamespace(input_tokens=input_tokens, output_tokens=output_tokens),
    )


class _FakeWebSocket:
    def __init__(self):
        self.messages: list[dict] = []

    async def send_json(self, data: dict):
        self.messages.append(data)


EXTERNAL_TOOL_NAMES = {
    "search_github",
    "get_calendar_events",
    "create_calendar_event",
    "send_email",
    "delete_emails",
    "search_gmail",
    "upload_to_drive",
    "search_drive",
    "search_slack",
    "search_jira",
}


# ---------------------------------------------------------------------------
# 1. External tool filtering in chat_providers.agent_anthropic
# ---------------------------------------------------------------------------


class TestExternalToolFiltering:
    @pytest.fixture(autouse=True)
    def _no_accounts_connected(self):
        """Pin every integration to disconnected so results never depend on
        tokens left behind by other tests or on this machine. Tests that need
        a connection patch it again inside the test."""
        with (
            patch("services.google_auth.is_authenticated", return_value=False),
            patch("services.slack.is_connected", return_value=False),
            patch("services.atlassian.is_connected", return_value=False),
            patch("services.github.is_connected", return_value=False),
        ):
            yield

    @pytest.mark.asyncio
    async def test_external_tools_excluded_by_default(self):
        from services.chat_providers import ChatService

        service = ChatService()
        ws = _FakeWebSocket()
        mock_client = MagicMock()
        mock_client.messages.create = AsyncMock(
            return_value=_make_response([_make_text_block("Hello")])
        )

        with (
            patch("services.chat_providers._resolve_chat_backend", new=AsyncMock(return_value="anthropic_api")),
            patch("services.chat_providers.settings_store") as mock_settings,
            patch("services.chat_providers.anthropic.AsyncAnthropic", return_value=mock_client),
        ):
            mock_settings.get.side_effect = lambda key, default=None: (
                "sk-test" if key == "anthropic_api_key"
                else [] if key == "mcp_servers"
                else default
            )
            await service.agent_anthropic([{"role": "user", "content": "hi"}], ws)

        sent_tools = mock_client.messages.create.call_args.kwargs["tools"]
        sent_names = {t["name"] for t in sent_tools}
        assert "read_file" in sent_names
        assert "list_tasks" in sent_names
        assert sent_names.isdisjoint(EXTERNAL_TOOL_NAMES)

    @pytest.mark.asyncio
    async def test_external_tools_excluded_when_allowed_in_chat_false_or_absent(self):
        from services.chat_providers import ChatService

        service = ChatService()
        ws = _FakeWebSocket()
        mock_client = MagicMock()
        mock_client.messages.create = AsyncMock(
            return_value=_make_response([_make_text_block("Hello")])
        )

        servers = [
            {"name": "GitHub", "allowed_in_chat": False},
            {"name": "Slack"},
            {"name": "Google Calendar", "allowed_in_chat": False},
            {"name": "Gmail", "allowed_in_chat": False},
            {"name": "Google Drive"},
            {"name": "Jira", "allowed_in_chat": False},
        ]
        with (
            patch("services.chat_providers._resolve_chat_backend", new=AsyncMock(return_value="anthropic_api")),
            patch("services.chat_providers.settings_store") as mock_settings,
            patch("services.chat_providers.anthropic.AsyncAnthropic", return_value=mock_client),
        ):
            mock_settings.get.side_effect = lambda key, default=None: (
                "sk-test" if key == "anthropic_api_key"
                else servers if key == "mcp_servers"
                else default
            )
            await service.agent_anthropic([{"role": "user", "content": "hi"}], ws)

        sent_names = {t["name"] for t in mock_client.messages.create.call_args.kwargs["tools"]}
        assert sent_names.isdisjoint(EXTERNAL_TOOL_NAMES)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "connected,expected_included",
        [
            ("github", {"search_github"}),
            ("slack", {"search_slack"}),
            ("google_calendar", {"get_calendar_events", "create_calendar_event", "upload_to_drive", "search_drive"}),
            ("gmail", {"send_email", "delete_emails", "search_gmail", "upload_to_drive", "search_drive"}),
            ("google_drive", {"upload_to_drive", "search_drive"}),
            ("jira", {"search_jira"}),
        ],
    )
    async def test_only_allowed_integration_tools_included(self, connected, expected_included):
        """Built-in integration tools follow the real account connection
        (not an MCP server name)."""
        from services.chat_providers import ChatService

        service = ChatService()
        ws = _FakeWebSocket()
        mock_client = MagicMock()
        mock_client.messages.create = AsyncMock(
            return_value=_make_response([_make_text_block("Ok")])
        )

        google = connected in ("google_calendar", "gmail", "google_drive")
        with (
            patch("services.chat_providers._resolve_chat_backend", new=AsyncMock(return_value="anthropic_api")),
            patch("services.chat_providers.settings_store") as mock_settings,
            patch("services.chat_providers.anthropic.AsyncAnthropic", return_value=mock_client),
            patch("services.google_auth.is_authenticated", return_value=google),
            patch("services.google_auth.has_gmail_scope", return_value=connected == "gmail"),
            patch("services.google_auth.has_calendar_scope", return_value=connected == "google_calendar"),
            patch("services.slack.is_connected", return_value=connected == "slack"),
            patch("services.atlassian.is_connected", return_value=connected == "jira"),
            patch("services.github.is_connected", return_value=connected == "github"),
        ):
            mock_settings.get.side_effect = lambda key, default=None: (
                "sk-test" if key == "anthropic_api_key"
                else [] if key == "mcp_servers"
                else default
            )
            await service.agent_anthropic([{"role": "user", "content": "hi"}], ws)

        sent_names = {t["name"] for t in mock_client.messages.create.call_args.kwargs["tools"]}
        assert expected_included.issubset(sent_names)
        disallowed = EXTERNAL_TOOL_NAMES - expected_included
        assert sent_names.isdisjoint(disallowed)

    @pytest.mark.asyncio
    async def test_beta_mcp_call_also_filters_external_tool_definitions(self):
        from services.chat_providers import ChatService

        service = ChatService()
        ws = _FakeWebSocket()
        mock_client = MagicMock()
        mock_client.beta.messages.create = AsyncMock(
            return_value=_make_response([_make_text_block("Ok")])
        )

        servers = [
            {"name": "stitch", "url": "https://stitch.example.com", "enabled": True, "allowed_in_chat": True},
        ]
        with (
            patch("services.chat_providers._resolve_chat_backend", new=AsyncMock(return_value="anthropic_api")),
            patch("services.chat_providers.settings_store") as mock_settings,
            patch("services.chat_providers.anthropic.AsyncAnthropic", return_value=mock_client),
        ):
            mock_settings.get.side_effect = lambda key, default=None: (
                "sk-test" if key == "anthropic_api_key"
                else servers if key == "mcp_servers"
                else default
            )
            await service.agent_anthropic([{"role": "user", "content": "hi"}], ws)

        sent_names = {t["name"] for t in mock_client.beta.messages.create.call_args.kwargs["tools"]}
        assert sent_names.isdisjoint(EXTERNAL_TOOL_NAMES)

    @pytest.mark.asyncio
    async def test_disallowed_external_tool_blocked_at_execution_dispatch(self):
        from services.chat_providers import ChatService

        service = ChatService()
        ws = _FakeWebSocket()
        mock_client = MagicMock()
        first = _make_response(
            [_make_tool_use_block("toolu_bad", "search_slack", {"query": "secrets"})],
            stop_reason="tool_use",
        )
        second = _make_response([_make_text_block("Not allowed")])
        mock_client.messages.create = AsyncMock(side_effect=[first, second])

        with (
            patch("services.chat_providers._resolve_chat_backend", new=AsyncMock(return_value="anthropic_api")),
            patch("services.chat_providers.settings_store") as mock_settings,
            patch("services.chat_providers.anthropic.AsyncAnthropic", return_value=mock_client),
            patch("services.chat_providers.execute_tool", new=AsyncMock()) as mock_exec,
        ):
            mock_settings.get.side_effect = lambda key, default=None: (
                "sk-test" if key == "anthropic_api_key"
                else [] if key == "mcp_servers"
                else default
            )
            await service.agent_anthropic([{"role": "user", "content": "search slack"}], ws)

        mock_exec.assert_not_awaited()
        tool_results = [m for m in ws.messages if m.get("type") == "tool_result"]
        assert len(tool_results) == 1
        assert "not allowed" in tool_results[0]["data"]["result"].lower()


# ---------------------------------------------------------------------------
# 2. iMessage tool removal
# ---------------------------------------------------------------------------


class TestIMessageToolRemoval:
    def test_imessage_tools_not_in_tool_definitions(self):
        names = {t["name"] for t in TOOL_DEFINITIONS}
        assert "send_imessage" not in names
        assert "search_imessage" not in names

    @pytest.mark.asyncio
    async def test_imessage_tools_rejected_by_execute_tool(self):
        send_res = await execute_tool("send_imessage", {"recipient": "+15551234567", "text": "hi"})
        search_res = await execute_tool("search_imessage", {"query": "hello"})
        assert "Unknown tool" in send_res
        assert "Unknown tool" in search_res

    def test_system_prompt_does_not_mention_send_imessage(self):
        from services.chat_providers import _system_prompt

        prompt = _system_prompt()
        assert "send_imessage" not in prompt


# ---------------------------------------------------------------------------
# 3. _read_file workspace scoping and secret denylist
# ---------------------------------------------------------------------------


class TestReadFileGuardrails:
    @pytest.mark.asyncio
    async def test_blocks_arbitrary_absolute_path(self, tmp_path, monkeypatch):
        monkeypatch.setattr("config.PROJECT_ROOT", tmp_path)
        monkeypatch.setattr("services.tool_executor.WORKSPACE", tmp_path)
        monkeypatch.setenv("YOUROS_HOME", str(tmp_path / ".youros"))

        result = await execute_tool("read_file", {"path": "/etc/hosts"})
        assert "Error" in result
        assert "localhost" not in result

    @pytest.mark.asyncio
    async def test_blocks_file_uri_outside_workspace(self, tmp_path, monkeypatch):
        monkeypatch.setattr("config.PROJECT_ROOT", tmp_path)
        monkeypatch.setattr("services.tool_executor.WORKSPACE", tmp_path)
        monkeypatch.setenv("YOUROS_HOME", str(tmp_path / ".youros"))

        result = await execute_tool("read_file", {"path": "file:///etc/hosts"})
        assert "Error" in result
        assert "localhost" not in result

    @pytest.mark.asyncio
    async def test_blocks_tilde_path_outside_allowed_dirs(self, tmp_path, monkeypatch):
        workspace = tmp_path / "repo"
        workspace.mkdir()
        fake_home = tmp_path / "home"
        fake_home.mkdir()
        secret_note = fake_home / "private_notes.txt"
        secret_note.write_text("TOP_SECRET_NOTE")

        monkeypatch.setattr("config.PROJECT_ROOT", workspace)
        monkeypatch.setattr("services.tool_executor.WORKSPACE", workspace)
        monkeypatch.setenv("HOME", str(fake_home))
        monkeypatch.setenv("YOUROS_HOME", str(fake_home / ".youros"))

        result = await execute_tool("read_file", {"path": "~/private_notes.txt"})
        assert "Error" in result
        assert "TOP_SECRET_NOTE" not in result

    @pytest.mark.asyncio
    @pytest.mark.parametrize("subdir", ["specs", "drafts", "files"])
    async def test_allows_youros_allowed_subdirs(self, tmp_path, monkeypatch, subdir):
        workspace = tmp_path / "repo"
        workspace.mkdir()
        youros_dir = tmp_path / ".youros"
        target_dir = youros_dir / subdir
        target_dir.mkdir(parents=True)
        doc = target_dir / "note.md"
        doc.write_text(f"hello from {subdir}")

        monkeypatch.setattr("config.PROJECT_ROOT", workspace)
        monkeypatch.setattr("services.tool_executor.WORKSPACE", workspace)
        monkeypatch.setenv("YOUROS_HOME", str(youros_dir))

        result = await execute_tool("read_file", {"path": str(doc)})
        assert f"hello from {subdir}" in result

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "rel_path",
        [
            ".env",
            ".env.local",
            ".env.production",
            "api/.env",
            ".ssh/id_rsa",
            ".aws/credentials",
            ".gnupg/secring.gpg",
            "settings.json",
            "google_token.json",
            "slack_token.json",
            "client_credentials.json",
            "server.key",
            "cert.pem",
            ".git/config",
            "Library/Messages/chat.db",
        ],
    )
    async def test_blocks_secret_denylist_even_inside_workspace(self, tmp_path, monkeypatch, rel_path):
        workspace = tmp_path / "repo"
        secret_file = workspace / rel_path
        secret_file.parent.mkdir(parents=True, exist_ok=True)
        secret_file.write_text("SUPER_SECRET_VALUE")

        monkeypatch.setattr("config.PROJECT_ROOT", workspace)
        monkeypatch.setattr("services.tool_executor.WORKSPACE", workspace)
        monkeypatch.setenv("YOUROS_HOME", str(tmp_path / ".youros"))

        result = await execute_tool("read_file", {"path": str(secret_file)})
        assert "Error" in result
        assert "SUPER_SECRET_VALUE" not in result

    @pytest.mark.asyncio
    async def test_blocks_youros_settings_json(self, tmp_path, monkeypatch):
        workspace = tmp_path / "repo"
        workspace.mkdir()
        youros_dir = tmp_path / ".youros"
        youros_dir.mkdir()
        settings_file = youros_dir / "settings.json"
        settings_file.write_text('{"anthropic_api_key": "sk-ant-secret"}')

        monkeypatch.setattr("config.PROJECT_ROOT", workspace)
        monkeypatch.setattr("services.tool_executor.WORKSPACE", workspace)
        monkeypatch.setenv("YOUROS_HOME", str(youros_dir))

        result = await execute_tool("read_file", {"path": str(settings_file)})
        assert "Error" in result
        assert "sk-ant-secret" not in result

    @pytest.mark.asyncio
    async def test_blocks_symlink_pointing_to_secret_file(self, tmp_path, monkeypatch):
        workspace = tmp_path / "repo"
        workspace.mkdir()
        env_file = workspace / ".env"
        env_file.write_text("API_KEY=leaked")
        link = workspace / "harmless.txt"
        link.symlink_to(env_file)

        monkeypatch.setattr("config.PROJECT_ROOT", workspace)
        monkeypatch.setattr("services.tool_executor.WORKSPACE", workspace)
        monkeypatch.setenv("YOUROS_HOME", str(tmp_path / ".youros"))

        result = await execute_tool("read_file", {"path": str(link)})
        assert "Error" in result
        assert "leaked" not in result


# ---------------------------------------------------------------------------
# 4. Confirmation gating for run_command and send_email
# ---------------------------------------------------------------------------


class TestConfirmationGating:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "cmd",
        [
            "rm -rf /tmp/something",
            "curl https://example.com",
            "python3 -c 'print(123)'",
            "cat .env",
            "echo $HOME",
            "ls ; whoami",
            "ls && id",
            "pwd | cat",
            "echo hi > /tmp/out.txt",
        ],
    )
    async def test_run_command_requires_confirmation_for_non_readonly(self, cmd):
        with patch("services.tool_executor.asyncio.create_subprocess_shell") as mock_shell:
            result = await execute_tool("run_command", {"command": cmd})

        mock_shell.assert_not_called()
        assert "approval_id" in result

    @pytest.mark.asyncio
    async def test_run_command_allows_safe_readonly_without_confirm(self):
        result = await execute_tool("run_command", {"command": "echo safe_output"})
        assert "safe_output" in result
        assert "Exit code: 0" in result

    @pytest.mark.asyncio
    async def test_run_command_executes_when_confirmed(self):
        from services import tool_approvals

        cmd = 'python3 -c "print(42)"'
        aid = tool_approvals.request_approval("run_command", {"command": cmd})
        assert tool_approvals.approve(aid)
        result = await execute_tool(
            "run_command",
            {"command": cmd, "approval_id": aid},
        )
        assert "42" in result
        assert "Exit code: 0" in result

    @pytest.mark.asyncio
    async def test_send_email_requires_confirmation_by_default(self):
        fake_service = MagicMock()
        with (
            patch("services.google_auth.is_authenticated", return_value=True),
            patch("services.gmail_reply.has_send_scope", return_value=True),
            patch("services.gmail_reply._build_gmail_service", return_value=fake_service) as mock_build,
        ):
            result = await execute_tool(
                "send_email",
                {
                    "to": "alice@example.com",
                    "subject": "Quarterly Update",
                    "body": "Hello Alice",
                },
            )

        mock_build.assert_not_called()
        assert "approval_id" in result
        assert "alice@example.com" in result
        assert "Quarterly Update" in result

    @pytest.mark.asyncio
    async def test_send_email_sends_when_confirmed(self):
        fake_service = MagicMock()
        fake_service.users.return_value.messages.return_value.send.return_value.execute.return_value = {"id": "msg1"}
        from services import tool_approvals

        aid = tool_approvals.request_approval(
            "send_email",
            {"to": "alice@example.com", "subject": "Quarterly Update", "body": "Hello Alice"},
        )
        assert tool_approvals.approve(aid)

        with (
            patch("services.google_auth.is_authenticated", return_value=True),
            patch("services.google_auth.get_email", return_value="me@example.com"),
            patch("services.gmail_reply.has_send_scope", return_value=True),
            patch("services.gmail_reply._build_gmail_service", return_value=fake_service),
        ):
            result = await execute_tool(
                "send_email",
                {
                    "to": "alice@example.com",
                    "subject": "Quarterly Update",
                    "body": "Hello Alice",
                    "approval_id": aid,
                },
            )

        assert "Email sent to alice@example.com" in result
        fake_service.users.return_value.messages.return_value.send.assert_called_once()


# ---------------------------------------------------------------------------
# 5. SSRF protection in _web_fetch
# ---------------------------------------------------------------------------


class TestWebFetchSSRF:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "url",
        [
            "http://127.0.0.1:8000/api/settings",
            "http://127.0.0.2/secret",
            "http://10.0.0.1/internal",
            "http://172.16.0.1/internal",
            "http://172.31.255.254/internal",
            "http://192.168.1.1/router",
            "http://169.254.169.254/latest/meta-data/",
            "http://[::1]:8000/api/settings",
            "http://localhost:8000/api/settings",
            "http://sub.localhost/test",
            "http://[fc00::1]/private",
            "http://[fd12:3456::1]/private",
            "http://[::ffff:127.0.0.1]:8000/api/settings",
            "file:///etc/passwd",
        ],
    )
    async def test_blocks_private_loopback_link_local_and_non_http(self, url):
        with patch("services.tool_executor.httpx.AsyncClient") as mock_client:
            result = await execute_tool("web_fetch", {"url": url})

        mock_client.assert_not_called()
        assert "blocked" in result.lower() or "not allowed" in result.lower() or "private" in result.lower()

    @pytest.mark.asyncio
    async def test_blocks_dns_resolving_to_private_ip(self):
        async def fake_getaddrinfo(host, port, *args, **kwargs):
            return [
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("169.254.169.254", 80)),
            ]

        loop = __import__("asyncio").get_running_loop()
        with (
            patch.object(loop, "getaddrinfo", side_effect=fake_getaddrinfo),
            patch("services.tool_executor.httpx.AsyncClient") as mock_client,
        ):
            result = await execute_tool("web_fetch", {"url": "http://rebind.example.com/meta"})

        mock_client.assert_not_called()
        assert "blocked" in result.lower() or "private" in result.lower()

    @pytest.mark.asyncio
    async def test_blocks_redirect_to_loopback(self):
        async def fake_getaddrinfo(host, port, *args, **kwargs):
            if host == "public.example.com":
                return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 8000))]

        redirect_resp = MagicMock()
        redirect_resp.status_code = 302
        redirect_resp.is_redirect = True
        redirect_resp.headers = {"location": "http://127.0.0.1:8000/api/settings"}
        redirect_resp.text = ""

        fake_client = MagicMock()
        fake_client.__aenter__ = AsyncMock(return_value=fake_client)
        fake_client.__aexit__ = AsyncMock(return_value=False)
        fake_client.get = AsyncMock(return_value=redirect_resp)

        loop = __import__("asyncio").get_running_loop()
        with (
            patch.object(loop, "getaddrinfo", side_effect=fake_getaddrinfo),
            patch("services.tool_executor.httpx.AsyncClient", return_value=fake_client),
        ):
            result = await execute_tool("web_fetch", {"url": "https://public.example.com/start"})

        assert fake_client.get.await_count == 1
        assert "blocked" in result.lower() or "private" in result.lower()

    @pytest.mark.asyncio
    async def test_allows_public_url(self):
        async def fake_getaddrinfo(host, port, *args, **kwargs):
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]

        ok_resp = MagicMock()
        ok_resp.status_code = 200
        ok_resp.is_redirect = False
        ok_resp.headers = {}
        ok_resp.text = "<html><body><h1>Public Page</h1></body></html>"

        fake_client = MagicMock()
        fake_client.__aenter__ = AsyncMock(return_value=fake_client)
        fake_client.__aexit__ = AsyncMock(return_value=False)
        fake_client.get = AsyncMock(return_value=ok_resp)

        loop = __import__("asyncio").get_running_loop()
        with (
            patch.object(loop, "getaddrinfo", side_effect=fake_getaddrinfo),
            patch("services.tool_executor.httpx.AsyncClient", return_value=fake_client),
        ):
            result = await execute_tool("web_fetch", {"url": "https://public.example.com/page"})

        assert "Public Page" in result
