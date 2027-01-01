"""Tests for api/routers/models.py.

Smoke tests that keep the /models/anthropic endpoint honest. The frontend
Settings page hits this at mount to populate the model dropdown, so a
broken or empty response means every Settings page render is broken.
"""
from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from main import app


@pytest.mark.asyncio
async def test_models_anthropic_returns_models_list():
    """GET /api/models/anthropic returns the Anthropic model list.

    Shape check: the response has a ``models`` list and a ``default``
    string. Each model has id, label, and tier fields so the Settings
    dropdown can render every row without a KeyError.
    """
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/api/models/anthropic")
    assert resp.status_code == 200
    data = resp.json()
    assert "models" in data
    assert "default" in data
    models = data["models"]
    assert isinstance(models, list)
    assert len(models) > 0, "Anthropic model list must not be empty"
    for model in models:
        assert "id" in model
        assert "label" in model
        assert "tier" in model


@pytest.mark.asyncio
async def test_models_anthropic_default_is_in_list():
    """The advertised default model must be one of the listed model ids."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/api/models/anthropic")
    assert resp.status_code == 200
    data = resp.json()
    ids = {m["id"] for m in data["models"]}
    assert data["default"] in ids, (
        f"Default model {data['default']!r} must appear in the models list; "
        f"got {sorted(ids)}"
    )


def test_models_router_exports_constants():
    """The models router re-exports the constants main.py imports."""
    from routers import models as models_module

    assert hasattr(models_module, "ANTHROPIC_MODELS")
    assert hasattr(models_module, "DEFAULT_ANTHROPIC_MODEL")
    assert hasattr(models_module, "router")


@pytest.mark.asyncio
async def test_models_gemini_returns_cli_verified_catalog():
    """GET /api/models/gemini returns Gemini CLI 0.57.0 model ids and aliases."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/api/models/gemini")
    assert resp.status_code == 200
    data = resp.json()
    assert "models" in data
    assert "aliases" in data
    assert "default" in data

    ids = [m["id"] for m in data["models"]]
    assert ids == [
        "gemini-3.1-pro",
        "gemini-3.5-flash",
        "gemini-3.1-flash-lite",
        "gemini-2.5-pro",
        "gemini-2.5-flash",
    ]
    assert data["aliases"] == ["auto", "pro", "flash", "flash-lite"]
    assert data["default"] == "gemini-3.1-pro"

    # Antigravity IDE-only names fail Gemini CLI validation and must never appear
    # when Antigravity is unavailable.
    combined = " ".join(ids + data["aliases"] + [m["label"].lower() for m in data["models"]])
    for forbidden in ("carbon", "argon", "hydrogen"):
        assert forbidden not in combined.lower()


def test_parse_antigravity_models_output_filters_gemini_only():
    """Parser keeps Gemini Neon/Carbon/Helium/Hydrogen and drops Claude and orchestrators."""
    from services.gemini_models import parse_antigravity_models_output

    raw = (
        "\rFetching available models...\rgemini-4-neon-high            Gemini Neon (High)\n"
        "gemini-4-neon-xhigh           Gemini Neon (XHigh)\n"
        "gemini-4-neon-medium          Gemini Neon (Medium)\n"
        "gemini-4-neon-low             Gemini Neon (Low)\n"
        "gemini-4-carbon-high          Gemini Carbon (High)\n"
        "gemini-helium-high            Gemini Helium (High)\n"
        "gemini-4-hydrogen-low         Gemini Hydrogen (Low)\n"
        "gemini-pro-orchestrator-neon  Orchestrator (Neon)\n"
        "gemini-pro-orchestrator       Orchestrator (Carbon)\n"
        "claude-opus-5-5-high          Claude Opus 5.5 (High)\n"
        "claude-sonnet-5-5-medium      Claude Sonnet 5.5 (Medium)\n"
    )
    parsed = parse_antigravity_models_output(raw)
    ids = [m["id"] for m in parsed]
    assert ids == [
        "gemini-4-neon-high",
        "gemini-4-neon-xhigh",
        "gemini-4-neon-medium",
        "gemini-4-neon-low",
        "gemini-4-carbon-high",
        "gemini-helium-high",
        "gemini-4-hydrogen-low",
    ]
    assert parsed[0] == {
        "id": "gemini-4-neon-high",
        "label": "Gemini Neon (High)",
        "tier": "plan",
    }
    assert all("claude" not in mid and "orchestrator" not in mid for mid in ids)


