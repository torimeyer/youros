"""Sign in with ChatGPT, so Codex can use the person's own ChatGPT plan.

This is OpenAI's documented flow for open source apps that run locally:
https://developers.openai.com/siwc/token-sharing-open-source

yourOS holds its own sign-in. It never reads the one the Codex program keeps
for itself. Tokens live in one owner-only file, are passed only to the Codex
process, and are never logged. The authorize address can contain an ID token,
so it is never logged either.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import logging
import secrets
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
import jwt

from services.atomic_io import SECRET_FILE_MODE, atomic_write_json
from services.youros_paths import youros_home

logger = logging.getLogger("myos.chatgpt_sign_in")

APP_NAME = "yourOS"
ISSUER = "https://auth.openai.com"
AUTHORIZE_URL = f"{ISSUER}/api/accounts/authorize"
TOKEN_URL = f"{ISSUER}/api/accounts/oauth/token"
REVOKE_URL = f"{ISSUER}/api/accounts/oauth/revoke"
JWKS_URL = f"{ISSUER}/.well-known/jwks.json"
RESOURCE = "https://api.openai.com/v1"
FIRST_TIME_CLIENT = "dynamic_agent_client"
PLAN_SCOPE = "chatgpt.tokens.use.direct"
SCOPES = f"openid profile email offline_access resource.invoke {PLAN_SCOPE}"
CALLBACK_PATH = "/auth/callback"
SIGN_IN_WAIT_S = 600.0
REFRESH_EARLY_S = 300.0


class SignInError(RuntimeError):
    """A sign-in problem with a message that is ready to show."""


class SignInNeeded(SignInError):
    """Only signing in again will fix this."""


# --- what is saved -------------------------------------------------------------


def _file() -> Path:
    return youros_home() / "chatgpt_sign_in.json"


def _load() -> dict[str, Any]:
    try:
        data = json.loads(_file().read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _save(data: dict[str, Any]) -> None:
    atomic_write_json(_file(), data, mode=SECRET_FILE_MODE)


def _host_id() -> str:
    """A random ID for this installation. It says nothing about the person."""
    data = _load()
    if not data.get("host_id"):
        data["host_id"] = f"urn:uuid:{uuid.uuid4()}"
        _save(data)
    return data["host_id"]


def status() -> dict[str, Any]:
    """What Settings shows. Never includes a token."""
    data = _load()
    signed_in = bool(data.get("refresh_token"))
    plan_on = PLAN_SCOPE in (data.get("scopes") or [])
    state = "ready" if signed_in and plan_on else "plan_off" if signed_in else "needs_sign_in"
    return {
        "state": state,
        "email": data.get("email", "") if signed_in else "",
        "waiting": _pending is not None,
        "problem": _last_problem,
    }


# --- signing in ----------------------------------------------------------------


@dataclass
class _Attempt:
    state: str
    nonce: str
    verifier: str
    client_id: str  # empty the first time
    redirect_uri: str = ""
    server: Optional[asyncio.AbstractServer] = None
    timeout: Optional[asyncio.TimerHandle] = None


_pending: Optional[_Attempt] = None
_last_problem: str = ""
_token_lock: Optional[asyncio.Lock] = None


def _lock() -> asyncio.Lock:
    global _token_lock
    if _token_lock is None:
        _token_lock = asyncio.Lock()
    return _token_lock


async def begin() -> str:
    """Start listening for the answer and return the address to open."""
    global _pending, _last_problem
    cancel()
    _last_problem = ""
    saved = _load()
    attempt = _Attempt(
        state=secrets.token_urlsafe(32), nonce=secrets.token_urlsafe(32),
        verifier=secrets.token_urlsafe(64), client_id=str(saved.get("client_id") or ""),
    )

    async def answer(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await _handle_callback(attempt, reader, writer)

    attempt.server = await asyncio.start_server(answer, "127.0.0.1", 0)
    port = attempt.server.sockets[0].getsockname()[1]
    attempt.redirect_uri = f"http://127.0.0.1:{port}{CALLBACK_PATH}"
    attempt.timeout = asyncio.get_running_loop().call_later(SIGN_IN_WAIT_S, cancel)
    _pending = attempt

    challenge = base64.urlsafe_b64encode(hashlib.sha256(attempt.verifier.encode()).digest()).rstrip(b"=").decode()
    query = {
        "client_id": attempt.client_id or FIRST_TIME_CLIENT,
        "ext_agent_host_id": _host_id(),
        "response_type": "code",
        "redirect_uri": attempt.redirect_uri,
        "scope": SCOPES,
        "resource": RESOURCE,
        "state": attempt.state,
        "nonce": attempt.nonce,
        "code_challenge_method": "S256",
        "code_challenge": challenge,
    }
    if attempt.client_id:
        if saved.get("id_token"):
            query["id_token_hint"] = saved["id_token"]
        if saved.get("email"):
            query["login_hint"] = saved["email"]
    else:
        query["agent_name_hint"] = APP_NAME
    return f"{AUTHORIZE_URL}?{urlencode(query)}"


def cancel() -> None:
    """Stop waiting for a sign-in that was abandoned."""
    global _pending
    attempt, _pending = _pending, None
    if attempt:
        if attempt.timeout:
            attempt.timeout.cancel()
        if attempt.server:
            attempt.server.close()


_PAGE = """<!doctype html><meta charset="utf-8"><title>yourOS</title>
<body style="font:18px -apple-system,sans-serif;background:#020617;color:#f8fafc;display:grid;place-items:center;height:90vh">
<div style="text-align:center"><h1 style="font-size:28px">{title}</h1><p>{text}</p></div>"""


async def _handle_callback(attempt: _Attempt, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    global _last_problem
    code, title, text = 404, "Not found", ""
    try:
        line = (await asyncio.wait_for(reader.readline(), 10)).decode("latin-1").split(" ")
        target = urlsplit(line[1] if len(line) > 1 else "")
        if line[0] == "GET" and target.path == CALLBACK_PATH and _pending is attempt:
            params = {k: v[0] for k, v in parse_qs(target.query).items()}
            if not hmac.compare_digest(params.get("state", "").encode(), attempt.state.encode()):
                # Not our request. Keep waiting for the real one.
                code, title, text = 400, "That link didn't match", "Go back to yourOS and try again."
            else:
                try:
                    await _finish(attempt, params)
                    code, title, text = 200, "You're connected", "You can close this tab and go back to yourOS."
                except SignInError as exc:
                    _last_problem = str(exc)
                    code, title, text = 200, "Not connected", str(exc)
                finally:
                    cancel()
    except (asyncio.TimeoutError, OSError, IndexError):
        pass
    except Exception:
        logger.exception("ChatGPT sign-in failed")
        _last_problem = "Something went wrong while signing in. Please try again."
        code, title, text = 500, "Not connected", _last_problem
        cancel()
    page = _PAGE.format(title=title, text=text).encode()
    try:
        writer.write(
            f"HTTP/1.1 {code} OK\r\nContent-Type: text/html; charset=utf-8\r\nContent-Length: {len(page)}\r\n"
            "Cache-Control: no-store\r\nReferrer-Policy: no-referrer\r\nConnection: close\r\n\r\n".encode() + page
        )
        await writer.drain()
    except OSError:
        pass
    finally:
        writer.close()


async def _finish(attempt: _Attempt, params: dict[str, str]) -> None:
    if params.get("error") == "access_denied":
        raise SignInError("You chose not to connect ChatGPT. Nothing was changed.")
    if params.get("error") or not params.get("code"):
        raise SignInError("ChatGPT did not finish signing you in. Please try again.")
    returned = params.get("client_id", "")
    if attempt.client_id and returned and returned != attempt.client_id:
        raise SignInError("ChatGPT answered for a different connection. Please try again.")
    client_id = attempt.client_id or returned
    if not client_id or client_id == FIRST_TIME_CLIENT:
        raise SignInError("ChatGPT did not finish setting up the connection. Please try again.")

    tokens = await _post_token({
        "grant_type": "authorization_code", "client_id": client_id, "code": params["code"],
        "code_verifier": attempt.verifier, "redirect_uri": attempt.redirect_uri, "resource": RESOURCE,
    })
    claims = await _check_id_token(tokens.get("id_token", ""), client_id, attempt.nonce)
    async with _lock():
        saved = _load()
        if attempt.client_id and saved.get("subject") and saved["subject"] != claims["sub"]:
            raise SignInError("That is a different ChatGPT account. Sign out in yourOS first to switch accounts.")
        saved.update(client_id=client_id, subject=claims["sub"], email=claims.get("email", ""))
        _store_tokens(saved, tokens)
    if PLAN_SCOPE not in saved["scopes"]:
        raise SignInError("You're signed in, but yourOS wasn't allowed to use your ChatGPT plan. Connect again to allow it.")


def _store_tokens(saved: dict[str, Any], tokens: dict[str, Any]) -> None:
    saved["access_token"] = tokens["access_token"]
    saved["expires_at"] = time.time() + float(tokens.get("expires_in") or 3600)
    for key in ("refresh_token", "id_token"):
        if tokens.get(key):
            saved[key] = tokens[key]
    if "scope" in tokens or "scopes" not in saved:
        saved["scopes"] = str(tokens.get("scope") or "").split()
    _save(saved)


async def _post_token(form: dict[str, str]) -> dict[str, Any]:
    try:
        async with httpx.AsyncClient(timeout=20) as client:
            res = await client.post(TOKEN_URL, data=form)
    except httpx.HTTPError as exc:
        raise SignInError("yourOS could not reach ChatGPT. Check your connection and try again.") from exc
    try:
        body = res.json()
    except ValueError:
        body = {}
    if res.status_code == 200 and body.get("access_token"):
        return body
    error = body.get("error") if isinstance(body, dict) else ""
    if isinstance(error, dict):
        error = error.get("code") or error.get("type")
    logger.warning("ChatGPT token request failed status=%s error=%s", res.status_code, error)
    if res.status_code < 500 and error in ("invalid_grant", "invalid_client", "unauthorized_client"):
        raise SignInNeeded("Your ChatGPT sign-in ended. Connect ChatGPT again in Settings.")
    raise SignInError("ChatGPT could not complete the sign-in. Please try again in a moment.")


async def _check_id_token(token: str, client_id: str, nonce: str) -> dict[str, Any]:
    """Prove the ID token came from OpenAI, for this app, for this attempt."""
    try:
        async with httpx.AsyncClient(timeout=20) as client:
            keys = jwt.PyJWKSet.from_dict((await client.get(JWKS_URL)).json())
        key_id = jwt.get_unverified_header(token).get("kid")
        key = next(k for k in keys.keys if k.key_id == key_id)
        claims = jwt.decode(
            token, key.key, algorithms=["RS256"], audience=client_id, issuer=ISSUER, leeway=60,
            options={"require": ["exp", "iat", "sub", "aud", "iss"]},
        )
    except (httpx.HTTPError, ValueError) as exc:
        raise SignInError("yourOS could not check the sign-in with ChatGPT. Please try again.") from exc
    except (jwt.PyJWTError, StopIteration) as exc:
        raise SignInError("yourOS could not confirm that sign-in came from ChatGPT, so it was not used.") from exc
    if not hmac.compare_digest(str(claims.get("nonce", "")).encode(), nonce.encode()):
        raise SignInError("yourOS could not confirm that sign-in came from ChatGPT, so it was not used.")
    return claims


# --- using and ending it ---------------------------------------------------------


async def access_token() -> str:
    """A token good for at least a few minutes, refreshing it when needed."""
    async with _lock():
        saved = _load()
        if not saved.get("refresh_token"):
            raise SignInNeeded("Connect ChatGPT in Settings to use Codex.")
        if PLAN_SCOPE not in (saved.get("scopes") or []):
            raise SignInNeeded("yourOS isn't allowed to use your ChatGPT plan yet. Connect ChatGPT again in Settings.")
        left = float(saved.get("expires_at") or 0) - time.time()
        if saved.get("access_token") and left > REFRESH_EARLY_S:
            return saved["access_token"]
        try:
            tokens = await _post_token({
                "grant_type": "refresh_token", "client_id": saved["client_id"],
                "refresh_token": saved["refresh_token"], "resource": RESOURCE,
            })
        except SignInNeeded:
            _forget_tokens(saved)
            raise
        except SignInError:
            if saved.get("access_token") and left > 60:
                return saved["access_token"]
            raise
        _store_tokens(saved, tokens)
        return saved["access_token"]


def _forget_tokens(saved: dict[str, Any]) -> None:
    """Drop the credentials, keep the connection ID so signing in again reuses it."""
    for key in ("access_token", "refresh_token", "id_token", "expires_at", "scopes"):
        saved.pop(key, None)
    _save(saved)


async def sign_out() -> bool:
    """Sign out here, and tell OpenAI. False when OpenAI did not confirm."""
    cancel()
    async with _lock():
        saved = _load()
        confirmed = not saved.get("refresh_token")
        for wait in (0, 1, 2):
            if confirmed:
                break
            await asyncio.sleep(wait)
            try:
                async with httpx.AsyncClient(timeout=10) as client:
                    res = await client.post(REVOKE_URL, data={
                        "token": saved["refresh_token"], "token_type_hint": "refresh_token",
                        "client_id": saved["client_id"],
                    })
                confirmed = res.status_code == 200
                if res.status_code < 500:
                    break
            except httpx.HTTPError:
                continue
        # Forget who it was too, so a different account can connect next.
        _save({"host_id": saved.get("host_id") or f"urn:uuid:{uuid.uuid4()}"})
        return confirmed
