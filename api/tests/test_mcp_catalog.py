import os
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest


@pytest.fixture(autouse=True)
def _unix_commands(monkeypatch):
    """These check the command itself. test_windows_providers.py covers how
    Windows wraps it. Also mock Touch ID approval so happy-path install tests
    do not invoke the real macOS biometric prompt; dedicated Touch ID tests
    override _authenticate explicitly."""
    monkeypatch.setattr("services.cli_paths._is_windows", lambda: False)
    monkeypatch.setattr("services.native_approval.platform", "darwin")
    monkeypatch.setattr("services.native_approval._active_console", lambda: True)
    monkeypatch.setattr("services.native_approval._authenticate", lambda reason: True)


def _mock_ok_result(stdout: str = "") -> MagicMock:
    res = MagicMock()
    res.returncode = 0
    res.stdout = stdout
    res.stderr = ""
    return res


def _mock_err_result(stderr: str = "boom", stdout: str = "") -> MagicMock:
    res = MagicMock()
    res.returncode = 1
    res.stdout = stdout
    res.stderr = stderr
    return res


def _resolve_stub(name: str, *_args, **_kwargs):
    if name == "claude":
        return "/usr/local/bin/claude"
    if name == "npx":
        return "/usr/local/bin/npx"
    if name == "gh":
        return "/opt/homebrew/bin/gh"
    return None


@pytest.mark.asyncio
async def test_get_catalog_returns_all_entries(client):
    with (
        patch("routers.mcp_catalog._detect_existing_credential", return_value=None),
    ):
        resp = await client.get("/api/mcp/catalog")
    assert resp.status_code == 200
    data = resp.json()
    assert "catalog" in data
    assert "categories" in data
    assert data["categories"] == [
        {"id": "all", "label": "All"},
        {"id": "popular", "label": "Popular"},
        {"id": "coding", "label": "Coding & Web"},
        {"id": "cloud", "label": "Cloud & Data"},
        {"id": "productivity", "label": "Productivity & Design"},
    ]
    assert all(c["id"] != "local" and c["label"] != "Local & Memory" for c in data["categories"])
    assert len(data["catalog"]) == 22
    names = {e["name"] for e in data["catalog"]}
    packages = {e["npm_package"] for e in data["catalog"]}
    expected_tools = {
        "GitHub",
        "Context7",
        "Playwright",
        "Brave Search",
        "Firecrawl",
        "Sentry",
        "Tavily",
        "GitLab",
        "Vercel",
        "PostHog",
        "Neon",
        "Supabase",
        "Postgres",
        "Cloudflare",
        "Stripe",
        "Airtable",
        "Notion",
        "Linear",
        "Slack",
        "Figma",
        "Jira",
        "Obsidian",
    }
    assert names == expected_tools
    for dropped in (
        "Filesystem",
        "Memory",
        "Sequential Thinking",
        "Google Calendar",
        "Puppeteer",
        "Google Drive",
    ):
        assert dropped not in names
    for dropped_pkg in (
        "@modelcontextprotocol/server-filesystem",
        "@modelcontextprotocol/server-memory",
        "@modelcontextprotocol/server-sequential-thinking",
        "mcp-server-google-calendar",
        "@modelcontextprotocol/server-puppeteer",
        "@modelcontextprotocol/server-gdrive",
    ):
        assert dropped_pkg not in packages


@pytest.mark.asyncio
async def test_get_catalog_entry_shape_and_metadata(client):
    with patch("routers.mcp_catalog._detect_existing_credential", return_value=None):
        resp = await client.get("/api/mcp/catalog")
    assert resp.status_code == 200
    entries = resp.json()["catalog"]
    slugs = set()
    popular_names = set()
    valid_categories = {"coding", "cloud", "productivity"}
    for entry in entries:
        assert "name" in entry
        assert "slug" in entry
        assert entry["slug"] == entry["slug"].lower()
        assert " " not in entry["slug"]
        slugs.add(entry["slug"])
        assert "description" in entry
        assert "npm_package" in entry
        assert entry.get("category") in valid_categories
        assert isinstance(entry.get("popular"), bool)
        if entry["popular"]:
            popular_names.add(entry["name"])
        assert "requires_auth" in entry
        assert isinstance(entry["auth_ready"], bool)
        assert entry["input_kind"] in ("secret", "path", "url", None)
        if entry["requires_auth"]:
            assert entry["input_kind"] == "secret"
            assert entry.get("input_label")
    assert len(slugs) == 22
    assert popular_names == {
        "GitHub",
        "Context7",
        "Playwright",
        "Notion",
        "Supabase",
        "Linear",
    }


