"""Tests for the Google OAuth auth routes."""

import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest


# --- /api/auth/google (redirect to Google consent screen) ---


@pytest.mark.asyncio
async def test_google_auth_redirects_when_configured(client):
    """When GOOGLE_CLIENT_ID is set, the endpoint should redirect to Google."""
    with patch("routers.auth._google_client_id", return_value="test-client-id"):
        resp = await client.get("/api/auth/google", follow_redirects=False)

    assert resp.status_code == 307
    location = resp.headers["location"]
    assert "accounts.google.com" in location
    assert "client_id=test-client-id" in location
    assert "response_type=code" in location
    assert "access_type=offline" in location


@pytest.mark.asyncio
async def test_google_auth_includes_correct_scopes(client):
    """The redirect URL should include the Gemini and Cloud Platform scopes."""
    with patch("routers.auth._google_client_id", return_value="test-client-id"):
        resp = await client.get("/api/auth/google", follow_redirects=False)

    location = resp.headers["location"]
    assert "cloud-platform" in location


@pytest.mark.asyncio
async def test_google_auth_includes_unified_google_scopes(client):
    """The redirect URL must include gmail, calendar, and drive scopes.

    One Google consent should cover all surfaces. Before the fix,
    GOOGLE_SCOPES was cloud-platform only, leaving Gmail and Calendar
    needing separate reconnect steps even when Drive was already connected.
    """
    with patch("routers.auth._google_client_id", return_value="test-client-id"):
        resp = await client.get("/api/auth/google", follow_redirects=False)

    location = resp.headers["location"]
    assert "gmail" in location, "Gmail scope missing from Google OAuth URL"
    assert "calendar" in location, "Calendar scope missing from Google OAuth URL"
    assert "drive" in location, "Drive scope missing from Google OAuth URL"


@pytest.mark.asyncio
async def test_google_auth_includes_state_parameter(client):
    """The redirect should include a state parameter for CSRF protection."""
    with patch("routers.auth._google_client_id", return_value="test-client-id"):
        resp = await client.get("/api/auth/google", follow_redirects=False)

    location = resp.headers["location"]
    assert "state=" in location


@pytest.mark.asyncio
async def test_google_auth_includes_callback_redirect_uri(client):
    """The redirect should include the callback URL as redirect_uri."""
    with patch("routers.auth._google_client_id", return_value="test-client-id"):
        resp = await client.get("/api/auth/google", follow_redirects=False)

    location = resp.headers["location"]
    assert "redirect_uri=" in location
    assert "api/auth/google/callback" in location


@pytest.mark.asyncio
async def test_google_auth_error_when_not_configured(client):
    """When GOOGLE_CLIENT_ID is not set, redirect to home with setup_google=1 (S015: points at in-app upload)."""
    with patch("routers.auth._google_client_id", return_value=""):
        resp = await client.get("/api/auth/google", follow_redirects=False)

    assert resp.status_code == 307
    assert "setup_google=1" in resp.headers["location"]


# --- /api/auth/google/callback (handle OAuth callback) ---


@pytest.mark.asyncio
async def test_callback_error_param_redirects(client):
    """If Google returns an error parameter, redirect with that error."""
    resp = await client.get(
        "/api/auth/google/callback?error=access_denied",
        follow_redirects=False,
    )

    assert resp.status_code == 302
    assert "auth_error=access_denied" in resp.headers["location"]


@pytest.mark.asyncio
async def test_callback_invalid_state_redirects(client):
    """If the state does not match a known value, reject the request."""
    resp = await client.get(
        "/api/auth/google/callback?code=test-code&state=bogus",
        follow_redirects=False,
    )

    assert resp.status_code == 302
    assert "auth_error=invalid_state" in resp.headers["location"]


@pytest.mark.asyncio
async def test_callback_no_code_redirects(client):
    """If no authorization code is provided, redirect with an error."""
    from routers.auth import _oauth_states

    _oauth_states["valid-state"] = True

    resp = await client.get(
        "/api/auth/google/callback?state=valid-state",
        follow_redirects=False,
    )

    assert resp.status_code == 302
    assert "auth_error=no_code" in resp.headers["location"]


@pytest.mark.asyncio
async def test_callback_success_stores_tokens(client, tmp_path):
    """A successful callback should exchange the code for tokens and store them."""
    from routers.auth import _oauth_states

    _oauth_states["good-state"] = True

    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_response.json.return_value = {
        "access_token": "ya29.test-access-token",
        "refresh_token": "1//test-refresh-token",
    }

    settings_file = tmp_path / "settings.json"
    settings_file.write_text(json.dumps({"os_name": "yourOS"}))

    with (
        patch("routers.auth._google_client_id", return_value="test-client-id"),
        patch("routers.auth._google_client_secret", return_value="test-secret"),
        patch("routers.auth.httpx.AsyncClient") as MockHttpxClient,
        patch("services.settings_store.SETTINGS_PATH", settings_file),
    ):
        mock_client_instance = AsyncMock()
        mock_client_instance.post = AsyncMock(return_value=mock_response)
        mock_client_instance.__aenter__ = AsyncMock(return_value=mock_client_instance)
        mock_client_instance.__aexit__ = AsyncMock(return_value=None)
        MockHttpxClient.return_value = mock_client_instance

        resp = await client.get(
            "/api/auth/google/callback?code=auth-code-123&state=good-state",
            follow_redirects=False,
        )

    assert resp.status_code == 302
    assert "auth_success=google" in resp.headers["location"]

    # Verify tokens were persisted to settings
    saved = json.loads(settings_file.read_text())
    assert saved["gemini_oauth_access_token"] == "ya29.test-access-token"
    assert saved["gemini_oauth_refresh_token"] == "1//test-refresh-token"
    assert saved["gemini_auth_method"] == "oauth"


