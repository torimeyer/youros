"""Sign in with ChatGPT, against a pretend OpenAI."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import os
import time
from urllib.parse import parse_qs, urlsplit

import httpx
import jwt
import pytest
import pytest_asyncio
from cryptography.hazmat.primitives.asymmetric import rsa

from services import chatgpt_sign_in as si

KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
_RealClient = httpx.AsyncClient


class OpenAI:
    """Answers the token, key, and revoke addresses."""

    def __init__(self):
        self.forms, self.revoked = [], []
        self.nonce = ""
        self.claims, self.signer = {}, KEY
        self.scope = si.SCOPES
        self.token_error = None
        self.revoke_status = 200
        self.count = 0

    def id_token(self, client_id):
        now = int(time.time())
        claims = {"iss": si.ISSUER, "aud": client_id, "sub": "person-1", "email": "a@b.c", "iat": now,
                  "exp": now + 600, "nonce": self.nonce, **self.claims}
        return jwt.encode(claims, self.signer, algorithm="RS256", headers={"kid": "k1"})

    def __call__(self, request):
        url = str(request.url)
        if url == si.JWKS_URL:
            key = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(KEY.public_key()))
            return httpx.Response(200, json={"keys": [{**key, "kid": "k1", "alg": "RS256", "use": "sig"}]})
        form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
        if url == si.REVOKE_URL:
            self.revoked.append(form)
            return httpx.Response(self.revoke_status)
        assert url == si.TOKEN_URL
        self.forms.append(form)
        if self.token_error:
            return self.token_error
        self.count += 1
        body = {"access_token": f"access-{self.count}", "refresh_token": f"refresh-{self.count}",
                "expires_in": 3600, "scope": self.scope}
        if form["grant_type"] == "authorization_code":
            body["id_token"] = self.id_token(form["client_id"])
        return httpx.Response(200, json=body)


@pytest_asyncio.fixture
async def openai(tmp_path, monkeypatch):
    monkeypatch.setenv("YOUROS_HOME", str(tmp_path))
    fake = OpenAI()
    monkeypatch.setattr(
        si.httpx, "AsyncClient", lambda **k: _RealClient(transport=httpx.MockTransport(fake), **k)
    )
    monkeypatch.setattr(si, "_token_lock", None)
    monkeypatch.setattr(si, "_last_problem", "")
    yield fake
    si.cancel()


async def sign_in(openai, client_id="oaiapp_1", **changes):
    url = await si.begin()
    query = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
    openai.nonce = query["nonce"]
    params = {"code": "c0de", "state": query["state"], "client_id": client_id, **changes}
    async with _RealClient() as browser:
        page = await browser.get(query["redirect_uri"], params={k: v for k, v in params.items() if v is not None})
    return query, page


@pytest.mark.asyncio
async def test_first_sign_in(openai, tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    query, page = await sign_in(openai)
    assert query["client_id"] == "dynamic_agent_client" and query["agent_name_hint"] == "yourOS"
    assert query["ext_agent_host_id"].startswith("urn:uuid:") and si.PLAN_SCOPE in query["scope"]
    form = openai.forms[0]
    digest = hashlib.sha256(form["code_verifier"].encode()).digest()
    assert base64.urlsafe_b64encode(digest).rstrip(b"=").decode() == query["code_challenge"]
    assert form["client_id"] == "oaiapp_1" and form["redirect_uri"] == query["redirect_uri"]
    assert "You're connected" in page.text
    assert si.status() == {"state": "ready", "email": "a@b.c", "waiting": False, "problem": ""}
    assert os.stat(tmp_path / "chatgpt_sign_in.json").st_mode & 0o777 == 0o600
    assert await si.access_token() == "access-1"
    for secret in ("access-1", "refresh-1", form["code_verifier"]):
        assert secret not in caplog.text and secret not in page.text


@pytest.mark.asyncio
async def test_signing_in_again_reuses_the_connection(openai):
    first, _ = await sign_in(openai)
    again, page = await sign_in(openai, client_id=None)
    assert again["client_id"] == "oaiapp_1" and "agent_name_hint" not in again
    assert again["ext_agent_host_id"] == first["ext_agent_host_id"] and again["login_hint"] == "a@b.c"
    assert "You're connected" in page.text


@pytest.mark.asyncio
async def test_a_wrong_state_is_ignored_and_the_real_answer_still_works(openai):
    url = await si.begin()
    query = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
    openai.nonce = query["nonce"]
    async with _RealClient() as browser:
        bad = await browser.get(query["redirect_uri"], params={"code": "x", "state": "forged", "client_id": "evil"})
        assert bad.status_code == 400 and not openai.forms
        good = await browser.get(query["redirect_uri"], params={"code": "c", "state": query["state"], "client_id": "oaiapp_1"})
    assert "You're connected" in good.text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "setup,changes,words",
    [
        ({}, {"code": None, "error": "access_denied"}, "chose not to connect"),
        ({}, {"client_id": None}, "did not finish"),
        ({"claims": {"nonce": "other"}}, {}, "could not confirm"),
        ({"claims": {"aud": "someone-else"}}, {}, "could not confirm"),
        ({"claims": {"iss": "https://evil.example"}}, {}, "could not confirm"),
        ({"claims": {"exp": 1000}}, {}, "could not confirm"),
        ({"signer": OTHER_KEY}, {}, "could not confirm"),
    ],
    ids=["declined", "no connection id", "nonce", "audience", "issuer", "expired", "signature"],
)
async def test_a_bad_answer_saves_no_sign_in(openai, setup, changes, words):
    for name, value in setup.items():
        setattr(openai, name, value)
    _, page = await sign_in(openai, **changes)
    assert words in page.text and words in si.status()["problem"]
    assert si.status()["state"] == "needs_sign_in"


@pytest.mark.asyncio
async def test_signed_in_without_plan_permission(openai):
    openai.scope = "openid email"
    await sign_in(openai)
    assert si.status()["state"] == "plan_off"
    with pytest.raises(si.SignInNeeded, match="isn't allowed"):
        await si.access_token()


@pytest.mark.asyncio
async def test_a_different_account_cannot_replace_this_one(openai):
    await sign_in(openai)
    openai.claims = {"sub": "person-2"}
    _, page = await sign_in(openai)
    assert "different ChatGPT account" in page.text
    assert await si.access_token() == "access-1"


def _expire(tmp_path, seconds=0):
    path = tmp_path / "chatgpt_sign_in.json"
    data = json.loads(path.read_text())
    data["expires_at"] = time.time() + seconds
    path.write_text(json.dumps(data))


@pytest.mark.asyncio
async def test_refresh_happens_once_and_keeps_the_replacement(openai, tmp_path):
    await sign_in(openai)
    _expire(tmp_path)
    assert set(await asyncio.gather(*(si.access_token() for _ in range(5)))) == {"access-2"}
    refreshes = [f for f in openai.forms if f["grant_type"] == "refresh_token"]
    assert [f["refresh_token"] for f in refreshes] == ["refresh-1"] and "scope" not in refreshes[0]
    assert json.loads((tmp_path / "chatgpt_sign_in.json").read_text())["refresh_token"] == "refresh-2"


@pytest.mark.asyncio
async def test_an_ended_sign_in_asks_to_connect_again(openai, tmp_path):
    await sign_in(openai)
    _expire(tmp_path)
    openai.token_error = httpx.Response(400, json={"error": "invalid_grant"})
    with pytest.raises(si.SignInNeeded, match="Connect ChatGPT again"):
        await si.access_token()
    assert si.status()["state"] == "needs_sign_in"
    assert json.loads((tmp_path / "chatgpt_sign_in.json").read_text())["client_id"] == "oaiapp_1"


@pytest.mark.asyncio
async def test_a_hiccup_at_openai_does_not_sign_anyone_out(openai, tmp_path):
    await sign_in(openai)
    openai.token_error = httpx.Response(503, text="busy")
    _expire(tmp_path, 120)
    assert await si.access_token() == "access-1", "still good for two minutes"
    _expire(tmp_path)
    with pytest.raises(si.SignInError, match="try again"):
        await si.access_token()
    assert si.status()["state"] == "ready"


@pytest.mark.asyncio
@pytest.mark.parametrize("code,confirmed", [(200, True), (400, False)])
async def test_sign_out_clears_everything_personal(openai, tmp_path, code, confirmed):
    await sign_in(openai)
    openai.revoke_status = code
    assert await si.sign_out() is confirmed
    assert openai.revoked[0]["token"] == "refresh-1"
    assert set(json.loads((tmp_path / "chatgpt_sign_in.json").read_text())) == {"host_id"}