@pytest.mark.asyncio
async def test_get_catalog_reports_auth_ready_without_leaking_token(client):
    secret_token = "ghp_superSecretTokenValue12345"
    with (
        patch.dict(os.environ, {"GITHUB_PERSONAL_ACCESS_TOKEN": secret_token}, clear=False),
        patch("routers.mcp_catalog.resolve_cli_binary", return_value=None),
    ):
        resp = await client.get("/api/mcp/catalog")
    assert resp.status_code == 200
    raw_text = resp.text
    assert secret_token not in raw_text
    github = next(e for e in resp.json()["catalog"] if e["name"] == "GitHub")
    assert github["auth_ready"] is True
    assert github["auth_ready_hint"] == "Using your connected GitHub account"


@pytest.mark.asyncio
async def test_install_zero_config_tools_build_real_claude_command(client):
    mock_run = MagicMock(return_value=_mock_ok_result())
    with (
        patch("routers.mcp_catalog.resolve_cli_binary", side_effect=_resolve_stub),
        patch("routers.mcp_catalog.subprocess.run", mock_run),
    ):
        resp_pw = await client.post("/api/mcp/install", json={"name": "Playwright"})
        resp_c7 = await client.post("/api/mcp/install", json={"name": "Context7"})

    assert resp_pw.status_code == 200
    assert resp_pw.json()["ok"] is True
    assert "successfully" in resp_pw.json()["message"]

    assert resp_c7.status_code == 200
    assert resp_c7.json()["ok"] is True
    assert "successfully" in resp_c7.json()["message"]

    pw_cmd = mock_run.call_args_list[0].args[0]
    assert pw_cmd == [
        "/usr/local/bin/claude",
        "mcp",
        "add",
        "--transport",
        "stdio",
        "playwright",
        "--",
        "/usr/local/bin/npx",
        "-y",
        "@playwright/mcp",
    ]
    c7_cmd = mock_run.call_args_list[1].args[0]
    assert c7_cmd == [
        "/usr/local/bin/claude",
        "mcp",
        "add",
        "--transport",
        "stdio",
        "context7",
        "--",
        "/usr/local/bin/npx",
        "-y",
        "@upstash/context7-mcp",
    ]


@pytest.mark.asyncio
async def test_install_modern_secret_tools_build_valid_claude_commands(client):
    mock_run = MagicMock(return_value=_mock_ok_result())
    cases = [
        ("Supabase", "supabase", "SUPABASE_ACCESS_TOKEN", "sbp_tok_1", "@supabase/mcp-server-supabase"),
        ("Cloudflare", "cloudflare", "CLOUDFLARE_API_TOKEN", "cf_tok_1", "@cloudflare/mcp-server-cloudflare"),
        ("Firecrawl", "firecrawl", "FIRECRAWL_API_KEY", "fc_tok_1", "firecrawl-mcp"),
    ]
    with (
        patch("routers.mcp_catalog.resolve_cli_binary", side_effect=_resolve_stub),
        patch("routers.mcp_catalog.subprocess.run", mock_run),
        patch("routers.mcp_catalog._detect_existing_credential", return_value=None),
    ):
        for name, _slug, _env_var, token, _pkg in cases:
            resp = await client.post(
                "/api/mcp/install",
                json={"name": name, "config_value": token},
            )
            assert resp.status_code == 200
            assert resp.json()["ok"] is True

    for idx, (_name, slug, env_var, token, pkg) in enumerate(cases):
        cmd = mock_run.call_args_list[idx].args[0]
        assert cmd == [
            "/usr/local/bin/claude",
            "mcp",
            "add",
            "--transport",
            "stdio",
            slug,
            "-e",
            f"{env_var}={token}",
            "--",
            "/usr/local/bin/npx",
            "-y",
            pkg,
        ]


