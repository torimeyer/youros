"""Security headers middleware tests."""

from pathlib import Path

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


@pytest.mark.asyncio
async def test_csp_is_strict_unless_development_is_switched_on(client, monkeypatch):
    """A launcher that forgets the setting must get the strict rules, not the loose ones."""
    monkeypatch.delenv("MYOS_ENV", raising=False)
    csp = (await client.get("/api/health")).headers["content-security-policy"]
    assert "unsafe-eval" not in csp
    assert "script-src 'self'" in csp
    assert "script-src 'self' 'unsafe-inline'" not in csp

    monkeypatch.setenv("MYOS_ENV", "development")
    csp = (await client.get("/api/health")).headers["content-security-policy"]
    assert "unsafe-eval" in csp


def test_dev_backend_loosens_page_rules_only_outside_release_mode():
    script = (Path(__file__).resolve().parents[2] / "scripts" / "dev-backend.sh").read_text()
    switch = 'export MYOS_ENV="${MYOS_ENV:-development}"'
    assert script.count(switch) == 1
    release_branch = script.index('if [ "${RELEASE_MODE:-0}" = "1" ]; then\n    echo "RELEASE_MODE=1 detected')
    assert script.index(switch) > script.index("\nfi\n", release_branch)
