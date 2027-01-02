import asyncio
from pathlib import Path
import re
import shutil
from urllib.parse import urlparse

from fastapi import APIRouter, HTTPException, Query, Request

from services.native_approval import authorize, your_host_phrase
from services.remote_access import is_remote_request
from services.keep_awake import get_keep_awake_status, sync_keep_awake
from services import antigravity_provider
from services import claude_code_provider
from services import gemini_cli_provider
from services.ostk import ostk
from services.settings_store import (
    VALID_AGENT_PERMISSION_MODES,
    settings_store,
)
from services.standing_instructions_generator import suggest_standing_instructions
from services.youros_paths import youros_home

router = APIRouter(tags=["settings"])

# Fields whose names look like stored credentials. The GET response masks
# their values so a page script, browser extension, or captured log never
# sees a saved key (→2684). PATCH and PUT treat them as write-only: a
# masked or empty value coming back in never overwrites the stored one.
_SECRET_NAME_RE = re.compile(
    r"(api[_-]?key|secret|token|password|credential|private[_-]?key)",
    re.IGNORECASE,
)
_MASK_PREFIX = "****"


def _is_secret_name(name) -> bool:
    return isinstance(name, str) and bool(_SECRET_NAME_RE.search(name))


def _mask_value(value: str) -> str:
    """Show only the last 4 characters, and nothing for short values."""
    if len(value) >= 8:
        return _MASK_PREFIX + value[-4:]
    return _MASK_PREFIX


def _looks_masked(value: str) -> bool:
    return value.startswith((_MASK_PREFIX, "***", "\u2022\u2022\u2022"))


def _mask_secrets(obj, top_level: bool = False):
    """Return a copy of obj with every secret-named string value masked.

    At the top level of the settings response, also adds a has_<field>
    boolean next to each secret field so the UI can tell "saved" apart
    from "never set" without ever seeing the stored value.
    """
    if isinstance(obj, dict):
        out = {}
        for key, value in obj.items():
            if _is_secret_name(key) and isinstance(value, str):
                out[key] = _mask_value(value) if value else value
                if top_level:
                    out[f"has_{key}"] = bool(value)
            elif isinstance(value, (dict, list)):
                out[key] = _mask_secrets(value)
            else:
                out[key] = value
        return out
    if isinstance(obj, list):
        return [_mask_secrets(item) for item in obj]
    return obj


def _restore_masked_in_entry(entry: dict, stored_entry) -> dict:
    """Swap masked or empty secret values in one list entry back to the
    stored real values, so echoing a masked entry never corrupts it."""
    out = {}
    stored_entry = stored_entry if isinstance(stored_entry, dict) else {}
    for key, value in entry.items():
        if (
            isinstance(key, str)
            and key.startswith("has_")
            and _is_secret_name(key[len("has_"):])
        ):
            # Response-only saved-or-not flag echoed back from the list
            # endpoint (→2686); never write it to the settings file.
            continue
        if _is_secret_name(key) and isinstance(value, str) and (
            value == "" or _looks_masked(value)
        ):
            stored_value = stored_entry.get(key)
            if isinstance(stored_value, str) and stored_value:
                out[key] = stored_value
            elif value == "":
                # Nothing stored to protect; keep the blank (new entries
                # legitimately arrive with an empty token).
                out[key] = value
            # A masked value with nothing stored is dropped entirely.
        else:
            out[key] = value
    return out


def _scrub_incoming_list(items: list, stored_items: list) -> list:
    """Protect secret fields inside a list that replaces the stored one
    wholesale (mcp_servers). Entries are matched to their stored
    counterpart by name, then url, then position."""
    out = []
    for idx, item in enumerate(items):
        if not isinstance(item, dict):
            out.append(item)
            continue
        stored_match = None
        for field in ("name", "url"):
            if stored_match is None and item.get(field):
                for s in stored_items:
                    if isinstance(s, dict) and s.get(field) == item.get(field):
                        stored_match = s
                        break
        if stored_match is None and idx < len(stored_items) and isinstance(stored_items[idx], dict):
            stored_match = stored_items[idx]
        out.append(_restore_masked_in_entry(item, stored_match))
    return out