@pytest.mark.asyncio
async def test_install_rejects_removed_deprecated_tools(client):
    mock_run = MagicMock()
    removed_tools = (
        "Puppeteer",
        "Google Drive",
        "Filesystem",
        "Memory",
        "Sequential Thinking",
        "Google Calendar",
    )
    with patch("routers.mcp_catalog.subprocess.run", mock_run):
        for tool_name in removed_tools:
            resp = await client.post("/api/mcp/install", json={"name": tool_name})
            assert resp.json() == {"ok": False, "message": "Unknown tool."}

    mock_run.assert_not_called()


@pytest.mark.asyncio
async def test_install_org_path_tool_passes_custom_and_default_path(client):
    mock_run = MagicMock(return_value=_mock_ok_result())
    org_path_tool = {
        "name": "Org Docs",
        "slug": "org-docs",
        "description": "Access internal documentation folder",
        "icon": "folder_open",
        "npm_package": "@org/mcp-server-docs",
        "category": "productivity",
        "popular": False,
        "requires_auth": False,
        "env_var": None,
        "input_kind": "path",
        "input_label": "Folder path",
        "input_placeholder": "/Users/you/Documents",
    }
    with (
        patch("routers.mcp_catalog.ORG_CATALOG", [org_path_tool]),
        patch("routers.mcp_catalog.resolve_cli_binary", side_effect=_resolve_stub),
        patch("routers.mcp_catalog.subprocess.run", mock_run),
    ):
        resp_custom = await client.post(
            "/api/mcp/install",
            json={"name": "Org Docs", "config_value": "/tmp/workspace"},
        )
        resp_default = await client.post(
            "/api/mcp/install",
            json={"name": "Org Docs"},
        )

    assert resp_custom.json()["ok"] is True
    assert resp_default.json()["ok"] is True

    custom_cmd = mock_run.call_args_list[0].args[0]
    assert custom_cmd == [
        "/usr/local/bin/claude",
        "mcp",
        "add",
        "--transport",
        "stdio",
        "org-docs",
        "--",
        "/usr/local/bin/npx",
        "-y",
        "@org/mcp-server-docs",
        str(Path("/tmp/workspace")),
    ]
    default_cmd = mock_run.call_args_list[1].args[0]
    assert default_cmd[-1] == str(Path.home())


@pytest.mark.asyncio
async def test_install_postgres_requires_url_and_passes_positional_arg(client):
    mock_run = MagicMock(return_value=_mock_ok_result())
    with (
        patch("routers.mcp_catalog.resolve_cli_binary", side_effect=_resolve_stub),
        patch("routers.mcp_catalog.subprocess.run", mock_run),
    ):
        resp_missing = await client.post("/api/mcp/install", json={"name": "Postgres"})
        resp_ok = await client.post(
            "/api/mcp/install",
            json={
                "name": "Postgres",
                "config_value": "postgresql://alice:secret@localhost:5432/mydb",
            },
        )

    assert resp_missing.json()["ok"] is False
    assert resp_ok.json()["ok"] is True
    assert mock_run.call_count == 1
    cmd = mock_run.call_args.args[0]
    assert cmd == [
        "/usr/local/bin/claude",
        "mcp",
        "add",
        "--transport",
        "stdio",
        "postgres",
        "--",
        "/usr/local/bin/npx",
        "-y",
        "@modelcontextprotocol/server-postgres",
        "postgresql://alice:secret@localhost:5432/mydb",
    ]