@pytest.mark.asyncio
async def test_callback_token_exchange_failure(client):
    """If the token exchange with Google fails, redirect with an error."""
    from routers.auth import _oauth_states

    _oauth_states["fail-state"] = True

    mock_response = MagicMock()
    mock_response.status_code = 400
    mock_response.json.return_value = {"error": "invalid_grant"}

    with (
        patch("routers.auth._google_client_id", return_value="test-client-id"),
        patch("routers.auth._google_client_secret", return_value="test-secret"),
        patch("routers.auth.httpx.AsyncClient") as MockHttpxClient,
    ):
        mock_client_instance = AsyncMock()
        mock_client_instance.post = AsyncMock(return_value=mock_response)
        mock_client_instance.__aenter__ = AsyncMock(return_value=mock_client_instance)
        mock_client_instance.__aexit__ = AsyncMock(return_value=None)
        MockHttpxClient.return_value = mock_client_instance

        resp = await client.get(
            "/api/auth/google/callback?code=bad-code&state=fail-state",
            follow_redirects=False,
        )

    assert resp.status_code == 302
    assert "auth_error=token_exchange_failed" in resp.headers["location"]


@pytest.mark.asyncio
async def test_callback_sends_correct_token_exchange_payload(client):
    """The token exchange request should include the correct client credentials and code."""
    from routers.auth import _oauth_states

    _oauth_states["payload-state"] = True

    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_response.json.return_value = {
        "access_token": "ya29.test",
        "refresh_token": "1//test",
    }

    with (
        patch("routers.auth._google_client_id", return_value="my-client-id"),
        patch("routers.auth._google_client_secret", return_value="my-secret"),
        patch("routers.auth.httpx.AsyncClient") as MockHttpxClient,
        patch("services.settings_store.settings_store") as mock_store,
    ):
        mock_client_instance = AsyncMock()
        mock_client_instance.post = AsyncMock(return_value=mock_response)
        mock_client_instance.__aenter__ = AsyncMock(return_value=mock_client_instance)
        mock_client_instance.__aexit__ = AsyncMock(return_value=None)
        MockHttpxClient.return_value = mock_client_instance

        await client.get(
            "/api/auth/google/callback?code=the-auth-code&state=payload-state",
            follow_redirects=False,
        )

    # Verify the POST payload sent to Google
    call_args = mock_client_instance.post.call_args
    assert call_args.args[0] == "https://oauth2.googleapis.com/token"
    payload = call_args.kwargs["data"]
    assert payload["client_id"] == "my-client-id"
    assert payload["client_secret"] == "my-secret"
    assert payload["code"] == "the-auth-code"
    assert payload["grant_type"] == "authorization_code"
    assert "api/auth/google/callback" in payload["redirect_uri"]


@pytest.mark.asyncio
async def test_state_is_consumed_after_callback(client):
    """After a successful callback, the state token must not be reusable."""
    from routers.auth import _oauth_states

    _oauth_states["one-time-state"] = True

    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_response.json.return_value = {
        "access_token": "ya29.test",
        "refresh_token": "1//test",
    }

    with (
        patch("routers.auth._google_client_id", return_value="test-client-id"),
        patch("routers.auth._google_client_secret", return_value="test-secret"),
        patch("routers.auth.httpx.AsyncClient") as MockHttpxClient,
        patch("services.settings_store.settings_store") as mock_store,
    ):
        mock_client_instance = AsyncMock()
        mock_client_instance.post = AsyncMock(return_value=mock_response)
        mock_client_instance.__aenter__ = AsyncMock(return_value=mock_client_instance)
        mock_client_instance.__aexit__ = AsyncMock(return_value=None)
        MockHttpxClient.return_value = mock_client_instance

        # First request should succeed
        resp1 = await client.get(
            "/api/auth/google/callback?code=test-code&state=one-time-state",
            follow_redirects=False,
        )
        assert "auth_success" in resp1.headers["location"]

    # Second request with the same state should fail
    resp2 = await client.get(
        "/api/auth/google/callback?code=test-code&state=one-time-state",
        follow_redirects=False,
    )
    assert "auth_error=invalid_state" in resp2.headers["location"]


# --- /api/secrets/key-status (google_oauth_available flag) ---


@pytest.mark.asyncio
async def test_key_status_google_oauth_available_when_configured(client, tmp_path):
    """key-status should report google_oauth_available=true when client ID is set."""
    from unittest.mock import AsyncMock

    # can_start_oauth() requires both CLIENT_ID and CLIENT_SECRET (CREDENTIALS_PATH
    # points to conftest's tmpdir, so the file gate doesn't help here).
    with (
        patch.dict("os.environ", {"GOOGLE_CLIENT_ID": "test-client-id",
                                  "GOOGLE_CLIENT_SECRET": "test-secret"}),
        patch("routers.secrets.ostk") as mock_ostk,
    ):
        mock_ostk.secret_list = AsyncMock(return_value=[])
        resp = await client.get("/api/secrets/key-status")

    assert resp.status_code == 200
    assert resp.json()["google_oauth_available"] is True


@pytest.mark.asyncio
async def test_key_status_google_oauth_unavailable_when_not_configured(client, tmp_path):
    """key-status should report google_oauth_available=false when client ID is not set."""
    from unittest.mock import AsyncMock

    with (
        patch.dict("os.environ", {}, clear=False),
        patch("routers.secrets.ostk") as mock_ostk,
        patch("services.google_auth.can_start_oauth", return_value=False),
    ):
        mock_ostk.secret_list = AsyncMock(return_value=[])
        # Remove GOOGLE_CLIENT_ID if it exists
        import os
        orig = os.environ.pop("GOOGLE_CLIENT_ID", None)
        try:
            resp = await client.get("/api/secrets/key-status")
        finally:
            if orig is not None:
                os.environ["GOOGLE_CLIENT_ID"] = orig

    assert resp.status_code == 200
    assert resp.json()["google_oauth_available"] is False