@pytest.mark.asyncio
async def test_models_gemini_and_chat_options_include_antigravity_models_when_available(
    tmp_path, monkeypatch
):
    """When agy is available, /api/models/gemini and /api/models/chat-options include live Neon/Carbon/Helium/Hydrogen models."""
    import stat
    from services import gemini_models

    fake_agy = tmp_path / "agy"
    fake_agy.write_text(
        "#!/bin/sh\n"
        "if [ \"$1\" = \"models\" ]; then\n"
        "  printf 'gemini-4-neon-high            Gemini Neon (High)\\n'\n"
        "  printf 'gemini-4-neon-medium          Gemini Neon (Medium)\\n'\n"
        "  printf 'gemini-4-carbon-high          Gemini Carbon (High)\\n'\n"
        "  printf 'gemini-helium-high            Gemini Helium (High)\\n'\n"
        "  printf 'gemini-4-hydrogen-low         Gemini Hydrogen (Low)\\n'\n"
        "  printf 'gemini-pro-orchestrator-neon  Orchestrator (Neon)\\n'\n"
        "  printf 'claude-opus-5-5-high          Claude Opus 5.5 (High)\\n'\n"
        "  exit 0\n"
        "fi\n"
        "exit 1\n",
        encoding="utf-8",
    )
    fake_agy.chmod(fake_agy.stat().st_mode | stat.S_IEXEC)

    monkeypatch.setenv("ANTIGRAVITY_CLI_PATH", str(fake_agy))
    gemini_models.clear_antigravity_models_cache()
    try:
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            resp_gemini = await client.get("/api/models/gemini")
            resp_options = await client.get("/api/models/chat-options")

        assert resp_gemini.status_code == 200
        g_data = resp_gemini.json()
        g_ids = [m["id"] for m in g_data["models"]]
        assert g_data["default"] == "gemini-4-neon-high"
        assert g_ids[0] == "gemini-4-neon-high"
        assert "gemini-4-carbon-high" in g_ids
        assert "gemini-helium-high" in g_ids
        assert "gemini-4-hydrogen-low" in g_ids
        assert "gemini-3.1-pro" in g_ids
        assert "claude-opus-5-5-high" not in g_ids
        assert "gemini-pro-orchestrator-neon" not in g_ids

        assert resp_options.status_code == 200
        opt_data = resp_options.json()
        opt_g_ids = [m["id"] for m in opt_data["gemini"]["models"]]
        assert opt_data["gemini"]["default"] == "gemini-4-neon-high"
        assert opt_g_ids[0] == "gemini-4-neon-high"
        assert opt_g_ids.count("gemini-4-hydrogen-low") == 1
        assert "gemini-3.1-pro" in opt_g_ids
        assert "claude-opus-5-5-high" not in opt_g_ids

        # Claude options keep Opus 5.6 and Sonnet 5.6 at the top with 5.6 default,
        # and also expose Antigravity Claude models under the google_plan account.
        opt_c_ids = [m["id"] for m in opt_data["claude"]["models"]]
        assert opt_c_ids[:2] == ["claude-opus-5-6", "claude-sonnet-5-6"]
        assert opt_data["claude"]["default"] == "claude-sonnet-5-6"
        assert "claude-opus-5-5-high" in opt_c_ids
        ag_claude = next(m for m in opt_data["claude"]["models"] if m["id"] == "claude-opus-5-5-high")
        assert ag_claude["accounts"] == ["google_plan"]
        assert ag_claude["tier"] == "opus"
        std_claude = next(m for m in opt_data["claude"]["models"] if m["id"] == "claude-sonnet-5-6")
        assert std_claude["accounts"] == ["claude_plan", "api_key"]
        ag_gemini = next(m for m in opt_data["gemini"]["models"] if m["id"] == "gemini-4-neon-high")
        assert ag_gemini["accounts"] == ["antigravity"]
        cli_gemini = next(m for m in opt_data["gemini"]["models"] if m["id"] == "gemini-3.1-pro")
        assert cli_gemini["accounts"] == ["gemini_cli", "api_key"]
    finally:
        gemini_models.clear_antigravity_models_cache()


def test_parse_antigravity_claude_models_output():
    """Claude parser keeps Opus/Sonnet effort models and drops Gemini and orchestrators."""
    from services.gemini_models import parse_antigravity_claude_models_output

    raw = (
        "\rFetching available models...\rgemini-4-neon-high            Gemini Neon (High)\n"
        "gemini-pro-orchestrator-neon  Orchestrator (Neon)\n"
        "claude-opus-5-5-low           Claude Opus 5.5 (Low)\n"
        "claude-opus-5-5-medium        Claude Opus 5.5 (Medium)\n"
        "claude-opus-5-5-high          Claude Opus 5.5 (High)\n"
        "claude-sonnet-5-5-high        Claude Sonnet 5.5 (High)\n"
        "claude-orchestrator-high      Claude Orchestrator (High)\n"
    )
    parsed = parse_antigravity_claude_models_output(raw)
    assert [m["id"] for m in parsed] == [
        "claude-opus-5-5-low",
        "claude-opus-5-5-medium",
        "claude-opus-5-5-high",
        "claude-sonnet-5-5-high",
    ]
    assert parsed[0] == {"id": "claude-opus-5-5-low", "label": "Opus 5.5 (Low)", "tier": "opus"}
    assert parsed[3] == {"id": "claude-sonnet-5-5-high", "label": "Sonnet 5.5 (High)", "tier": "sonnet"}


