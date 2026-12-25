"""Security headers middleware tests."""

import pytest


@pytest.mark.asyncio
async def test_health_has_security_headers(client):
    r = await client.get("/api/health")
    assert r.status_code == 200
    h = r.headers
    assert h["x-content-type-options"] == "nosniff"
    assert h["x-frame-options"] == "DENY"
    assert h["referrer-policy"] == "strict-origin-when-cross-origin"
    assert "geolocation=()" in h["permissions-policy"]
    assert "microphone=()" in h["permissions-policy"]
    assert "camera=()" in h["permissions-policy"]
    assert "default-src 'self'" in h["content-security-policy"]


@pytest.mark.asyncio
async def test_hsts_only_on_https(client):
    r = await client.get("/api/health")
    # httpx test transport uses http://, so HSTS must be absent.
    assert "strict-transport-security" not in {k.lower() for k in r.headers.keys()}


@pytest.mark.asyncio
async def test_csp_production_excludes_unsafe_eval(client, monkeypatch):
    monkeypatch.setenv("MYOS_ENV", "production")
    r = await client.get("/api/health")
    assert "unsafe-eval" not in r.headers["content-security-policy"]


@pytest.mark.asyncio
async def test_csp_production_allows_blob_previews(client, monkeypatch):
    """QuickLook image and PDF previews load from blob: URLs."""
    monkeypatch.setenv("MYOS_ENV", "production")
    r = await client.get("/api/health")
    csp = r.headers["content-security-policy"]
    directives = {
        d.strip().split(" ", 1)[0]: d.strip().split(" ", 1)[1]
        for d in csp.split(";")
        if " " in d.strip()
    }
    assert "blob:" in directives["img-src"].split()
    assert "blob:" in directives["frame-src"].split()
    assert "blob:" in directives["object-src"].split()
    # Still locked down: no wildcard, eval, or external Google Fonts origins.
    assert "unsafe-eval" not in csp
    assert "*" not in csp.replace("*.", "")
    assert "fonts.googleapis.com" not in csp
    assert "fonts.gstatic.com" not in csp
    assert directives["font-src"] == "'self'"