# --- dotenv loading ---


def test_dotenv_is_loaded_at_startup():
    """Verify that main.py loads the .env file via python-dotenv."""
    import ast
    from pathlib import Path

    main_path = Path(__file__).resolve().parent.parent / "main.py"
    source = main_path.read_text()
    tree = ast.parse(source)

    # Check that dotenv is imported
    has_dotenv_import = False
    has_load_dotenv_call = False

    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "dotenv":
            for alias in node.names:
                if alias.name == "load_dotenv":
                    has_dotenv_import = True

        if isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Name) and func.id == "load_dotenv":
                has_load_dotenv_call = True

    assert has_dotenv_import, "main.py should import load_dotenv from dotenv"
    assert has_load_dotenv_call, "main.py should call load_dotenv()"


# --- Helper function tests ---


def test_google_client_id_reads_from_env():
    """_google_client_id should return the value from GOOGLE_CLIENT_ID env var."""
    from routers.auth import _google_client_id

    with patch.dict("os.environ", {"GOOGLE_CLIENT_ID": "env-client-id"}):
        assert _google_client_id() == "env-client-id"


def test_google_client_id_returns_empty_when_unset():
    """_google_client_id should return empty string when env var is not set."""
    from routers.auth import _google_client_id

    import os
    orig = os.environ.pop("GOOGLE_CLIENT_ID", None)
    try:
        assert _google_client_id() == ""
    finally:
        if orig is not None:
            os.environ["GOOGLE_CLIENT_ID"] = orig


def test_google_client_secret_reads_from_env():
    """_google_client_secret should return the value from GOOGLE_CLIENT_SECRET env var."""
    from routers.auth import _google_client_secret

    with patch.dict("os.environ", {"GOOGLE_CLIENT_SECRET": "env-secret"}):
        assert _google_client_secret() == "env-secret"


def test_google_client_secret_returns_empty_when_unset():
    """_google_client_secret should return empty string when env var is not set."""
    from routers.auth import _google_client_secret

    import os
    orig = os.environ.pop("GOOGLE_CLIENT_SECRET", None)
    try:
        assert _google_client_secret() == ""
    finally:
        if orig is not None:
            os.environ["GOOGLE_CLIENT_SECRET"] = orig


# --- /api/auth/slack/login ---


@pytest.mark.asyncio
async def test_slack_login_redirects_to_slack(client):
    """When SLACK_CLIENT_ID is configured, /api/auth/slack/login should redirect to Slack."""
    with patch("routers.auth._slack_client_id", return_value="test-slack-client-id"):
        resp = await client.get("/api/auth/slack/login", follow_redirects=False)

    assert resp.status_code == 307
    location = resp.headers["location"]
    assert "slack.com/oauth/v2/authorize" in location


@pytest.mark.asyncio
async def test_slack_login_includes_client_id(client):
    """The Slack login redirect URL must include the client_id."""
    with patch("routers.auth._slack_client_id", return_value="my-slack-client-id"):
        resp = await client.get("/api/auth/slack/login", follow_redirects=False)

    location = resp.headers["location"]
    assert "client_id=my-slack-client-id" in location


@pytest.mark.asyncio
async def test_slack_login_includes_required_bot_scopes(client):
    """The login redirect must include all required bot scopes."""
    with patch("routers.auth._slack_client_id", return_value="cid"):
        resp = await client.get("/api/auth/slack/login", follow_redirects=False)

    location = resp.headers["location"]
    assert "channels%3Aread" in location or "channels:read" in location
    assert "channels%3Ahistory" in location or "channels:history" in location
    assert "chat%3Awrite" in location or "chat:write" in location
    assert "users%3Aread" in location or "users:read" in location


@pytest.mark.asyncio
async def test_slack_login_includes_state_for_csrf(client):
    """The login redirect must include a state parameter for CSRF protection."""
    with patch("routers.auth._slack_client_id", return_value="cid"):
        resp = await client.get("/api/auth/slack/login", follow_redirects=False)

    assert "state=" in resp.headers["location"]


@pytest.mark.asyncio
async def test_slack_login_error_when_not_configured(client):
    """When Slack is not configured, redirect with an error instead of crashing."""
    with patch("routers.auth._slack_client_id", return_value=""):
        resp = await client.get("/api/auth/slack/login", follow_redirects=False)

    assert resp.status_code == 307
    assert "auth_error=slack_not_configured" in resp.headers["location"]


# --- /api/auth/slack/callback ---


@pytest.mark.asyncio
async def test_slack_callback_error_param_redirects(client):
    """If Slack returns an error, redirect with that error."""
    resp = await client.get(
        "/api/auth/slack/callback?error=access_denied",
        follow_redirects=False,
    )

    assert resp.status_code == 307
    assert "auth_error=access_denied" in resp.headers["location"]


@pytest.mark.asyncio
async def test_slack_callback_invalid_state_redirects(client):
    """Reject callbacks with an unrecognised state value."""
    resp = await client.get(
        "/api/auth/slack/callback?code=abc&state=bogus-state",
        follow_redirects=False,
    )

    assert resp.status_code == 307
    assert "auth_error=invalid_state" in resp.headers["location"]