@pytest.mark.asyncio
async def test_install_secret_tool_passes_env_flag(client):
    mock_run = MagicMock(return_value=_mock_ok_result())
    with (
        patch("routers.mcp_catalog.resolve_cli_binary", side_effect=_resolve_stub),
        patch("routers.mcp_catalog.subprocess.run", mock_run),
        patch("routers.mcp_catalog._detect_existing_credential", return_value=None),
    ):
        resp = await client.post(
            "/api/mcp/install",
            json={"name": "Brave Search", "config_value": "BSA_test_key_999"},
        )

    assert resp.status_code == 200
    assert resp.json()["ok"] is True
    cmd = mock_run.call_args.args[0]
    assert cmd == [
        "/usr/local/bin/claude",
        "mcp",
        "add",
        "--transport",
        "stdio",
        "brave-search",
        "-e",
        "BRAVE_API_KEY=BSA_test_key_999",
        "--",
        "/usr/local/bin/npx",
        "-y",
        "@modelcontextprotocol/server-brave-search",
    ]


@pytest.mark.asyncio
async def test_install_jira_passes_token_and_optional_email(client):
    mock_run = MagicMock(return_value=_mock_ok_result())
    with (
        patch("routers.mcp_catalog.resolve_cli_binary", side_effect=_resolve_stub),
        patch("routers.mcp_catalog.subprocess.run", mock_run),
        patch("routers.mcp_catalog._detect_existing_credential", return_value=None),
    ):
        resp = await client.post(
            "/api/mcp/install",
            json={
                "name": "Jira",
                "config_value": "jira_secret_tok",
                "extra_config_value": "dev@example.com",
            },
        )

    assert resp.status_code == 200
    assert resp.json()["ok"] is True
    cmd = mock_run.call_args.args[0]
    assert cmd == [
        "/usr/local/bin/claude",
        "mcp",
        "add",
        "--transport",
        "stdio",
        "jira",
        "-e",
        "JIRA_API_TOKEN=jira_secret_tok",
        "-e",
        "JIRA_EMAIL=dev@example.com",
        "--",
        "/usr/local/bin/npx",
        "-y",
        "mcp-server-jira",
    ]


@pytest.mark.asyncio
async def test_install_github_reuses_connected_token_without_pasting(client):
    mock_run = MagicMock(return_value=_mock_ok_result())
    with (
        patch("routers.mcp_catalog.resolve_cli_binary", side_effect=_resolve_stub),
        patch("routers.mcp_catalog.subprocess.run", mock_run),
        patch("routers.mcp_catalog._detect_existing_credential", return_value="gho_connected_token"),
    ):
        resp = await client.post("/api/mcp/install", json={"name": "GitHub"})

    assert resp.status_code == 200
    assert resp.json()["ok"] is True
    cmd = mock_run.call_args.args[0]
    assert cmd == [
        "/usr/local/bin/claude",
        "mcp",
        "add",
        "--transport",
        "stdio",
        "github",
        "-e",
        "GITHUB_PERSONAL_ACCESS_TOKEN=gho_connected_token",
        "--",
        "/usr/local/bin/npx",
        "-y",
        "@modelcontextprotocol/server-github",
    ]


def test_detect_github_credential_checks_service_and_gh_cli():
    from routers.mcp_catalog import CATALOG, _detect_existing_credential

    github_entry = next(e for e in CATALOG if e["name"] == "GitHub")

    # 1. Saved yourOS GitHub service token
    clean_env = {
        k: v
        for k, v in os.environ.items()
        if k not in ("GITHUB_PERSONAL_ACCESS_TOKEN", "GITHUB_TOKEN")
    }
    with (
        patch.dict(os.environ, clean_env, clear=True),
        patch("routers.mcp_catalog.github_service.is_connected", return_value=True),
        patch(
            "routers.mcp_catalog.github_service.get_config",
            return_value={"token": "gho_from_youros_service"},
        ),
    ):
        assert _detect_existing_credential(github_entry) == "gho_from_youros_service"

    # 2. Fallback to `gh auth token` with 2s timeout
    mock_gh = MagicMock(return_value=_mock_ok_result("gho_from_gh_cli\n"))
    with (
        patch.dict(os.environ, clean_env, clear=True),
        patch("routers.mcp_catalog.github_service.is_connected", return_value=False),
        patch("routers.mcp_catalog.resolve_cli_binary", side_effect=_resolve_stub),
        patch("routers.mcp_catalog.subprocess.run", mock_gh),
    ):
        assert _detect_existing_credential(github_entry) == "gho_from_gh_cli"
        assert mock_gh.call_args.args[0] == ["/opt/homebrew/bin/gh", "auth", "token"]
        assert mock_gh.call_args.kwargs["timeout"] <= 2


