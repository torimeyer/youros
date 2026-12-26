"""TDD unit tests for api/services/usage_pricing.py (Phase 0 Step 4)."""

from datetime import date

import pytest

from services.usage_pricing import (
    PRICING_VERIFIED_DATE,
    PRICING_VERSION,
    calculate_token_cost_usd,
    has_known_price,
    lookup_model_price,
)


def test_pricing_metadata_includes_version_and_verified_date():
    assert PRICING_VERSION.startswith("2026-")
    assert PRICING_VERIFIED_DATE == "2026-12-25"


def test_exact_and_family_claude_models_resolve_verified_rates():
    # Claude Opus 5.5 / 5.6 -> $4 in, $20 out, $5 5m, $8 1h, $0.20 read
    opus55 = lookup_model_price("claude-opus-5-5")
    assert opus55 is not None
    assert opus55.input_per_m == 4.00
    assert opus55.output_per_m == 20.00
    assert opus55.cache_write_5m_per_m == 5.00
    assert opus55.cache_write_1h_per_m == 8.00
    assert opus55.cache_read_per_m == 0.20
    assert "anthropic.com" in opus55.source_url

    # [1m] context window suffix and bare fable must resolve cleanly
    fable_1m = lookup_model_price("claude-fable-5[1m]")
    assert fable_1m is not None
    assert fable_1m.input_per_m == 10.00

    bare_fable = lookup_model_price("fable")
    assert bare_fable is not None
    assert bare_fable.input_per_m == 8.00

    # Claude Opus 4.7 / 4.6 -> $5 in, $25 out, $6.25 5m, $10 1h, $0.50 read
    opus47 = lookup_model_price("claude-opus-4-7")
    assert opus47 is not None
    assert (opus47.input_per_m, opus47.output_per_m, opus47.cache_write_1h_per_m, opus47.cache_read_per_m) == (
        5.00,
        25.00,
        10.00,
        0.50,
    )

    # Legacy Claude Opus 4.0 (claude-opus-4-20250514) -> $15 in, $75 out
    opus40 = lookup_model_price("claude-opus-4-20250514")
    assert opus40 is not None
    assert (opus40.input_per_m, opus40.output_per_m) == (15.00, 75.00)

    # Claude Sonnet 4.6 -> $3 in, $15 out, $3.75 5m, $6.00 1h, $0.30 read
    sonnet46 = lookup_model_price("claude-sonnet-4-6")
    assert sonnet46 is not None
    assert (
        sonnet46.input_per_m,
        sonnet46.output_per_m,
        sonnet46.cache_write_5m_per_m,
        sonnet46.cache_write_1h_per_m,
        sonnet46.cache_read_per_m,
    ) == (3.00, 15.00, 3.75, 6.00, 0.30)

    # Claude Haiku 4.5 -> $1 in, $5 out, $1.25 5m, $2.00 1h, $0.10 read
    haiku45 = lookup_model_price("claude-haiku-4-5-20251001")
    assert haiku45 is not None
    assert (haiku45.input_per_m, haiku45.output_per_m, haiku45.cache_read_per_m) == (1.00, 5.00, 0.10)


def test_codex_and_gemini_models_resolve_and_short_prefixes_do_not_false_match():
    assert has_known_price("o3-mini") is True
    assert has_known_price("o1") is True
    assert has_known_price("gpt-6.3-astra") is True
    assert has_known_price("gpt-5-codex") is True
    assert has_known_price("gemini-3.1-pro") is True
    assert has_known_price("gemini-2.5-flash") is True

    # Must NEVER false-match 2-char o1 / o3 inside unrelated model names
    assert has_known_price("demo1") is False
    assert has_known_price("auto3") is False
    assert has_known_price("pro1-custom") is False
    assert has_known_price("antigravity-unreported") is False
    assert has_known_price("unknown") is False
    assert has_known_price("") is False


def test_5m_vs_1h_cache_write_cost_calculation():
    # 1M 1h cache write on Sonnet 4.6 = $6.00, whereas 1M 5m cache write = $3.75
    cost_1h = calculate_token_cost_usd(
        "claude-sonnet-4-6",
        new_input_tokens=0,
        output_tokens=0,
        cache_write_5m_tokens=0,
        cache_write_1h_tokens=1_000_000,
        cache_read_tokens=0,
    )
    cost_5m = calculate_token_cost_usd(
        "claude-sonnet-4-6",
        new_input_tokens=0,
        output_tokens=0,
        cache_write_5m_tokens=1_000_000,
        cache_write_1h_tokens=0,
        cache_read_tokens=0,
    )
    assert cost_1h == pytest.approx(6.00)
    assert cost_5m == pytest.approx(3.75)


def test_unknown_or_subscription_placeholder_models_return_none_cost():
    assert (
        calculate_token_cost_usd(
            "my-mystery-local-model",
            new_input_tokens=500_000,
            output_tokens=100_000,
        )
        is None
    )
    assert (
        calculate_token_cost_usd(
            "claude-code-subscription",
            new_input_tokens=500_000,
            output_tokens=100_000,
        )
        is None
    )


def test_effective_date_lookup_respects_historical_entries():
    # Before effective date, an entry introduced later is not matched if an earlier rate exists
    entry = lookup_model_price("claude-sonnet-4-6", as_of=date(2026, 12, 25))
    assert entry is not None
    assert entry.effective_date <= date(2026, 12, 25)


def test_versioned_price_sources_verified_before_promoting_cost_estimates():
    """Step 138: every price entry carries an official https source URL, verification marker, and valid rates."""
    from services.usage_pricing import (
        ANTHROPIC_PRICING_URL,
        CODEX_PRICING_URL,
        GEMINI_PRICING_URL,
        NO_LONGER_LISTED,
        _PRICE_REGISTRY,
    )

    allowed_urls = {ANTHROPIC_PRICING_URL, GEMINI_PRICING_URL, CODEX_PRICING_URL}
    assert len(_PRICE_REGISTRY) > 0
    for entry in _PRICE_REGISTRY:
        assert entry.source_url.startswith("https://")
        assert entry.source_url in allowed_urls
        assert entry.verified_date in (PRICING_VERIFIED_DATE, NO_LONGER_LISTED)
        assert isinstance(entry.effective_date, date)
        assert entry.input_per_m >= 0
        assert entry.output_per_m >= 0
        assert entry.cache_write_5m_per_m >= 0
        assert entry.cache_write_1h_per_m >= 0
        assert entry.cache_read_per_m >= 0