@pytest.mark.asyncio
async def test_slack_callback_stores_workspace_id_and_access_token(client, tmp_path):
    """A successful callback must persist workspace_id and access_token."""
    from routers.auth import _oauth_states

    _oauth_states["slack-good-state"] = True

    slack_response = {
        "ok": True,
        "access_token": "xoxb-test-bot-token",
        "team": {"id": "T12345", "name": "Acme Corp"},
        "authed_user": {"id": "U99"},
    }

    token_path = tmp_path / "slack_token.json"

    with (
        patch("routers.auth._slack_client_id", return_value="cid"),
        patch("routers.auth._slack_client_secret", return_value="secret"),
        patch("services.slack.exchange_code", new_callable=AsyncMock) as mock_exchange,
    ):
        mock_exchange.return_value = {
            **slack_response,
            "workspace_id": "T12345",
            "workspace_name": "Acme Corp",
        }
        resp = await client.get(
            "/api/auth/slack/callback?code=slack-code&state=slack-good-state",
            follow_redirects=False,
        )

    assert resp.status_code == 307
    assert "/slack?connected=true" in resp.headers["location"]
    mock_exchange.assert_called_once()
    call_kwargs = mock_exchange.call_args.kwargs
    assert call_kwargs["code"] == "slack-code"
    assert call_kwargs["client_id"] == "cid"
    assert call_kwargs["client_secret"] == "secret"


@pytest.mark.asyncio
async def test_slack_callback_token_exchange_failure(client):
    """If the token exchange fails, redirect with an error."""
    from routers.auth import _oauth_states

    _oauth_states["slack-fail-state"] = True

    with (
        patch("routers.auth._slack_client_id", return_value="cid"),
        patch("routers.auth._slack_client_secret", return_value="secret"),
        patch("services.slack.exchange_code", new_callable=AsyncMock, side_effect=RuntimeError("bad")),
    ):
        resp = await client.get(
            "/api/auth/slack/callback?code=bad&state=slack-fail-state",
            follow_redirects=False,
        )

    assert resp.status_code == 307
    assert "auth_error=token_exchange_failed" in resp.headers["location"]


# --- services/slack.py workspace field tests ---


class TestSlackWorkspaceFields:
    def test_exchange_code_saves_flat_workspace_fields(self, tmp_path):
        """exchange_code must store workspace_id and workspace_name at the top level."""
        import json as _json
        from unittest.mock import AsyncMock, patch, MagicMock

        slack_data = {
            "ok": True,
            "access_token": "xoxb-abc",
            "team": {"id": "T99", "name": "Test Workspace"},
        }

        token_path = tmp_path / "slack_token.json"
        saved = {}

        def fake_write(path, data, **kwargs):
            saved.update(data)
            path.write_text(_json.dumps(data))

        import asyncio

        async def run():
            with (
                patch("services.slack.TOKEN_PATH", token_path),
                patch("services.slack.MYOS_DIR", tmp_path),
                patch("services.slack.atomic_write_json", side_effect=fake_write),
                patch("services.slack.httpx.AsyncClient") as MockClient,
            ):
                mock_resp = MagicMock()
                mock_resp.json.return_value = slack_data
                mock_inst = AsyncMock()
                mock_inst.post = AsyncMock(return_value=mock_resp)
                mock_inst.__aenter__ = AsyncMock(return_value=mock_inst)
                mock_inst.__aexit__ = AsyncMock(return_value=None)
                MockClient.return_value = mock_inst

                from services.slack import exchange_code
                result = await exchange_code("code", "cid", "secret", "https://example.com/cb")

        asyncio.run(run())
        assert saved.get("workspace_id") == "T99"
        assert saved.get("workspace_name") == "Test Workspace"

    def test_get_team_info_reads_flat_fields(self, tmp_path):
        """get_team_info must read flat workspace_id/workspace_name first."""
        import json as _json
        token_path = tmp_path / "slack_token.json"
        token_path.write_text(_json.dumps({
            "access_token": "xoxb-abc",
            "workspace_id": "T42",
            "workspace_name": "Flat Workspace",
        }))

        _patch = __import__("unittest.mock", fromlist=["patch"]).patch
        with _patch("services.slack.TOKEN_PATH", token_path), \
             _patch("services.slack.WORKSPACES_DIR", tmp_path / "workspaces"):
            from services.slack import get_team_info
            info = get_team_info()

        assert info["team_id"] == "T42"
        assert info["team_name"] == "Flat Workspace"

    def test_get_team_info_falls_back_to_nested_team(self, tmp_path):
        """get_team_info must fall back to nested team object for older token files."""
        import json as _json
        token_path = tmp_path / "slack_token.json"
        token_path.write_text(_json.dumps({
            "access_token": "xoxb-old",
            "team": {"id": "T-old", "name": "Old Workspace"},
        }))

        _patch = __import__("unittest.mock", fromlist=["patch"]).patch
        with _patch("services.slack.TOKEN_PATH", token_path), \
             _patch("services.slack.WORKSPACES_DIR", tmp_path / "workspaces"):
            from services.slack import get_team_info
            info = get_team_info()

        assert info["team_id"] == "T-old"
        assert info["team_name"] == "Old Workspace"


# --- Unified Google OAuth callback path ---


