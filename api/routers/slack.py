"""Slack integration endpoints."""

from __future__ import annotations

import os
import secrets
import time
import urllib.parse
from typing import Optional

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from models.schemas import TaskCreate
from routers.tasks import create_task
from services import connections_cache, recent_deletes
from services import slack as slack_service
from services.slack import _validate_team_id
from services import slack_reply as slack_reply_service

router = APIRouter(tags=["slack"])


def _require_valid_team_id(team_id: Optional[str]) -> Optional[str]:
    """Validate optional team_id query/body parameters before hitting disk."""
    if team_id is None:
        return None
    try:
        return _validate_team_id(team_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Invalid Slack team_id.") from exc


def _frontend_url(request: Request) -> str:
    return os.environ.get("FRONTEND_URL") or str(request.base_url).rstrip("/")

# Cache key used by the in-memory TTL cache around /slack/status.
_SLACK_STATUS_CACHE_KEY = "slack_status"

# OAuth settings: check settings store first, fall back to environment.
from services.settings_store import settings_store as _slack_settings

def _get_slack_client_id() -> str:
    return str(_slack_settings.get("slack_client_id", "") or os.getenv("SLACK_CLIENT_ID", ""))

def _get_slack_client_secret() -> str:
    return str(_slack_settings.get("slack_client_secret", "") or os.getenv("SLACK_CLIENT_SECRET", ""))

def _get_slack_redirect_uri() -> str:
    from config import get_local_api_base_url

    base = get_local_api_base_url(host="localhost", default_protocol="https")
    return str(
        _slack_settings.get("slack_redirect_uri", "")
        or os.getenv("SLACK_REDIRECT_URI", "")
        or f"{base}/api/slack/callback"
    )

# Bot scopes needed for reading channels and posting messages
SLACK_BOT_SCOPES = "channels:read,channels:history,chat:write,groups:read,groups:history,users:read"
SLACK_USER_SCOPES = "search:read"

# Bounded TTL store for Slack OAuth CSRF state tokens (state -> expiry epoch).
_SLACK_STATE_TTL_SECONDS = 600
_SLACK_STATE_MAX_ENTRIES = 256
_SLACK_OAUTH_STATES: dict[str, float] = {}


def _prune_slack_oauth_states(now: Optional[float] = None) -> None:
    """Drop expired OAuth state entries and enforce the upper bound."""
    ts = time.time() if now is None else now
    expired = [token for token, exp in _SLACK_OAUTH_STATES.items() if exp <= ts]
    for token in expired:
        _SLACK_OAUTH_STATES.pop(token, None)
    while len(_SLACK_OAUTH_STATES) >= _SLACK_STATE_MAX_ENTRIES:
        oldest = next(iter(_SLACK_OAUTH_STATES))
        _SLACK_OAUTH_STATES.pop(oldest, None)


def _mint_slack_oauth_state() -> str:
    """Create and record a one-time cryptographic OAuth state token."""
    now = time.time()
    _prune_slack_oauth_states(now)
    state = secrets.token_urlsafe(32)
    _SLACK_OAUTH_STATES[state] = now + _SLACK_STATE_TTL_SECONDS
    return state


def _consume_slack_oauth_state(state: str) -> bool:
    """Validate and consume a non-empty OAuth state token. Returns True once."""
    if not state:
        return False
    now = time.time()
    _prune_slack_oauth_states(now)
    expires = _SLACK_OAUTH_STATES.pop(state, None)
    return expires is not None and expires > now


@router.get("/slack/auth")
async def slack_auth():
    """Return the Slack OAuth URL to initiate the connection flow."""
    if not _get_slack_client_id():
        raise HTTPException(
            status_code=500,
            detail="Slack is not configured. Add your Slack Client ID and Secret in Settings.",
        )

    state = _mint_slack_oauth_state()
    params = {
        "client_id": _get_slack_client_id(),
        "scope": SLACK_BOT_SCOPES,
        "user_scope": SLACK_USER_SCOPES,
        "redirect_uri": _get_slack_redirect_uri(),
        "state": state,
    }
    url = "https://slack.com/oauth/v2/authorize?" + urllib.parse.urlencode(params)
    return {"url": url}


@router.get("/slack/callback")
async def slack_callback(request: Request, code: str = "", state: str = ""):
    """Handle the OAuth callback from Slack."""
    if not code:
        raise HTTPException(status_code=400, detail="No authorization code received.")
    if not _consume_slack_oauth_state(state):
        raise HTTPException(status_code=400, detail="Invalid or missing OAuth state.")
    if not _get_slack_client_id() or not _get_slack_client_secret():
        raise HTTPException(status_code=500, detail="Slack OAuth not configured.")

    try:
        await slack_service.exchange_code(
            code=code,
            client_id=_get_slack_client_id(),
            client_secret=_get_slack_client_secret(),
            redirect_uri=_get_slack_redirect_uri(),
        )
    except RuntimeError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    # Redirect back to the Slack page in the frontend
    from fastapi.responses import RedirectResponse
    return RedirectResponse(url=f"{_frontend_url(request)}/slack?connected=true")


def _compute_slack_status() -> dict:
    """Pure function that resolves the Slack status payload from disk."""
    connected = slack_service.is_connected()
    team = slack_service.get_team_info() if connected else None
    return {
        "connected": connected,
        "team_name": team.get("team_name", "") if team else "",
        "team_id": team.get("team_id", "") if team else "",
        "configured": bool(_get_slack_client_id()),
    }


@router.get("/slack/status")
async def slack_status():
    """Return Slack connection status.

    Served from an in-memory TTL cache so repeat polls within the same
    minute return in sub-millisecond time. Connect and disconnect paths
    invalidate the cache so the UI sees state changes on the next poll.
    """
    return connections_cache.get_or_compute(
        _SLACK_STATUS_CACHE_KEY,
        _compute_slack_status,
    )


@router.get("/slack/workspaces")
async def slack_workspaces():
    """List all connected Slack workspaces."""
    return {"workspaces": slack_service.list_workspaces()}


@router.get("/slack/channels")
async def slack_channels(team_id: Optional[str] = None):
    """List available Slack channels. Pass team_id to target a specific workspace."""
    team_id = _require_valid_team_id(team_id)
    if not slack_service.is_connected():
        raise HTTPException(status_code=401, detail="Not connected to Slack.")

    try:
        channels = await slack_service.list_channels(team_id=team_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc

    return {"channels": channels}


@router.get("/slack/messages/{channel_id}")
async def slack_messages(channel_id: str, limit: int = 50, team_id: Optional[str] = None):
    """Fetch recent messages from a Slack channel."""
    team_id = _require_valid_team_id(team_id)
    if not slack_service.is_connected():
        raise HTTPException(status_code=401, detail="Not connected to Slack.")

    try:
        messages = await slack_service.fetch_messages(channel_id, limit=limit, team_id=team_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc

    return {"messages": messages}


class SlackSendRequest(BaseModel):
    channel_id: str
    text: str
    team_id: Optional[str] = None


@router.post("/slack/send")
async def slack_send(req: SlackSendRequest):
    """Send a message to a Slack channel."""
    validated_team_id = _require_valid_team_id(req.team_id)
    if not slack_service.is_connected():
        raise HTTPException(status_code=401, detail="Not connected to Slack.")

    if not req.text.strip():
        raise HTTPException(status_code=400, detail="Message text cannot be empty.")

    try:
        result = await slack_service.post_message(req.channel_id, req.text, team_id=validated_team_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc

    return result


class SlackCredentials(BaseModel):
    client_id: str
    client_secret: str


@router.post("/slack/credentials")
async def save_slack_credentials(body: SlackCredentials):
    """Save Slack OAuth credentials to the settings store.

    This lets users configure Slack directly from the Settings page
    instead of editing .env files.
    """
    cid = body.client_id.strip()
    secret = body.client_secret.strip()
    if not cid or not secret:
        raise HTTPException(status_code=400, detail="Both Client ID and Client Secret are required.")
    _slack_settings.update({"slack_client_id": cid, "slack_client_secret": secret})
    return {"ok": True, "configured": True}


class SlackTokenConnect(BaseModel):
    access_token: str
    app_id: Optional[str] = ""


@router.post("/slack/connect-token")
async def slack_connect_token(body: SlackTokenConnect):
    """Connect Slack by pasting a Bot Access Token + App ID.

    Uses Slack's own terms: the user copies their Access Token (starts with
    xoxb-) and App ID from their Slack app instead of running the OAuth
    round-trip. The token is validated live against Slack before we store it.
    """
    try:
        result = await slack_service.connect_with_token(body.access_token, body.app_id or "")
    except RuntimeError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"connected": True, **result}


@router.delete("/slack/disconnect")
async def slack_disconnect(team_id: Optional[str] = None):
    """Remove Slack tokens and disconnect. Pass team_id to disconnect a specific workspace."""
    team_id = _require_valid_team_id(team_id)
    try:
        slack_service.disconnect(team_id=team_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    recent_deletes.record_id("slack-connection")
    return {"ok": True}


# --- Follow-ups (flagged messages) ---

from services import slack_followups as followups_service  # noqa: E402


class SlackFollowupRequest(BaseModel):
    channel_id: str
    channel_name: str
    ts: str
    user: str
    text: str


@router.post("/slack/followups")
async def add_followup(req: SlackFollowupRequest):
    """Flag a Slack message for follow-up."""
    if not slack_service.is_connected():
        raise HTTPException(status_code=401, detail="Not connected to Slack.")

    permalink = await slack_service.get_message_permalink(req.channel_id, req.ts)
    row = followups_service.add_followup(
        channel_id=req.channel_id,
        channel_name=req.channel_name,
        ts=req.ts,
        user=req.user,
        text=req.text,
        permalink=permalink,
    )
    return row


@router.get("/slack/followups")
async def list_followups():
    """Return all flagged follow-ups, newest first."""
    if not slack_service.is_connected():
        raise HTTPException(status_code=401, detail="Not connected to Slack.")
    return {"followups": followups_service.list_followups()}


@router.delete("/slack/followups/{followup_id}")
async def delete_followup(followup_id: str):
    """Remove a flagged follow-up by id."""
    if not slack_service.is_connected():
        raise HTTPException(status_code=401, detail="Not connected to Slack.")
    removed = followups_service.remove_followup(followup_id)
    if not removed:
        raise HTTPException(status_code=404, detail="Follow-up not found.")
    return {"ok": True}


@router.get("/slack/followups/count")
async def followup_count():
    """Return the number of flagged follow-ups (for the sidebar badge)."""
    if not slack_service.is_connected():
        raise HTTPException(status_code=401, detail="Not connected to Slack.")
    return {"count": followups_service.count()}


# --- Draft + send replies via configured default AI provider ---


class SlackDraftReplyBody(BaseModel):
    channel_id: str
    ts: str


class SlackReplyBody(BaseModel):
    channel_id: str
    ts: str
    text: str


@router.post("/slack/draft_reply")
async def slack_draft_reply(body: SlackDraftReplyBody) -> dict:
    """Draft a Slack thread reply using the configured default AI provider."""
    if not slack_service.is_connected():
        raise HTTPException(status_code=401, detail="Not connected to Slack.")

    try:
        draft = await slack_reply_service.draft_reply(body.channel_id, body.ts)
        return {"ok": True, "draft": draft}
    except RuntimeError as exc:
        low = str(exc).lower()
        if "not connected" in low or "no ai provider connected" in low:
            return {
                "ok": False,
                "error": "Connect an AI account in Settings to draft Slack replies.",
                "needs_ai": True,
                "needs_gemini": True,
            }
        return {"ok": False, "error": str(exc)}


@router.post("/slack/reply")
async def slack_reply(body: SlackReplyBody) -> dict:
    """Send a threaded reply to a Slack message."""
    if not slack_service.is_connected():
        raise HTTPException(status_code=401, detail="Not connected to Slack.")

    try:
        result = await slack_reply_service.send_reply(body.channel_id, body.ts, body.text)
        return result
    except RuntimeError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


# --- Promote a Slack message to a tracked task (needle) ---


class SlackPromoteRequest(BaseModel):
    channel_id: str
    ts: str


@router.post("/slack/triage/promote")
async def slack_triage_promote(body: SlackPromoteRequest) -> dict:
    """Convert a Slack message into a tracked task (needle)."""
    if not slack_service.is_connected():
        raise HTTPException(status_code=401, detail="Not connected to Slack.")

    messages = await slack_service.fetch_messages(body.channel_id, limit=100)
    msg = next((m for m in messages if m["ts"] == body.ts), None)
    if msg is None:
        raise HTTPException(status_code=404, detail="Message not found.")

    text = msg.get("text", "") or ""
    permalink = await slack_service.get_message_permalink(body.channel_id, body.ts)

    title = text[:57] + "..." if len(text) > 60 else text
    description = f"From Slack:\n\n{text}"
    if permalink:
        description += f"\n\n{permalink}"

    result = await create_task(
        TaskCreate(
            title=title,
            priority="P2",
            description=description,
            source="slack",
            source_ref=permalink or body.ts,
        )
    )
    return {"ok": True, **result}