_CLEAR_SECRET_SENTINEL = "__CLEAR__"


def _scrub_incoming_secrets(body: dict, stored: dict, *, top_level: bool = True) -> dict:
    """Make secret fields safe on the way in.

    Masked placeholder values and empty strings are dropped so untouched form
    inputs never overwrite a stored key. Explicit ``None`` or ``"__CLEAR__"``
    on a top-level secret key clears it to ``""``. Response-only has_<field>
    flags are stripped so they never reach the file.
    """
    out = {}
    stored = stored if isinstance(stored, dict) else {}
    for key, value in body.items():
        if (
            isinstance(key, str)
            and key.startswith("has_")
            and _is_secret_name(key[len("has_"):])
        ):
            continue
        if _is_secret_name(key):
            if value is None:
                if top_level:
                    out[key] = ""
                continue
            if isinstance(value, str):
                if value == _CLEAR_SECRET_SENTINEL:
                    if top_level:
                        out[key] = ""
                    continue
                if value == "" or _looks_masked(value):
                    continue
                out[key] = value
                continue
        if isinstance(value, dict):
            stored_child = stored.get(key)
            out[key] = _scrub_incoming_secrets(
                value,
                stored_child if isinstance(stored_child, dict) else {},
                top_level=False,
            )
        elif isinstance(value, list):
            stored_child = stored.get(key)
            out[key] = _scrub_incoming_list(
                value, stored_child if isinstance(stored_child, list) else []
            )
        else:
            out[key] = value
    return out


def _validate_mcp_servers(mcp_servers) -> None:
    """Reject obviously bad MCP server URLs.

    A URL is bad if the scheme is not http or https, or if a port is
    present but not a valid integer between 1 and 65535. Raises
    HTTPException(400) with a plain-language error if any entry is bad.
    """
    if not isinstance(mcp_servers, list):
        raise HTTPException(
            status_code=400,
            detail="mcp_servers must be a list",
        )

    for idx, server in enumerate(mcp_servers):
        if not isinstance(server, dict):
            continue
        url = server.get("url")
        if url is None:
            # No URL supplied, nothing to check on this entry.
            continue
        if not isinstance(url, str) or not url.strip():
            raise HTTPException(
                status_code=400,
                detail="MCP server URL must start with http:// or https://",
            )

        parsed = urlparse(url.strip())
        if parsed.scheme not in ("http", "https"):
            raise HTTPException(
                status_code=400,
                detail="MCP server URL must start with http:// or https://",
            )
        if not parsed.netloc:
            raise HTTPException(
                status_code=400,
                detail="MCP server URL must start with http:// or https://",
            )

        # urlparse raises ValueError on invalid ports when .port is accessed.
        try:
            port = parsed.port
        except ValueError:
            raise HTTPException(
                status_code=400,
                detail="MCP server URL port must be a number between 1 and 65535",
            )
        if port is not None and not (1 <= port <= 65535):
            raise HTTPException(
                status_code=400,
                detail="MCP server URL port must be a number between 1 and 65535",
            )


VALID_GEMINI_PATHWAYS: frozenset[str] = frozenset({
    "auto",
    "antigravity",
    "gemini_cli",
    "api_key",
})


def _validate_agent_permission_mode(value) -> str:
    """Reject unknown personal permission modes with a plain-English 400."""
    if not isinstance(value, str) or value.strip() not in VALID_AGENT_PERMISSION_MODES:
        raise HTTPException(
            status_code=400,
            detail="agent_permission_mode must be 'autonomous' or 'ask_before_edits'",
        )
    return value.strip()


def _validate_gemini_pathway(value) -> str:
    """Reject unknown Gemini pathway values with a plain-English 400."""
    if not isinstance(value, str) or value.strip() not in VALID_GEMINI_PATHWAYS:
        raise HTTPException(
            status_code=400,
            detail="gemini_pathway must be 'auto', 'antigravity', 'gemini_cli', or 'api_key'",
        )
    return value.strip()


