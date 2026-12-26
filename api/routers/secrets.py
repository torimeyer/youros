import json

from fastapi import APIRouter, Header, HTTPException, Request
from pydantic import BaseModel

from services import ostk_secrets
from services.ostk import ostk, OstkError
from services import recent_deletes
from services.settings_store import settings_store

router = APIRouter(tags=["secrets"])


def _is_no_store_error(message: str) -> bool:
    low = (message or "").lower()
    if "ostk is not installed" in low:
        return True
    if "org.freedesktop.secrets" in low and "was not provided" in low:
        return True
    if "secret-tool" in low and (
        "program not found" in low
        or "no such file or directory" in low
        or "not found" in low
    ):
        return True
    return False


def _redact_secret(text: str, secret: str) -> str:
    if secret:
        return text.replace(secret, "[REDACTED]")
    return text


class SecretSetRequest(BaseModel):
    key: str
    value: str


@router.get("/secrets")
async def list_secrets():
    """List all secret names and whether they are available.

    Never returns actual secret values.
    """
    secrets = [dict(s) for s in await ostk.secret_list()]
    local_names = ostk_secrets.local_secret_names()
    local_set = set(local_names)
    seen: set[str] = set()
    for item in secrets:
        name = item.get("name", "")
        if name:
            seen.add(name)
        if not item.get("available") and name in local_set:
            item["available"] = True
            item["storage"] = "local_file"
    for name in local_names:
        if name not in seen:
            secrets.append({
                "name": name,
                "available": True,
                "tag": "",
                "storage": "local_file",
            })
    return {"secrets": secrets}


@router.post("/secrets")
async def set_secret(body: SecretSetRequest):
    """Store a secret in the system keychain, or a private local file if no store exists."""
    key = body.key.strip()
    value = body.value.strip()
    if not key or not value:
        raise HTTPException(status_code=422, detail="Both key and value are required.")
    storage = "keychain"
    message: str | None = None
    try:
        await ostk.secret_set(key, value)
        try:
            ostk_secrets.delete_local_secret(key)
        except (OSError, ostk_secrets.DamagedSecretsFileError):
            pass
    except OstkError as exc:
        if not _is_no_store_error(str(exc)):
            raise HTTPException(status_code=500, detail=_redact_secret(str(exc), value))
        try:
            ostk_secrets.save_local_secret(key, value)
        except (OSError, ostk_secrets.DamagedSecretsFileError) as save_exc:
            raise HTTPException(status_code=500, detail=_redact_secret(str(save_exc), value))
        storage = "local_file"
        message = (
            "Saved to a private local file (not encrypted because no system "
            "credential store is available)."
        )
    from services.chat_providers import _clear_api_key_cache
    _clear_api_key_cache()
    ostk_secrets._clear_cache()
    result: dict = {"result": "saved", "key": key, "storage": storage}
    if message:
        result["message"] = message
    return result


@router.delete("/secrets/{key}")
async def delete_secret(key: str):
    """Delete a secret stored in the private local file."""
    cleaned = key.strip()
    local_names = set(ostk_secrets.local_secret_names())
    if cleaned in local_names:
        try:
            ostk_secrets.delete_local_secret(cleaned)
        except (OSError, ostk_secrets.DamagedSecretsFileError) as exc:
            raise HTTPException(status_code=500, detail=str(exc))
        from services.chat_providers import _clear_api_key_cache
        _clear_api_key_cache()
        ostk_secrets._clear_cache()
        recent_deletes.record_id(f"secret:{cleaned}")
        return {"result": "deleted", "key": cleaned, "storage": "local_file"}

    secrets = await ostk.secret_list()
    if any(s.get("name") == cleaned and s.get("available") for s in secrets):
        raise HTTPException(
            status_code=409,
            detail=f"{cleaned} is stored in the system credential store and cannot be deleted here.",
        )
    raise HTTPException(status_code=404, detail=f"Secret {cleaned} not found.")