@pytest.mark.asyncio
async def test_all_google_auth_flows_use_same_callback_path(client, tmp_path):
    """All Google auth flows must embed the same /api/auth/google/callback path.

    If any flow uses a different callback path (e.g. the old /api/drive/auth/callback),
    Google rejects the request with redirect_uri_mismatch because only one path can
    be registered in Google Cloud Console. This test pins the unified path across
    every entry point: the Gemini/main flow and the three Drive/Calendar/Gmail flows.

    The main flow embeds redirect_uri unencoded in the URL string; the drive/calendar/gmail
    flows use urllib.parse.urlencode so slashes are percent-encoded (%2F). Both forms
    are checked accordingly.
    """
    import urllib.parse

    creds_path = tmp_path / "google_credentials.json"
    creds_path.write_text(
        '{"web": {"client_id": "test-id", "client_secret": "test-secret", '
        '"redirect_uris": ["http://localhost"]}}'
    )

    # Unencoded path (used by the main flow) and encoded form (used by drive flows).
    UNIFIED_PATH = "/api/auth/google/callback"
    UNIFIED_PATH_ENCODED = "%2Fapi%2Fauth%2Fgoogle%2Fcallback"

    # 1. /api/auth/google (Gemini/main flow) — redirect_uri embedded unencoded.
    with patch("routers.auth._google_client_id", return_value="test-client-id"):
        resp = await client.get("/api/auth/google", follow_redirects=False)
    assert UNIFIED_PATH in resp.headers["location"], (
        f"Main Google auth URL must use {UNIFIED_PATH}, got: {resp.headers['location']}"
    )

    # 2. /api/drive/auth/url (Drive flow) — redirect_uri is URL-encoded via urlencode.
    with patch("services.google_auth.CREDENTIALS_PATH", creds_path):
        resp = await client.get("/api/drive/auth/url")
    assert resp.status_code == 200
    url = resp.json()["url"]
    assert UNIFIED_PATH_ENCODED in url, (
        f"Drive auth URL must use {UNIFIED_PATH} (encoded), got: {url}"
    )

    # 3. /api/drive/auth/url/calendar (Calendar flow)
    with patch("services.google_auth.CREDENTIALS_PATH", creds_path):
        resp = await client.get("/api/drive/auth/url/calendar")
    assert resp.status_code == 200
    url = resp.json()["url"]
    assert UNIFIED_PATH_ENCODED in url, (
        f"Calendar auth URL must use {UNIFIED_PATH} (encoded), got: {url}"
    )

    # 4. /api/drive/auth/url/gmail (Gmail flow)
    with patch("services.google_auth.CREDENTIALS_PATH", creds_path):
        resp = await client.get("/api/drive/auth/url/gmail")
    assert resp.status_code == 200
    url = resp.json()["url"]
    assert UNIFIED_PATH_ENCODED in url, (
        f"Gmail auth URL must use {UNIFIED_PATH} (encoded), got: {url}"
    )


# --- FRONTEND_URL default scheme ---


@pytest.mark.asyncio
async def test_callback_success_redirect_uses_frontend_url(client, tmp_path):
    """OAuth success redirect uses FRONTEND_URL when set (→996).

    redirect_uri is now derived dynamically: FRONTEND_URL env var takes
    precedence; when absent the backend falls back to request.base_url.
    """
    import os
    from routers.auth import _oauth_states

    _oauth_states["https-default-state"] = True

    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_response.json.return_value = {
        "access_token": "ya29.https-test",
        "refresh_token": "1//https-test",
    }

    settings_file = tmp_path / "settings.json"
    settings_file.write_text('{"os_name": "yourOS"}')

    with (
        patch("routers.auth._google_client_id", return_value="test-client-id"),
        patch("routers.auth._google_client_secret", return_value="test-secret"),
        patch("routers.auth.httpx.AsyncClient") as MockHttpxClient,
        patch("services.settings_store.SETTINGS_PATH", settings_file),
        patch.dict("os.environ", {"FRONTEND_URL": "https://localhost:3010"}),
    ):
        mock_client_instance = AsyncMock()
        mock_client_instance.post = AsyncMock(return_value=mock_response)
        mock_client_instance.__aenter__ = AsyncMock(return_value=mock_client_instance)
        mock_client_instance.__aexit__ = AsyncMock(return_value=None)
        MockHttpxClient.return_value = mock_client_instance

        resp = await client.get(
            "/api/auth/google/callback?code=https-code&state=https-default-state",
            follow_redirects=False,
        )

    assert resp.status_code == 302
    location = resp.headers["location"]
    assert location.startswith("https://localhost:3010"), (
        f"Redirect must use FRONTEND_URL when set, got: {location}"
    )
    assert "auth_success=google" in location


@pytest.mark.asyncio
async def test_callback_redirect_defaults_to_frontend_port_when_no_frontend_url(client):
    """When FRONTEND_URL is unset, the callback defaults to https://localhost:8000 (→1141).

    Since v4.1.0 frontend+backend are unified on port 8000. The old Vite dev
    server port 3010 no longer listens on fresh installs.
    """
    import os

    env_without_frontend_url = {k: v for k, v in os.environ.items() if k != "FRONTEND_URL"}

    with patch.dict("os.environ", env_without_frontend_url, clear=True):
        resp = await client.get(
            "/api/auth/google/callback?code=fallback-code&state=fallback-state",
            follow_redirects=False,
        )

    assert resp.status_code == 302
    location = resp.headers["location"]
    assert location.startswith("https://localhost:8000"), (
        f"When FRONTEND_URL is unset, redirect must default to https://localhost:8000, got: {location}"
    )


@pytest.mark.asyncio
async def test_drive_oauth_callback_redirects_to_frontend_url(client):
    """Drive OAuth callback must redirect to the frontend, not the backend (→1141).

    The Connect Google Workspace button stores a return_to URL during /drive/auth/url.
    After the OAuth dance, /api/auth/google/callback must redirect to that URL,
    which must be on the frontend host (https://localhost:3010 by default).
    """
    import time
    from unittest.mock import AsyncMock, patch
    from services.oauth_state import drive_oauth_states as _drive_oauth_states

    state = "drive-redirect-test-state"
    _drive_oauth_states[state] = {
        "return_to": "https://localhost:3010/",
        "expires": time.time() + 300,
    }

    with (
        patch("routers.auth._drive_exchange_code"),
        patch("routers.auth._prewarm_all_google_caches", new_callable=AsyncMock),
    ):
        resp = await client.get(
            f"/api/auth/google/callback?code=drive-code&state={state}",
            follow_redirects=False,
        )

    assert resp.status_code == 302
    location = resp.headers["location"]
    assert location.startswith("https://localhost:3010"), (
        f"Drive OAuth callback must redirect to frontend, got: {location}"
    )
    assert "connected=true" in location