@pytest.mark.asyncio
async def test_install_github_missing_token_returns_plain_error(client):
    mock_run = MagicMock(return_value=_mock_ok_result())
    with (
        patch("routers.mcp_catalog.resolve_cli_binary", side_effect=_resolve_stub),
        patch("routers.mcp_catalog.subprocess.run", mock_run),
        patch("routers.mcp_catalog._detect_existing_credential", return_value=None),
    ):
        resp = await client.post("/api/mcp/install", json={"name": "GitHub"})

    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is False
    assert "GitHub" in data["message"]
    mock_run.assert_not_called()


@pytest.mark.asyncio
async def test_install_rejects_unknown_tool_without_running_subprocess(client):
    mock_run = MagicMock()
    with patch("routers.mcp_catalog.subprocess.run", mock_run):
        resp = await client.post("/api/mcp/install", json={"name": "BadTool"})

    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is False
    assert data["message"] == "Unknown tool."
    mock_run.assert_not_called()


@pytest.mark.asyncio
async def test_install_missing_claude_cli_returns_clear_message(client):
    with patch("routers.mcp_catalog.resolve_cli_binary", return_value=None):
        resp = await client.post("/api/mcp/install", json={"name": "Context7"})

    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is False
    assert data["message"] == "Claude Code CLI is not installed yet. Install it first to add tools."


@pytest.mark.asyncio
async def test_install_cli_failure_redacts_secrets_and_gives_actionable_error(client):
    secret = "sk_live_very_secret_stripe_key"
    mock_run = MagicMock(
        return_value=_mock_err_result(
            stderr=f"Failed to register STRIPE_SECRET_KEY={secret}: server already exists"
        )
    )
    with (
        patch("routers.mcp_catalog.resolve_cli_binary", side_effect=_resolve_stub),
        patch("routers.mcp_catalog.subprocess.run", mock_run),
        patch("routers.mcp_catalog._detect_existing_credential", return_value=None),
    ):
        resp = await client.post(
            "/api/mcp/install",
            json={"name": "Stripe", "config_value": secret},
        )

    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is False
    assert secret not in data["message"]
    assert "Stripe" in data["message"]


@pytest.mark.asyncio
async def test_install_mcp_missing_name(client):
    resp = await client.post("/api/mcp/install", json={})
    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is False


@pytest.mark.asyncio
async def test_get_installed_maps_slugs_and_strips_colons(client):
    stdout = (
        "Checking MCP server health...\n"
        "github: npx -y @modelcontextprotocol/server-github - Connected\n"
        "brave-search: /usr/local/bin/npx -y @modelcontextprotocol/server-brave-search - Connected\n"
        "playwright: npx -y @playwright/mcp - Connected\n"
    )
    with (
        patch("routers.mcp_catalog.resolve_cli_binary", side_effect=_resolve_stub),
        patch("routers.mcp_catalog.subprocess.run", return_value=_mock_ok_result(stdout)),
    ):
        resp = await client.get("/api/mcp/installed")

    assert resp.status_code == 200
    installed = resp.json()["installed"]
    assert installed == ["GitHub", "Brave Search", "Playwright"]


@pytest.mark.asyncio
async def test_get_installed_legacy_display_names(client):
    mock_result = _mock_ok_result("GitHub\nSlack\nNotion\n")
    with (
        patch("routers.mcp_catalog.resolve_cli_binary", side_effect=_resolve_stub),
        patch("routers.mcp_catalog.subprocess.run", return_value=mock_result),
    ):
        resp = await client.get("/api/mcp/installed")

    assert resp.status_code == 200
    data = resp.json()
    assert "installed" in data
    assert "GitHub" in data["installed"]
    assert "Slack" in data["installed"]
    assert "Notion" in data["installed"]