@router.get("/secrets/key-status")
async def key_status():
    """Return which AI providers have keys available, without exposing values.

    Checks the system keychain via ostk, then the private local file, then
    environment variables.
    """
    import os

    secrets = await ostk.secret_list()
    secret_names = {s["name"] for s in secrets if s.get("available")}
    local_names = set(ostk_secrets.local_secret_names())

    def _source(keychain_name: str, env_var: str) -> str:
        if keychain_name in secret_names:
            return "keychain"
        if keychain_name in local_names:
            return "local_file"
        if os.environ.get(env_var, ""):
            return "env"
        return "none"

    def _nerd_completion_available() -> bool:
        try:
            from services.chat_providers import _nerd_completion_context
            return bool(_nerd_completion_context())
        except Exception:
            return False

    anthropic_src = _source("ANTHROPIC_API_KEY", "ANTHROPIC_API_KEY")
    gemini_src = _source("GEMINI_API_KEY", "GEMINI_API_KEY")

    # Check if Google OAuth tokens are stored. The Drive/Calendar/Gmail
    # sign-in flow stores tokens here, but those tokens are NOT valid for
    # the Gemini chat API. The public Generative Language API only accepts
    # API keys, so Gemini chat readiness is determined by gemini_src alone.
    from services.google_auth import is_authenticated as _google_is_authenticated, can_start_oauth as _can_start_oauth
    google_connected = _google_is_authenticated()

    import asyncio
    from services import provider_detection as _pd

    vx, claude_sub, gemini_cli_ok, ostk_trust = await asyncio.gather(
        _pd.detect_vertex_gemini(),
        _pd.is_claude_code_available(),
        _pd.is_gemini_cli_available(),
        _pd.detect_ostk_trust(),
    )
    datastore = os.environ.get("VERTEX_SEARCH_DATASTORE", "") or None

    return {
        "anthropic": anthropic_src != "none",
        "anthropic_source": anthropic_src,
        "claude_subscription": bool(claude_sub),
        "gemini": gemini_src != "none",
        "gemini_source": gemini_src,
        "gemini_cli": bool(gemini_cli_ok),
        "google_oauth_available": _can_start_oauth(),
        "google_connected": google_connected,
        "ostk_available": bool(ostk_trust.get("ostk_available", False)),
        "humanfile_valid": bool(ostk_trust.get("humanfile_valid", False)),
        "humanfile_warning": ostk_trust.get("humanfile_warning"),
        "gemini_enterprise": {
            "available": vx.get("available", False),
            "source": "vertex" if vx.get("available") else ("nerd-completion" if _nerd_completion_available() else None),
            "project": vx.get("project"),
            "identity_email": vx.get("identity_email"),
            "hosted_domain": vx.get("hosted_domain"),
            "grounded": bool(vx.get("available") and datastore),
            "datastore": datastore,
        },
    }


@router.get("/secrets/trust-preview")
async def get_trust_humanfile_preview():
    """Return current HUMANFILE contents, git diff, and trust status without modifying anything."""
    from services import provider_detection as _pd

    return await _pd.get_ostk_humanfile_preview()


@router.post("/secrets/trust-sign")
async def sign_trust_humanfile(
    request: Request,
    x_youros_confirm: str | None = Header(default=None, alias="X-YourOS-Confirm"),
):
    """Attempt non-interactive HUMANFILE signing via ostk and return updated trust state.

    Requires custom header X-YourOS-Confirm: 1 and JSON body {"confirm": true}
    so cross-site requests cannot silently sign HUMANFILE.
    """
    if (x_youros_confirm or "").strip() != "1":
        raise HTTPException(
            status_code=403,
            detail="Missing or invalid confirmation header. Review HUMANFILE changes and confirm from the app.",
        )

    raw_body = await request.body()
    payload = None
    if raw_body:
        try:
            payload = json.loads(raw_body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            payload = None

    if not isinstance(payload, dict) or payload.get("confirm") is not True:
        raise HTTPException(
            status_code=400,
            detail="Explicit confirmation is required before signing HUMANFILE.",
        )

    from services import provider_detection as _pd

    return await _pd.sign_ostk_humanfile()


@router.get("/secrets/roster")
async def get_roster():
    """Return cryptographic ostk seat roster verdicts and summary counts."""
    from services import provider_detection as _pd

    return await _pd.get_ostk_roster()


@router.post("/secrets/google/disconnect")
async def disconnect_google():
    """Remove stored Google OAuth tokens."""
    settings_store.update({
        "gemini_oauth_access_token": "",
        "gemini_oauth_refresh_token": "",
        "gemini_auth_method": "",
    })
    return {"result": "Google account disconnected"}