@pytest.mark.asyncio
async def test_drive_auth_url_return_to_uses_frontend_url(client):
    """GET /drive/auth/url must produce a return_to URL rooted at the frontend (→1141).

    When FRONTEND_URL is not set, the return_to must default to https://localhost:8000
    (the unified frontend+backend port since v4.1.0).
    """
    import os
    import urllib.parse
    from unittest.mock import patch

    env_without_frontend_url = {k: v for k, v in os.environ.items() if k != "FRONTEND_URL"}

    with (
        patch("routers.drive.can_start_oauth", return_value=True),
        # get_auth_url calls _load_client_config which needs real credentials;
        # mock it to avoid the credential-file requirement in test isolation.
        patch("routers.drive.get_auth_url",
              return_value="https://accounts.google.com/o/oauth2/auth?fake=1"),
        patch.dict("os.environ", env_without_frontend_url, clear=True),
    ):
        resp = await client.get("/api/drive/auth/url", follow_redirects=False)

    assert resp.status_code == 200
    data = resp.json()
    assert "url" in data

    # The redirect URL is the Google authorize URL; the state maps to a return_to.
    # Verify by checking the stored state contains the correct return_to.
    from services.oauth_state import drive_oauth_states as _drive_oauth_states

    found_return_to = None
    for _state_data in _drive_oauth_states.values():
        rt = _state_data.get("return_to", "")
        if rt:
            found_return_to = rt
            break

    assert found_return_to is not None, "No return_to was stored in drive_oauth_states"
    assert found_return_to.startswith("https://localhost:8000"), (
        f"return_to must be rooted at https://localhost:8000, got: {found_return_to}"
    )


# --- GOOGLE_REDIRECT_URI env var override (→1186) ---


@pytest.mark.asyncio
async def test_google_auth_uses_google_redirect_uri_env(client):
    """When GOOGLE_REDIRECT_URI is set, it must be used verbatim as the redirect_uri.

    This allows work setups with HTTPS termination or reverse proxies to pin a
    stable URL that matches what is registered in Google Cloud Console (→1186).
    """
    with (
        patch("routers.auth._google_client_id", return_value="test-client-id"),
        patch.dict("os.environ", {"GOOGLE_REDIRECT_URI": "https://work.youros.example.com/api/auth/google/callback"}),
    ):
        resp = await client.get("/api/auth/google", follow_redirects=False)

    assert resp.status_code == 307
    location = resp.headers["location"]
    assert "work.youros.example.com" in location, (
        f"redirect_uri must use GOOGLE_REDIRECT_URI when set, got: {location}"
    )


@pytest.mark.asyncio
async def test_drive_auth_url_uses_google_redirect_uri_env(client, tmp_path):
    """GOOGLE_REDIRECT_URI must be used in the drive auth URL too (→1186)."""
    creds_path = tmp_path / "google_credentials.json"
    creds_path.write_text('{"web": {"client_id": "test-id", "client_secret": "test-secret"}}')

    with (
        patch("services.google_auth.CREDENTIALS_PATH", creds_path),
        patch.dict("os.environ", {"GOOGLE_REDIRECT_URI": "https://work.youros.example.com/api/auth/google/callback"}),
    ):
        resp = await client.get("/api/drive/auth/url")

    assert resp.status_code == 200
    url = resp.json()["url"]
    assert "work.youros.example.com" in url, (
        f"GOOGLE_REDIRECT_URI must be reflected in drive auth URL, got: {url}"
    )


@pytest.mark.asyncio
async def test_google_callback_uses_google_redirect_uri_env(client):
    """Token exchange in the callback must use GOOGLE_REDIRECT_URI when set (→1186).

    Google's token endpoint rejects the code if redirect_uri doesn't match what
    was used to start the flow. When GOOGLE_REDIRECT_URI is pinned, both the
    authorize and token-exchange calls must use the same value.
    """
    from routers.auth import _oauth_states

    _oauth_states["redirect-env-state"] = True

    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_response.json.return_value = {"access_token": "ya29.test", "refresh_token": "1//test"}

    with (
        patch("routers.auth._google_client_id", return_value="test-client-id"),
        patch("routers.auth._google_client_secret", return_value="test-secret"),
        patch("routers.auth.httpx.AsyncClient") as MockHttpxClient,
        patch("services.settings_store.settings_store") as mock_store,
        patch.dict("os.environ", {"GOOGLE_REDIRECT_URI": "https://work.youros.example.com/api/auth/google/callback"}),
    ):
        mock_client_instance = AsyncMock()
        mock_client_instance.post = AsyncMock(return_value=mock_response)
        mock_client_instance.__aenter__ = AsyncMock(return_value=mock_client_instance)
        mock_client_instance.__aexit__ = AsyncMock(return_value=None)
        MockHttpxClient.return_value = mock_client_instance

        await client.get(
            "/api/auth/google/callback?code=test-code&state=redirect-env-state",
            follow_redirects=False,
        )

    payload = mock_client_instance.post.call_args.kwargs["data"]
    assert payload["redirect_uri"] == "https://work.youros.example.com/api/auth/google/callback", (
        f"Token exchange must use GOOGLE_REDIRECT_URI, got: {payload['redirect_uri']}"
    )


def test_google_connected_reads_token_file(tmp_path):
    """GET /secrets/key-status returns google_connected=true when google_token.json exists."""
    import json
    from unittest.mock import patch
    from fastapi.testclient import TestClient
    from main import app

    token_file = tmp_path / "google_token.json"
    token_file.write_text(json.dumps({"access_token": "ya29.test", "refresh_token": "1//test"}))

    with patch("services.google_auth.TOKEN_PATH", token_file):
        sync_client = TestClient(app)
        resp = sync_client.get("/api/secrets/key-status")

    assert resp.status_code == 200
    data = resp.json()
    assert data.get("google_connected") is True, (
        f"google_connected should be True when token file exists, got: {data}"
    )