@pytest.mark.asyncio
async def test_install_all_catalog_tools_succeed_with_valid_commands(client):
    from routers.mcp_catalog import CATALOG

    assert len(CATALOG) == 22
    for entry in CATALOG:
        mock_run = MagicMock(return_value=_mock_ok_result())
        payload: dict[str, str] = {"name": entry["name"]}
        if entry["input_kind"] == "secret":
            payload["config_value"] = f"test_secret_for_{entry['slug']}"
        elif entry["input_kind"] == "url":
            payload["config_value"] = "postgresql://user:pass@localhost:5432/testdb"
        elif entry["input_kind"] == "path":
            payload["config_value"] = "/tmp/test-folder"

        with (
            patch("routers.mcp_catalog.resolve_cli_binary", side_effect=_resolve_stub),
            patch("routers.mcp_catalog.subprocess.run", mock_run),
            patch("routers.mcp_catalog._detect_existing_credential", return_value=None),
        ):
            resp = await client.post("/api/mcp/install", json=payload)

        assert resp.status_code == 200, entry["name"]
        assert resp.json()["ok"] is True, f"{entry['name']}: {resp.json()}"
        cmd = mock_run.call_args.args[0]
        if entry.get("transport") == "http":
            assert cmd[:7] == [
                "/usr/local/bin/claude",
                "mcp",
                "add",
                "--transport",
                "http",
                entry["slug"],
                entry["http_url"],
            ]
            if entry["input_kind"] == "secret":
                assert "-H" in cmd
                assert f"Authorization: Bearer test_secret_for_{entry['slug']}" in cmd
            continue

        assert cmd[:6] == [
            "/usr/local/bin/claude",
            "mcp",
            "add",
            "--transport",
            "stdio",
            entry["slug"],
        ]
        sep_idx = cmd.index("--")
        assert cmd[sep_idx : sep_idx + 4] == [
            "--",
            "/usr/local/bin/npx",
            "-y",
            entry["npm_package"],
        ]
        if entry["input_kind"] == "secret":
            assert "-e" in cmd[:sep_idx]
            assert f"{entry['env_var']}=test_secret_for_{entry['slug']}" in cmd[:sep_idx]
        elif entry["input_kind"] == "url":
            assert cmd[-1] == "postgresql://user:pass@localhost:5432/testdb"
        elif entry["input_kind"] == "path":
            if entry.get("env_var"):
                assert f"{entry['env_var']}={Path('/tmp/test-folder')}" in cmd[:sep_idx]
            else:
                assert cmd[-1] == str(Path("/tmp/test-folder"))


@pytest.mark.asyncio
async def test_install_http_remote_tool_does_not_require_npx(client):
    mock_run = MagicMock(return_value=_mock_ok_result())
    with (
        patch(
            "routers.mcp_catalog.resolve_cli_binary",
            side_effect=lambda name, *a, **kw: "/usr/local/bin/claude" if name == "claude" else None,
        ),
        patch("routers.mcp_catalog.subprocess.run", mock_run),
    ):
        resp = await client.post("/api/mcp/install", json={"name": "Vercel"})

    assert resp.status_code == 200
    assert resp.json()["ok"] is True
    assert mock_run.call_args.args[0] == [
        "/usr/local/bin/claude",
        "mcp",
        "add",
        "--transport",
        "http",
        "vercel",
        "https://mcp.vercel.com",
    ]


@pytest.mark.asyncio
async def test_get_installed_cli_failure(client):
    mock_result = _mock_err_result(stderr="command not found")
    with (
        patch("routers.mcp_catalog.resolve_cli_binary", side_effect=_resolve_stub),
        patch("routers.mcp_catalog.subprocess.run", return_value=mock_result),
    ):
        resp = await client.get("/api/mcp/installed")

    assert resp.status_code == 200
    assert resp.json()["installed"] == []