VALID_CLAUDE_PATHWAYS: frozenset[str] = frozenset({"auto", "claude_plan", "google_plan", "api_key"})


def _claude_choice_updates(body: dict, current: dict) -> dict:
    """Keep the two places that choose how Claude is paid for in step."""
    from services.chat_providers import claude_choice_updates

    chosen = {k: v for k, v in body.items() if k in ("chat_backend_preference", "claude_pathway")}
    if len(chosen) == 2:
        # A whole settings page was sent. Only what differs was just chosen.
        chosen = {k: v for k, v in chosen.items() if v != current.get(k, "auto")}
    return claude_choice_updates(chosen, current)


def _validate_claude_pathway(value) -> str:
    """Reject unknown Claude pathway values with a plain-English 400."""
    if not isinstance(value, str) or value.strip() not in VALID_CLAUDE_PATHWAYS:
        raise HTTPException(
            status_code=400,
            detail="claude_pathway must be 'auto', 'claude_plan', 'google_plan', or 'api_key'",
        )
    return value.strip()


def _validate_hhmm_time(field_name: str, value) -> str:
    """Validate an HH:MM 24-hour local schedule time string."""
    if not isinstance(value, str):
        raise HTTPException(status_code=400, detail=f"{field_name} must be an HH:MM time string")
    raw = value.strip()
    parts = raw.split(":")
    if len(parts) != 2 or not parts[0].isdigit() or not parts[1].isdigit():
        raise HTTPException(status_code=400, detail=f"{field_name} must be formatted as HH:MM")
    hour, minute = int(parts[0]), int(parts[1])
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise HTTPException(status_code=400, detail=f"{field_name} must be a valid 24-hour time")
    return f"{hour:02d}:{minute:02d}"