def test_read_tokens_recovers_from_trailing_byte_corruption(tmp_path, monkeypatch):
    """A google_token.json with a stray trailing byte must not 500 Calendar/Gmail.

    Regression for the v3.19 release-prep bug: the token file held a valid JSON
    object followed by one extra byte ("Extra data: ... char N"), which made
    every ``json.loads(TOKEN_PATH.read_text())`` raise and 500 calendar/gmail.
    ``_read_tokens`` uses raw_decode to read the first object and self-heals the
    file atomically so the error cannot recur.
    """
    import services.google_auth as ga

    tok = tmp_path / "google_token.json"
    valid = {"access_token": "a", "refresh_token": "r", "scope": "s", "token_type": "Bearer"}
    # Valid object + one stray non-whitespace byte = the "Extra data" corruption.
    # (json.loads tolerates trailing whitespace, so the stray byte must be real.)
    tok.write_text(json.dumps(valid) + "0")
    monkeypatch.setattr(ga, "TOKEN_PATH", tok)

    # Bare json.loads would raise "Extra data"; _read_tokens recovers it.
    got = ga._read_tokens()
    assert got == valid

    # Self-heal: the file is rewritten clean, so a plain json.loads now works.
    json.loads(tok.read_text())


def test_refresh_preserves_scope_when_google_omits_it(tmp_path, monkeypatch):
    """Token refresh must carry the scope field forward when Google omits it.

    Google's refresh response does not always include 'scope' — it is often
    absent when the granted scope is unchanged.  _refresh_if_needed used to
    write new_tokens directly, silently wiping scope.  The next call to
    has_gmail_scope() would then return False and show the 'Gmail access needs
    to be updated' banner even though the user had already consented.

    Fix: setdefault("scope", tokens["scope"]) before writing the new token,
    the same pattern already used for refresh_token.
    """
    import json as _json
    import urllib.request
    from unittest.mock import MagicMock, patch
    import services.google_auth as ga

    tok = tmp_path / "google_token.json"
    original = {
        "access_token": "old_access",
        "refresh_token": "rt",
        "expires_at": 0,  # force a refresh
        "scope": (
            "openid "
            "https://www.googleapis.com/auth/drive "
            "https://www.googleapis.com/auth/calendar "
            "https://www.googleapis.com/auth/gmail.readonly"
        ),
        "token_type": "Bearer",
    }
    tok.write_text(_json.dumps(original))
    monkeypatch.setattr(ga, "TOKEN_PATH", tok)

    # Google's refresh response intentionally omits 'scope'
    refresh_resp = {
        "access_token": "new_access",
        "expires_in": 3600,
        "token_type": "Bearer",
    }
    mock_resp = MagicMock()
    mock_resp.read.return_value = _json.dumps(refresh_resp).encode()
    mock_resp.__enter__ = lambda s: s
    mock_resp.__exit__ = MagicMock(return_value=False)

    with (
        patch.object(ga, "_load_client_config", return_value={"client_id": "cid", "client_secret": "sec"}),
        patch("urllib.request.urlopen", return_value=mock_resp),
    ):
        ga._refresh_if_needed(original)

    saved = _json.loads(tok.read_text())
    assert "gmail.readonly" in saved.get("scope", ""), (
        "scope must be preserved after token refresh when Google omits it; "
        "without this, has_gmail_scope() returns False and shows spurious reconnect banner"
    )


# --- Unified Google OAuth scope (Drive + Calendar + Gmail in one consent) ---


@pytest.mark.asyncio
async def test_drive_auth_url_includes_gmail_scope(client, tmp_path):
    """GET /drive/auth/url must request gmail.readonly so one Google consent
    covers Drive, Calendar, AND Gmail.  Prevents the "reconnect Gmail" banner
    from appearing after a user connects Drive.
    """
    creds_path = tmp_path / "google_credentials.json"
    creds_path.write_text(
        '{"web": {"client_id": "test-id", "client_secret": "test-secret", '
        '"redirect_uris": ["http://localhost"]}}'
    )
    with patch("services.google_auth.CREDENTIALS_PATH", creds_path):
        resp = await client.get("/api/drive/auth/url")
    assert resp.status_code == 200
    url = resp.json()["url"]
    assert "gmail.readonly" in url, (
        f"drive auth URL must include gmail.readonly scope so one connection "
        f"covers Gmail; got: {url}"
    )
    assert "calendar" in url, f"drive auth URL must include calendar scope; got: {url}"
    assert "drive" in url, f"drive auth URL must include drive scope; got: {url}"


@pytest.mark.asyncio
async def test_gmail_auth_url_endpoint_includes_gmail_scope(client, tmp_path):
    """GET /drive/auth/url/gmail must also request gmail.readonly.
    The Gmail reconnect button calls this endpoint; it must use the same
    unified scope set so reconnecting Gmail does not strip Drive or Calendar.
    """
    creds_path = tmp_path / "google_credentials.json"
    creds_path.write_text(
        '{"web": {"client_id": "test-id", "client_secret": "test-secret", '
        '"redirect_uris": ["http://localhost"]}}'
    )
    with patch("services.google_auth.CREDENTIALS_PATH", creds_path):
        resp = await client.get("/api/drive/auth/url/gmail")
    assert resp.status_code == 200
    url = resp.json()["url"]
    assert "gmail.readonly" in url, (
        f"gmail auth URL must include gmail.readonly scope; got: {url}"
    )