@pytest.mark.asyncio
async def test_install_requires_touch_id_and_blocks_on_denial(client, monkeypatch):
    mock_run = MagicMock(return_value=_mock_ok_result())
    monkeypatch.setattr("services.native_approval.platform", "darwin")
    monkeypatch.setattr("services.native_approval._active_console", lambda: True)
    monkeypatch.setattr("services.native_approval._authenticate", lambda reason: False)
    with (
        patch("routers.mcp_catalog.resolve_cli_binary", side_effect=_resolve_stub),
        patch("routers.mcp_catalog.subprocess.run", mock_run),
    ):
        resp = await client.post("/api/mcp/install", json={"name": "Playwright"})

    assert resp.status_code == 403
    mock_run.assert_not_called()


@pytest.mark.asyncio
async def test_install_rejected_for_remote_phone_even_with_approval(client, monkeypatch):
    from services.remote_access import REMOTE_REQUEST_CTX

    mock_run = MagicMock(return_value=_mock_ok_result())
    monkeypatch.setattr("services.native_approval.platform", "darwin")
    monkeypatch.setattr("services.native_approval._active_console", lambda: True)
    monkeypatch.setattr("services.native_approval._authenticate", lambda reason: True)
    tok = REMOTE_REQUEST_CTX.set(
        {"is_remote": True, "device_id": "dev_ctrl", "permission": "control"}
    )
    try:
        with (
            patch("routers.mcp_catalog.resolve_cli_binary", side_effect=_resolve_stub),
            patch("routers.mcp_catalog.subprocess.run", mock_run),
        ):
            resp = await client.post("/api/mcp/install", json={"name": "Playwright"})
    finally:
        REMOTE_REQUEST_CTX.reset(tok)

    assert resp.status_code == 403
    mock_run.assert_not_called()


@pytest.mark.asyncio
async def test_install_touch_id_reason_includes_requested_folder_and_url_scope(client, monkeypatch):
    """SHOULD 1: Touch ID reason includes requested folder/URL scope without leaking passwords."""
    captured_reasons: list[str] = []

    def _capture_auth(reason: str) -> bool:
        captured_reasons.append(reason)
        return True

    mock_run = MagicMock(return_value=_mock_ok_result())
    monkeypatch.setattr("services.native_approval.platform", "darwin")
    monkeypatch.setattr("services.native_approval._active_console", lambda: True)
    monkeypatch.setattr("services.native_approval._authenticate", _capture_auth)

    with (
        patch("routers.mcp_catalog.resolve_cli_binary", side_effect=_resolve_stub),
        patch("routers.mcp_catalog.subprocess.run", mock_run),
        patch("routers.mcp_catalog._detect_existing_credential", return_value=None),
    ):
        resp_path = await client.post(
            "/api/mcp/install",
            json={"name": "Obsidian", "config_value": "/tmp/my-obsidian-vault"},
        )
        resp_url = await client.post(
            "/api/mcp/install",
            json={
                "name": "Postgres",
                "config_value": "postgresql://dbuser:topsecretpw@db.example.com:5432/prod?token=tok99",
            },
        )
        resp_secret = await client.post(
            "/api/mcp/install",
            json={"name": "Supabase", "config_value": "sbp_never_echo_in_prompt"},
        )

    assert resp_path.status_code == 200 and resp_path.json()["ok"] is True
    assert resp_url.status_code == 200 and resp_url.json()["ok"] is True
    assert resp_secret.status_code == 200 and resp_secret.json()["ok"] is True

    assert len(captured_reasons) == 3
    assert "Obsidian" in captured_reasons[0]
    assert str(Path("/tmp/my-obsidian-vault")) in captured_reasons[0]

    assert "Postgres" in captured_reasons[1]
    assert "postgresql://db.example.com:5432/prod" in captured_reasons[1]
    assert "topsecretpw" not in captured_reasons[1]
    assert "tok99" not in captured_reasons[1]

    assert "Supabase" in captured_reasons[2]
    assert "sbp_never_echo_in_prompt" not in captured_reasons[2]