def _validate_review_gate_fields(body: dict, current: dict) -> None:
    """Validate review gate settings fields with plain-English 400 errors."""
    from services.settings_store import (
        MAX_REVIEW_GATE_MAX_REVISIONS,
        MIN_REVIEW_GATE_MAX_REVISIONS,
        VALID_REVIEW_GATE_REVIEWERS,
    )

    if "review_gate_reviewer" in body:
        raw_rev = body["review_gate_reviewer"]
        if raw_rev is None or (isinstance(raw_rev, str) and not raw_rev.strip()):
            body["review_gate_reviewer"] = None
        elif isinstance(raw_rev, str) and raw_rev.strip().lower() in VALID_REVIEW_GATE_REVIEWERS:
            body["review_gate_reviewer"] = raw_rev.strip().lower()
        else:
            raise HTTPException(
                status_code=400,
                detail="review_gate_reviewer must be 'codex', 'claude', 'gemini', or null",
            )

    if "review_gate_max_revisions" in body:
        raw_max = body["review_gate_max_revisions"]
        if (
            isinstance(raw_max, bool)
            or not isinstance(raw_max, int)
            or not (MIN_REVIEW_GATE_MAX_REVISIONS <= raw_max <= MAX_REVIEW_GATE_MAX_REVISIONS)
        ):
            raise HTTPException(
                status_code=400,
                detail="review_gate_max_revisions must be a whole number from 0 to 5",
            )

    if "review_gate_enabled" in body:
        if not isinstance(body["review_gate_enabled"], bool):
            raise HTTPException(
                status_code=400,
                detail="review_gate_enabled must be true or false",
            )

    if "review_gate_visual_preview_enabled" in body:
        if not isinstance(body["review_gate_visual_preview_enabled"], bool):
            raise HTTPException(
                status_code=400,
                detail="review_gate_visual_preview_enabled must be true or false",
            )

    if "review_gate_preview_url" in body:
        from services.settings_store import validate_review_gate_preview_url
        try:
            body["review_gate_preview_url"] = validate_review_gate_preview_url(
                body["review_gate_preview_url"]
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    effective_enabled = body.get(
        "review_gate_enabled", bool(current.get("review_gate_enabled", False))
    )
    effective_reviewer = (
        body["review_gate_reviewer"]
        if "review_gate_reviewer" in body
        else current.get("review_gate_reviewer")
    )
    if effective_enabled and not effective_reviewer:
        raise HTTPException(
            status_code=400,
            detail="Pick a reviewer (Codex, Claude, or Gemini) before turning on independent review before merge.",
        )


@router.get("/settings")
async def get_settings():
    data = _mask_secrets(settings_store.load(), top_level=True)
    # Always tell the UI whether an Anthropic key is saved, even when the
    # field has never been written to the settings file.
    data.setdefault("has_anthropic_api_key", False)
    data["keep_awake_on_ac"] = bool(data.get("keep_awake_on_ac", False))
    try:
        data["keep_awake_status"] = get_keep_awake_status()
    except Exception:
        data["keep_awake_status"] = {
            "enabled": data["keep_awake_on_ac"],
            "active": False,
            "supported": False,
            "platform": "",
        }
    return data


def _contains_credentials(value) -> bool:
    if isinstance(value, dict):
        return any(_is_secret_name(k) or _contains_credentials(v) for k, v in value.items())
    if isinstance(value, list):
        return any(_contains_credentials(item) for item in value)
    return False


async def _guard_settings(body: dict, current: dict):
    if is_remote_request() and (_contains_credentials(body) or "mcp_servers" in body):
        raise HTTPException(403, f"Manage credentials and tool servers on {your_host_phrase()}.")
    changes = [key for key, value in body.items()
               if (_is_secret_name(key) or _contains_credentials(value) or _contains_credentials(current.get(key)))
               and value != current.get(key)]
    prompts = []
    if "mcp_servers" in body and body["mcp_servers"] != current.get("mcp_servers"):
        prompts.append(("settings.tools", "local tool server configuration"))
        changes = [key for key in changes if key != "mcp_servers"]
    if changes:
        prompts.append(("settings.credentials", ", ".join(changes)))
    policy = {k: v for k, v in body.items() if k.startswith("review_gate_") and v != current.get(k)}
    if policy:
        if current.get("review_gate_enabled") and body.get("review_gate_enabled") is False:
            prompts.append(("review.disable", "all future merges"))
        else:
            prompts.append(("review.policy", str(policy)))
    if len(prompts) > 1:
        raise HTTPException(400, "Save credentials, tool servers and review settings separately.")
    if prompts:
        await authorize(*prompts[0])
        if settings_store.load() != current:
            raise HTTPException(409, "Settings changed during approval. Refresh and try again.")


@router.put("/settings")
async def update_settings(body: dict, request: Request = None):
    body = dict(body)
    ent_in_body = "enterprise_enabled" in body
    secret_in_body = any(_is_secret_name(k) for k in body)
    if "mcp_servers" in body:
        _validate_mcp_servers(body["mcp_servers"])
    if "agent_permission_mode" in body:
        body["agent_permission_mode"] = _validate_agent_permission_mode(
            body["agent_permission_mode"]
        )
    if "gemini_pathway" in body:
        body["gemini_pathway"] = _validate_gemini_pathway(body["gemini_pathway"])
    if "claude_pathway" in body:
        body["claude_pathway"] = _validate_claude_pathway(body["claude_pathway"])
    for time_field in ("briefing_morning_time", "briefing_evening_time"):
        if time_field in body:
            body[time_field] = _validate_hhmm_time(time_field, body[time_field])
    current_settings = settings_store.load()
    _validate_review_gate_fields(body, current_settings)
    body.update(_claude_choice_updates(body, current_settings))
    body = _scrub_incoming_secrets(body, current_settings)
    await _guard_settings(body, current_settings)
    settings_store.update(body)
    if "keep_awake_on_ac" in body:
        try:
            sync_keep_awake(bool(body["keep_awake_on_ac"]))
        except Exception:
            pass
    if ent_in_body or secret_in_body:
        from services import chat_providers

        chat_providers._clear_api_key_cache()
    if ent_in_body and bool(body.get("enterprise_enabled")) and request is not None:
        from main import ensure_work_schedulers_started

        await ensure_work_schedulers_started(request.app)
    if "mcp_servers" in body or "agent_permission_mode" in body:
        # Approved servers or permission flags for chat may have changed;
        # discard warm chat workers so no turn runs with stale permissions.
        claude_code_provider.evict_all_warm_procs()
    if "active_repo_path" in body and body.get("active_repo_path") != current_settings.get("active_repo_path"):
        try:
            from services.decisions_store import ensure_decisions_mirror
            target_repo = body.get("active_repo_path") or None
            await asyncio.to_thread(ensure_decisions_mirror, target_repo)
        except Exception:
            pass
    return {"result": "saved"}


@router.patch("/settings")
async def patch_settings(body: dict, request: Request = None):
    body = dict(body)
    ent_in_body = "enterprise_enabled" in body
    secret_in_body = any(_is_secret_name(k) for k in body)
    if "mcp_servers" in body:
        _validate_mcp_servers(body["mcp_servers"])
    if "agent_permission_mode" in body:
        body["agent_permission_mode"] = _validate_agent_permission_mode(
            body["agent_permission_mode"]
        )
    if "gemini_pathway" in body:
        body["gemini_pathway"] = _validate_gemini_pathway(body["gemini_pathway"])
    if "claude_pathway" in body:
        body["claude_pathway"] = _validate_claude_pathway(body["claude_pathway"])
    for time_field in ("briefing_morning_time", "briefing_evening_time"):
        if time_field in body:
            body[time_field] = _validate_hhmm_time(time_field, body[time_field])
    current_settings = settings_store.load()
    _validate_review_gate_fields(body, current_settings)
    body.update(_claude_choice_updates(body, current_settings))
    # Observability for onboarded flips. Users have hit cases where the
    # onboarded flag flips from false back to true without an obvious
    # trigger, so log the payload and referer to see which path
    # did the write next time it happens. Only onboarded/tour flips
    # are logged to keep settings PATCH traffic clean.
    if "onboarded" in body or "tour_complete" in body:
        referer = ""
        ua = ""
        try:
            if request is not None:
                referer = request.headers.get("referer", "")
                ua = request.headers.get("user-agent", "")
        except Exception:
            pass
        import logging as _logging
        _logging.getLogger("settings").info(
            "settings.onboarded_flip payload=%s referer=%s ua=%s",
            {k: body[k] for k in ("onboarded", "tour_complete") if k in body},
            referer,
            ua[:80],
        )
    body = _scrub_incoming_secrets(body, current_settings)
    await _guard_settings(body, current_settings)
    settings_store.update(body)
    if "keep_awake_on_ac" in body:
        try:
            sync_keep_awake(bool(body["keep_awake_on_ac"]))
        except Exception:
            pass
    if ent_in_body or secret_in_body:
        from services import chat_providers

        chat_providers._clear_api_key_cache()
    if ent_in_body and bool(body.get("enterprise_enabled")) and request is not None:
        from main import ensure_work_schedulers_started

        await ensure_work_schedulers_started(request.app)
    if "mcp_servers" in body or "agent_permission_mode" in body:
        # Approved servers or permission flags for chat may have changed;
        # discard warm chat workers so no turn runs with stale permissions.
        claude_code_provider.evict_all_warm_procs()
    if "active_repo_path" in body and body.get("active_repo_path") != current_settings.get("active_repo_path"):
        try:
            from services.decisions_store import ensure_decisions_mirror
            target_repo = body.get("active_repo_path") or None
            await asyncio.to_thread(ensure_decisions_mirror, target_repo)
        except Exception:
            pass
    try:
        from services.tracing import trace_event as _trace_event
        _trace_event("settings_patch", keys=list(body.keys()))
    except Exception:
        pass
    return {"result": "updated"}


@router.get("/settings/chat-backend-status")
async def chat_backend_status(force: bool = False):
    """Report whether local subscription programs (Claude, Gemini) are ready.

    The Settings page uses this to show live ready/not-ready indicators
    next to the backend options so the user can see at a glance whether
    they can flip to the subscription pathway.
    """
    import asyncio

    # Run all three readiness probes concurrently, honoring the provider TTL
    # caches on routine Settings polls unless force=True is requested.
    claude_available, gemini_available, antigravity = await asyncio.gather(
        claude_code_provider.is_claude_code_available(force=force),
        gemini_cli_provider.is_gemini_cli_available(force=force),
        antigravity_provider.status(force=force),
    )
    preference = settings_store.get("chat_backend_preference", "auto")
    return {
        "antigravity": antigravity,
        "claude_code_available": claude_available,
        "gemini_cli_available": gemini_available,
        "preference": preference,
    }


@router.post("/settings/standing-instructions/suggest")
async def suggest_standing_instructions_endpoint():
    """Return 5 to 10 auto-drafted standing instructions for the user.

    The Settings page shows a "Suggest for me" button so the user does
    not have to write their instructions from a blank textarea. The
    Usage page's "Save standing instructions to raise this" link also
    calls this endpoint so one click gets the user a checklist they
    can edit. Suggestions are drawn from the user's real patterns
    (chat history, feedback memory, connected apps). Safe fallback
    when no API key is configured so the UI is never empty.
    """
    suggestions = await suggest_standing_instructions()
    return {"suggestions": suggestions}


@router.get("/settings/mcp-servers")
async def list_mcp_servers():
    """Return MCP servers from ostk alongside manually configured ones.

    Combines servers from two sources:
    - ostk-managed servers (configured in HUMANFILE via ``ostk mcp list``)
    - Manually added servers (stored in settings.json)

    Manual entries carry saved connection tokens, so each one is masked
    the same way GET /settings is (→2684): the token shows only its last
    4 characters and a has_auth_token flag says whether one is saved.
    PATCH/PUT already treat masked values as write-only, so echoing a
    masked entry back never corrupts the stored token (→2686).
    """
    ostk_servers = await ostk.mcp_list()
    manual_servers = [
        _mask_secrets(server, top_level=True) if isinstance(server, dict) else server
        for server in settings_store.get("mcp_servers", [])
    ]
    return {
        "ostk_servers": ostk_servers,
        "manual_servers": manual_servers,
    }


@router.get("/settings/probe")
async def get_probe_status():
    """Get the last probe result from settings."""
    result = settings_store.get("last_probe_result")
    return {"last_probe_result": result}


def _wipe_user_data_dir(data_dir: Path) -> None:
    if not data_dir.exists():
        return
    for item in data_dir.iterdir():
        if item.name == "settings.json":
            continue
        if item.is_symlink() or item.is_file():
            item.unlink()
        elif item.is_dir():
            shutil.rmtree(item)
        else:
            item.unlink(missing_ok=True)


@router.delete("/settings/data")
async def wipe_user_data(
    request: Request,
    confirm: bool = Query(default=False),
):
    """Delete all user data inside ~/.youros/ except settings.json."""
    import config

    header_val = (request.headers.get("x-youros-confirm") or "").strip().lower()
    header_confirmed = header_val in {"1", "true", "yes"}
    if not (confirm or header_confirmed):
        raise HTTPException(
            status_code=400,
            detail="Confirmation required: pass ?confirm=true or X-YourOS-Confirm: 1",
        )

    data_dir = youros_home().resolve()
    forbidden_roots = {
        Path("/").resolve(),
        Path.home().resolve(),
        Path(config.PROJECT_ROOT).resolve(),
    }
    if data_dir in forbidden_roots:
        raise HTTPException(
            status_code=400,
            detail=f"Refusing to wipe unsafe data directory: {data_dir}",
        )

    await asyncio.to_thread(_wipe_user_data_dir, data_dir)
    return {"ok": True}