@pytest.mark.asyncio
async def test_calendar_auth_url_endpoint_includes_gmail_scope(client, tmp_path):
    """GET /drive/auth/url/calendar must include gmail.readonly.
    Reconnecting from the Calendar page grants the full unified scope set,
    so the user never needs a separate Gmail reconnect step.
    """
    creds_path = tmp_path / "google_credentials.json"
    creds_path.write_text(
        '{"web": {"client_id": "test-id", "client_secret": "test-secret", '
        '"redirect_uris": ["http://localhost"]}}'
    )
    with patch("services.google_auth.CREDENTIALS_PATH", creds_path):
        resp = await client.get("/api/drive/auth/url/calendar")
    assert resp.status_code == 200
    url = resp.json()["url"]
    assert "gmail.readonly" in url, (
        f"calendar auth URL must include gmail.readonly scope; got: {url}"
    )


# --- redirect_uri pinning in state (→token_exchange_failed regression) ---

@pytest.mark.asyncio
async def test_drive_auth_url_stores_redirect_uri_in_state(client, tmp_path):
    """drive_auth_url must store the redirect_uri in drive_oauth_states.

    The callback uses this stored URI for the token exchange. Without it,
    the callback recomputes redirect_uri from request.base_url, which can
    differ from the auth-URL request when proxies change the Host header.
    That mismatch makes Google return redirect_uri_mismatch / token_exchange_failed.
    Covers /drive/auth/url, /drive/auth/url/calendar, and /drive/auth/url/gmail.
    """
    import urllib.parse
    from services.oauth_state import drive_oauth_states as _drive_oauth_states

    creds_path = tmp_path / "google_credentials.json"
    creds_path.write_text(
        '{"web": {"client_id": "test-id", "client_secret": "test-secret", '
        '"redirect_uris": ["http://localhost"]}}'
    )
    for endpoint in ("/api/drive/auth/url", "/api/drive/auth/url/calendar", "/api/drive/auth/url/gmail"):
        _drive_oauth_states.clear()
        with patch("services.google_auth.CREDENTIALS_PATH", creds_path):
            resp = await client.get(endpoint)
        assert resp.status_code == 200
        google_url = resp.json()["url"]
        # Extract the redirect_uri that was embedded in the auth URL.
        parsed = urllib.parse.urlparse(google_url)
        qs = urllib.parse.parse_qs(parsed.query)
        embedded_redirect_uri = qs.get("redirect_uri", [None])[0]
        assert embedded_redirect_uri is not None, f"No redirect_uri in Google auth URL for {endpoint}"
        # Find the state that was stored.
        stored_redirect_uri = None
        for state_data in _drive_oauth_states.values():
            stored_redirect_uri = state_data.get("redirect_uri")
            break
        assert stored_redirect_uri is not None, (
            f"{endpoint}: redirect_uri must be stored in drive_oauth_states so the "
            "callback can replay it without recomputing from request.base_url"
        )
        assert stored_redirect_uri == embedded_redirect_uri, (
            f"{endpoint}: stored redirect_uri '{stored_redirect_uri}' must match "
            f"the one embedded in the Google auth URL '{embedded_redirect_uri}'"
        )


@pytest.mark.asyncio
async def test_drive_callback_uses_state_redirect_uri(client):
    """The callback must replay the redirect_uri stored in state, not recompute it.

    When the Host header differs between the /drive/auth/url request (proxied,
    Host=localhost:3010) and the Google callback request (direct to backend,
    Host=127.0.0.1:8000), recomputing redirect_uri in the callback produces a
    different value from the one sent to Google. Google then returns
    redirect_uri_mismatch → token_exchange_failed. Storing the URI in state
    and replaying it eliminates the mismatch.
    """
    import time
    from unittest.mock import AsyncMock, MagicMock, patch
    from services.oauth_state import drive_oauth_states as _drive_oauth_states

    state = "test-redirect-uri-pin-state"
    pinned_uri = "https://localhost:3010/api/auth/google/callback"
    _drive_oauth_states[state] = {
        "return_to": "https://localhost:3010/gmail",
        "redirect_uri": pinned_uri,
        "expires": time.time() + 300,
    }

    captured = {}

    def _mock_exchange(code, redirect_uri):
        captured["redirect_uri"] = redirect_uri

    with (
        patch("routers.auth._drive_exchange_code", side_effect=_mock_exchange),
        patch("routers.auth._prewarm_all_google_caches", new_callable=AsyncMock),
    ):
        resp = await client.get(
            f"/api/auth/google/callback?code=test-code&state={state}",
            follow_redirects=False,
        )

    assert resp.status_code == 302
    assert captured.get("redirect_uri") == pinned_uri, (
        f"Drive callback must use redirect_uri from state ('{pinned_uri}'), "
        f"not the recomputed value from request.base_url; got: {captured.get('redirect_uri')}"
    )


def test_exchange_code_raises_with_google_error_name(tmp_path):
    """exchange_code must surface Google's error name in the RuntimeError message.

    urllib.error.HTTPError.args[0] is just 'HTTP Error 400: Bad Request'; the
    actionable detail (e.g. redirect_uri_mismatch, invalid_grant) lives in the
    JSON response body. Without reading the body the caller's logger only sees
    the opaque HTTP status, making the failure impossible to diagnose from logs.
    """
    import io
    import urllib.error
    from unittest.mock import patch
    from services.google_auth import exchange_code

    creds_path = tmp_path / "google_credentials.json"
    creds_path.write_text(
        '{"web": {"client_id": "test-id", "client_secret": "test-secret"}}'
    )
    error_body = b'{"error": "redirect_uri_mismatch", "error_description": "Redirect URI mismatch."}'
    http_err = urllib.error.HTTPError(
        url="https://oauth2.googleapis.com/token",
        code=400,
        msg="Bad Request",
        hdrs={},
        fp=io.BytesIO(error_body),
    )
    with (
        patch("services.google_auth.CREDENTIALS_PATH", creds_path),
        patch("urllib.request.urlopen", side_effect=http_err),
    ):
        with pytest.raises(RuntimeError, match="redirect_uri_mismatch"):
            exchange_code("test-code", "https://127.0.0.1:8000/api/auth/google/callback")