def test_is_antigravity_only_model_and_cold_cache_labels():
    """Antigravity-only detector and cold-cache label formatter handle Neon/Carbon/Helium/Hydrogen."""
    from routers.chat import _resolve_model_display_label
    from services import gemini_models

    for ag_id in (
        "gemini-4-neon-high",
        "gemini-4-neon-xhigh",
        "gemini-4-carbon-high",
        "gemini-helium-high",
        "gemini-4-hydrogen-low",
    ):
        assert gemini_models.is_antigravity_only_model(ag_id) is True

    for public_id in ("gemini-3.1-pro", "gemini-3.5-flash", "gemini-2.5-pro", "pro", ""):
        assert gemini_models.is_antigravity_only_model(public_id) is False

    gemini_models.clear_antigravity_models_cache()
    assert gemini_models.format_antigravity_model_label("gemini-4-neon-high") == "Gemini Neon (High)"
    assert gemini_models.format_antigravity_model_label("gemini-4-neon-xhigh") == "Gemini Neon (XHigh)"
    assert _resolve_model_display_label("gemini", "gemini-4-neon-high") == "Gemini Neon (High)"
    assert _resolve_model_display_label("gemini", "gemini-4-neon-medium") == "Gemini Neon (Medium)"
    assert "Hydrogen" not in _resolve_model_display_label("gemini", "gemini-4-neon-high")


@pytest.mark.asyncio
async def test_discover_antigravity_models_serializes_and_preserves_last_good_cache(
    tmp_path, monkeypatch
):
    """Concurrent discovery spawns once, and a later failure preserves the last good cache."""
    import asyncio
    import stat
    from services import gemini_models

    counter_file = tmp_path / "calls.txt"
    fail_flag = tmp_path / "fail.flag"
    fake_agy = tmp_path / "agy"
    fake_agy.write_text(
        "#!/bin/sh\n"
        f"echo 1 >> '{counter_file}'\n"
        "sleep 0.05\n"
        f"if [ -f '{fail_flag}' ]; then exit 1; fi\n"
        "printf 'gemini-4-neon-high            Gemini Neon (High)\\n'\n"
        "exit 0\n",
        encoding="utf-8",
    )
    fake_agy.chmod(fake_agy.stat().st_mode | stat.S_IEXEC)

    monkeypatch.setenv("ANTIGRAVITY_CLI_PATH", str(fake_agy))
    gemini_models.clear_antigravity_models_cache()
    try:
        r1, r2, r3 = await asyncio.gather(
            gemini_models.discover_antigravity_gemini_models(),
            gemini_models.discover_antigravity_gemini_models(),
            gemini_models.discover_antigravity_gemini_models(),
        )
        assert [m["id"] for m in r1] == ["gemini-4-neon-high"]
        assert r1 == r2 == r3
        assert len(counter_file.read_text(encoding="utf-8").splitlines()) == 1

        # Simulate cache expiry + transient failure; last good list must be preserved.
        fail_flag.write_text("1", encoding="utf-8")
        gemini_models._ag_models_cache_until = 0.0
        after_fail = await gemini_models.discover_antigravity_gemini_models()
        assert [m["id"] for m in after_fail] == ["gemini-4-neon-high"]
        assert len(counter_file.read_text(encoding="utf-8").splitlines()) == 2
    finally:
        gemini_models.clear_antigravity_models_cache()


@pytest.mark.asyncio
async def test_chat_options_cold_cache_fallback_label_is_neon_not_hydrogen(monkeypatch):
    """When Antigravity discovery returns empty, chat-options does not label Neon as Hydrogen."""
    from services import gemini_models

    monkeypatch.setattr(gemini_models, "_resolve_agy_program", lambda: None)
    gemini_models.clear_antigravity_models_cache()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/api/models/chat-options")
    assert resp.status_code == 200
    models = resp.json()["gemini"]["models"]
    neon = next((m for m in models if m["id"] == "gemini-4-neon-high"), None)
    assert neon is not None
    assert neon["label"] == "Gemini Neon (High)"
    assert "Hydrogen" not in neon["label"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("plan_seen", "allow_fallback"),
    [
        (False, False),
        (True, False),
        (True, True),
    ],
)
async def test_chat_options_exposes_claude_no_surprise_billing_flags(
    monkeypatch, plan_seen: bool, allow_fallback: bool
):
    """GET /api/models/chat-options exposes claude_plan_seen and auto_paid_fallback_allowed."""
    from routers import models as models_router
    from services.settings_store import settings_store

    async def _fake_connections():
        return {
            "claude_plan": False,
            "antigravity": True,
            "gemini_cli": False,
            "anthropic_api": True,
            "gemini_api": False,
            "codex": False,
        }

    orig_get = settings_store.get

    def _fake_get(key: str, default=None):
        if key == "claude_plan_seen":
            return plan_seen
        if key == "allow_paid_fallback":
            return allow_fallback
        return orig_get(key, default)

    monkeypatch.setattr(models_router, "_detect_pathway_connections", _fake_connections)
    monkeypatch.setattr(settings_store, "get", _fake_get)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/api/models/chat-options")
    assert resp.status_code == 200
    claude_block = resp.json()["claude"]
    assert claude_block["claude_plan_seen"] is plan_seen
    assert claude_block["auto_paid_fallback_allowed"] is allow_fallback
