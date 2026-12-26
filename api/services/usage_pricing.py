"""Versioned model pricing registry for yourOS usage accounting.

Stores exact and boundary-safe model family pricing rates with effective dates,
official documentation source URLs, and last-verified dates. Unknown models and
subscription placeholder identifiers return ``None`` rather than guessed rates.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from typing import Optional

PRICING_VERSION = "2026-12-25.v2"
PRICING_VERIFIED_DATE = "2026-12-25"
# Older models that have dropped off the provider's current price page. The rate
# is the last published list price, kept so past usage can still be estimated.
NO_LONGER_LISTED = "not on current price page"

ANTHROPIC_PRICING_URL = "https://docs.anthropic.com/en/docs/about-claude/pricing"
GEMINI_PRICING_URL = "https://ai.google.dev/gemini-api/docs/pricing"
CODEX_PRICING_URL = "https://platform.openai.com/docs/pricing"

_SUBSCRIPTION_PLACEHOLDER_PREFIXES = (
    "claude-code-subscription",
    "antigravity",
    "gemini-cli-subscription",
    "google-plan",
    "codex-subscription",
    "chatgpt-plan",
    "codex-cli",
)

# Strip context-window tags such as "[1m]" when matching model IDs.
_BRACKET_SUFFIX_RE = re.compile(r"\[[^\]]*\]$")
_OTHER_VERSION_RE = re.compile(r"[-.](?!0+(?:[-.]|$))\d{1,2}(?:[-.]|$)")


@dataclass(frozen=True)
class ModelPriceEntry:
    prefix: str
    input_per_m: float
    output_per_m: float
    cache_write_5m_per_m: float
    cache_write_1h_per_m: float
    cache_read_per_m: float
    effective_date: date
    verified_date: str
    source_url: str
    # Requests whose whole prompt is longer than this pay the multiplied rates.
    long_prompt_over: Optional[int] = None
    long_input_multiplier: float = 1.0
    long_output_multiplier: float = 1.0


# Ordered longest/most-specific prefix first within each family.
# Boundary rule: a candidate matches ``prefix`` only when ``norm == prefix`` or
# ``norm`` starts with ``prefix`` followed by ``-``, ``.``, ``_``, or ``:``.
# This prevents 2-character prefixes like "o1" or "o3" from matching "demo1" or "auto3".
_PRICE_REGISTRY: tuple[ModelPriceEntry, ...] = (
    # Anthropic. Checked against the published model pricing table.
    ModelPriceEntry("claude-fable-5-2", 8.00, 40.00, 10.00, 16.00, 0.20, date(2026, 1, 1), PRICING_VERIFIED_DATE, ANTHROPIC_PRICING_URL),
    ModelPriceEntry("claude-fable-5-1", 10.00, 50.00, 12.50, 20.00, 0.25, date(2026, 1, 1), PRICING_VERIFIED_DATE, ANTHROPIC_PRICING_URL),
    ModelPriceEntry("claude-fable-5", 10.00, 50.00, 12.50, 20.00, 1.00, date(2026, 1, 1), PRICING_VERIFIED_DATE, ANTHROPIC_PRICING_URL),
    ModelPriceEntry("claude-mythos-5-2", 8.00, 40.00, 10.00, 16.00, 0.20, date(2026, 1, 1), PRICING_VERIFIED_DATE, ANTHROPIC_PRICING_URL),
    ModelPriceEntry("claude-mythos-5-1", 10.00, 50.00, 12.50, 20.00, 0.25, date(2026, 1, 1), PRICING_VERIFIED_DATE, ANTHROPIC_PRICING_URL),
    ModelPriceEntry("claude-mythos-5", 10.00, 50.00, 12.50, 20.00, 1.00, date(2026, 1, 1), PRICING_VERIFIED_DATE, ANTHROPIC_PRICING_URL),
    # The bare "fable" choice in the model picker runs the newest Fable.
    ModelPriceEntry("fable", 8.00, 40.00, 10.00, 16.00, 0.20, date(2026, 1, 1), PRICING_VERIFIED_DATE, ANTHROPIC_PRICING_URL),
    ModelPriceEntry("claude-opus-5-6", 4.00, 20.00, 5.00, 8.00, 0.20, date(2026, 1, 1), PRICING_VERIFIED_DATE, ANTHROPIC_PRICING_URL),
    ModelPriceEntry("claude-opus-5-5", 4.00, 20.00, 5.00, 8.00, 0.20, date(2026, 1, 1), PRICING_VERIFIED_DATE, ANTHROPIC_PRICING_URL),
    ModelPriceEntry("claude-opus-5", 5.00, 25.00, 6.25, 10.00, 0.50, date(2026, 1, 1), PRICING_VERIFIED_DATE, ANTHROPIC_PRICING_URL),
    ModelPriceEntry("claude-sonnet-5-6", 2.00, 10.00, 2.50, 4.00, 0.10, date(2026, 1, 1), PRICING_VERIFIED_DATE, ANTHROPIC_PRICING_URL),
    ModelPriceEntry("claude-sonnet-5-5", 2.00, 10.00, 2.50, 4.00, 0.10, date(2026, 1, 1), PRICING_VERIFIED_DATE, ANTHROPIC_PRICING_URL),
    ModelPriceEntry("claude-sonnet-5", 2.00, 10.00, 2.50, 4.00, 0.20, date(2026, 1, 1), PRICING_VERIFIED_DATE, ANTHROPIC_PRICING_URL),
    ModelPriceEntry("claude-haiku-5-5", 0.10, 0.50, 0.125, 0.20, 0.01, date(2026, 1, 1), PRICING_VERIFIED_DATE, ANTHROPIC_PRICING_URL, long_prompt_over=100_000, long_input_multiplier=5.0, long_output_multiplier=5.0),
    ModelPriceEntry("claude-opus-4-8", 5.00, 25.00, 6.25, 10.00, 0.50, date(2025, 9, 1), PRICING_VERIFIED_DATE, ANTHROPIC_PRICING_URL),
    ModelPriceEntry("claude-opus-4-7", 5.00, 25.00, 6.25, 10.00, 0.50, date(2025, 9, 1), PRICING_VERIFIED_DATE, ANTHROPIC_PRICING_URL),
    ModelPriceEntry("claude-opus-4-6", 5.00, 25.00, 6.25, 10.00, 0.50, date(2025, 9, 1), PRICING_VERIFIED_DATE, ANTHROPIC_PRICING_URL),
    ModelPriceEntry("claude-opus-4-5", 5.00, 25.00, 6.25, 10.00, 0.50, date(2025, 9, 1), PRICING_VERIFIED_DATE, ANTHROPIC_PRICING_URL),
    ModelPriceEntry("claude-sonnet-4-6", 3.00, 15.00, 3.75, 6.00, 0.30, date(2025, 5, 1), PRICING_VERIFIED_DATE, ANTHROPIC_PRICING_URL),
    ModelPriceEntry("claude-sonnet-4-5", 3.00, 15.00, 3.75, 6.00, 0.30, date(2025, 5, 1), PRICING_VERIFIED_DATE, ANTHROPIC_PRICING_URL),
    ModelPriceEntry("claude-haiku-4-5", 1.00, 5.00, 1.25, 2.00, 0.10, date(2025, 10, 1), PRICING_VERIFIED_DATE, ANTHROPIC_PRICING_URL),
    ModelPriceEntry("claude-opus-4-1", 15.00, 75.00, 18.75, 30.00, 1.50, date(2025, 5, 1), PRICING_VERIFIED_DATE, ANTHROPIC_PRICING_URL),
    ModelPriceEntry("claude-opus-4", 15.00, 75.00, 18.75, 30.00, 1.50, date(2025, 5, 1), PRICING_VERIFIED_DATE, ANTHROPIC_PRICING_URL),
    ModelPriceEntry("claude-sonnet-4", 3.00, 15.00, 3.75, 6.00, 0.30, date(2025, 5, 1), PRICING_VERIFIED_DATE, ANTHROPIC_PRICING_URL),
    ModelPriceEntry("claude-sonnet-3-7", 3.00, 15.00, 3.75, 6.00, 0.30, date(2025, 2, 1), NO_LONGER_LISTED, ANTHROPIC_PRICING_URL),
    ModelPriceEntry("claude-sonnet-3-5", 3.00, 15.00, 3.75, 6.00, 0.30, date(2024, 6, 1), NO_LONGER_LISTED, ANTHROPIC_PRICING_URL),
    ModelPriceEntry("claude-3-5-sonnet", 3.00, 15.00, 3.75, 6.00, 0.30, date(2024, 6, 1), NO_LONGER_LISTED, ANTHROPIC_PRICING_URL),
    ModelPriceEntry("claude-haiku-3-5", 0.80, 4.00, 1.00, 1.60, 0.08, date(2024, 10, 1), NO_LONGER_LISTED, ANTHROPIC_PRICING_URL),
    ModelPriceEntry("claude-3-5-haiku", 0.80, 4.00, 1.00, 1.60, 0.08, date(2024, 10, 1), NO_LONGER_LISTED, ANTHROPIC_PRICING_URL),
    ModelPriceEntry("claude-opus-3", 15.00, 75.00, 18.75, 30.00, 1.50, date(2024, 3, 1), NO_LONGER_LISTED, ANTHROPIC_PRICING_URL),
    ModelPriceEntry("claude-3-opus", 15.00, 75.00, 18.75, 30.00, 1.50, date(2024, 3, 1), NO_LONGER_LISTED, ANTHROPIC_PRICING_URL),
    # Google Gemini API
    ModelPriceEntry("gemini-3.8-flash", 0.75, 3.75, 0.75, 0.75, 0.075, date(2026, 1, 1), PRICING_VERIFIED_DATE, GEMINI_PRICING_URL),
    ModelPriceEntry("gemini-3.8-flash", 1.50, 7.50, 1.50, 1.50, 0.15, date(2027, 1, 1), PRICING_VERIFIED_DATE, GEMINI_PRICING_URL),
    ModelPriceEntry("gemini-3.6-flash", 0.75, 3.75, 0.75, 0.75, 0.075, date(2026, 1, 1), PRICING_VERIFIED_DATE, GEMINI_PRICING_URL),
    ModelPriceEntry("gemini-3.6-flash", 1.50, 7.50, 1.50, 1.50, 0.15, date(2027, 1, 1), PRICING_VERIFIED_DATE, GEMINI_PRICING_URL),
    ModelPriceEntry("gemini-3-flash-preview", 0.50, 3.00, 0.50, 0.50, 0.05, date(2025, 12, 1), PRICING_VERIFIED_DATE, GEMINI_PRICING_URL),
    ModelPriceEntry("gemini-3.1-flash-lite", 0.25, 1.50, 0.25, 0.25, 0.025, date(2026, 1, 1), PRICING_VERIFIED_DATE, GEMINI_PRICING_URL),
    ModelPriceEntry("gemini-3.1-pro", 2.00, 12.00, 2.00, 2.00, 0.20, date(2026, 1, 1), PRICING_VERIFIED_DATE, GEMINI_PRICING_URL, long_prompt_over=200_000, long_input_multiplier=2.0, long_output_multiplier=1.5),
    ModelPriceEntry("gemini-2.5-pro", 1.25, 10.00, 1.25, 1.25, 0.125, date(2025, 3, 1), NO_LONGER_LISTED, GEMINI_PRICING_URL),
    ModelPriceEntry("gemini-2.5-flash", 0.30, 2.50, 0.30, 0.30, 0.03, date(2025, 3, 1), NO_LONGER_LISTED, GEMINI_PRICING_URL),
    ModelPriceEntry("gemini-2.0-flash", 0.10, 0.40, 0.10, 0.10, 0.025, date(2025, 1, 1), NO_LONGER_LISTED, GEMINI_PRICING_URL),
    ModelPriceEntry("gemini-1.5-pro", 1.25, 5.00, 1.25, 1.25, 0.3125, date(2024, 5, 1), NO_LONGER_LISTED, GEMINI_PRICING_URL),
    ModelPriceEntry("gemini-1.5-flash", 0.075, 0.30, 0.075, 0.075, 0.01875, date(2024, 5, 1), NO_LONGER_LISTED, GEMINI_PRICING_URL),
    # Codex / GPT API. Only full names on the price page are listed: the sizes in
    # one generation differ up to 100x, so a bare "gpt-6" must stay unpriced.
    ModelPriceEntry("gpt-6.3-astra", 8.00, 40.00, 10.00, 20.00, 0.40, date(2026, 1, 1), PRICING_VERIFIED_DATE, CODEX_PRICING_URL, long_prompt_over=272_000, long_input_multiplier=2.0, long_output_multiplier=1.5),
    ModelPriceEntry("gpt-6.2-astra", 8.00, 40.00, 10.00, 20.00, 0.40, date(2026, 1, 1), PRICING_VERIFIED_DATE, CODEX_PRICING_URL, long_prompt_over=272_000, long_input_multiplier=2.0, long_output_multiplier=1.5),
    ModelPriceEntry("gpt-6.2-sol", 2.00, 10.00, 2.50, 5.00, 0.10, date(2026, 1, 1), PRICING_VERIFIED_DATE, CODEX_PRICING_URL, long_prompt_over=272_000, long_input_multiplier=2.0, long_output_multiplier=1.5),
    ModelPriceEntry("gpt-6.1-sol", 2.00, 10.00, 2.50, 5.00, 0.10, date(2026, 1, 1), PRICING_VERIFIED_DATE, CODEX_PRICING_URL, long_prompt_over=272_000, long_input_multiplier=2.0, long_output_multiplier=1.5),
    ModelPriceEntry("gpt-6.1-terra", 1.00, 5.00, 1.25, 2.50, 0.05, date(2026, 1, 1), PRICING_VERIFIED_DATE, CODEX_PRICING_URL, long_prompt_over=272_000, long_input_multiplier=2.0, long_output_multiplier=1.5),
    ModelPriceEntry("gpt-6-astra", 10.00, 50.00, 12.50, 25.00, 1.00, date(2026, 1, 1), PRICING_VERIFIED_DATE, CODEX_PRICING_URL, long_prompt_over=272_000, long_input_multiplier=2.0, long_output_multiplier=1.5),
    ModelPriceEntry("gpt-6-sol", 2.00, 10.00, 2.50, 5.00, 0.20, date(2026, 1, 1), PRICING_VERIFIED_DATE, CODEX_PRICING_URL, long_prompt_over=272_000, long_input_multiplier=2.0, long_output_multiplier=1.5),
    ModelPriceEntry("gpt-6-luna", 0.10, 0.50, 0.125, 0.25, 0.01, date(2026, 1, 1), PRICING_VERIFIED_DATE, CODEX_PRICING_URL, long_prompt_over=272_000, long_input_multiplier=2.0, long_output_multiplier=1.5),
    ModelPriceEntry("gpt-5.6-sol", 5.00, 30.00, 6.25, 12.50, 0.50, date(2026, 1, 1), PRICING_VERIFIED_DATE, CODEX_PRICING_URL, long_prompt_over=272_000, long_input_multiplier=2.0, long_output_multiplier=1.5),
    ModelPriceEntry("gpt-5.6-terra", 2.00, 12.00, 2.50, 5.00, 0.20, date(2026, 1, 1), PRICING_VERIFIED_DATE, CODEX_PRICING_URL, long_prompt_over=272_000, long_input_multiplier=2.0, long_output_multiplier=1.5),
    ModelPriceEntry("gpt-5.6-luna", 0.20, 1.20, 0.25, 0.50, 0.02, date(2026, 1, 1), PRICING_VERIFIED_DATE, CODEX_PRICING_URL, long_prompt_over=272_000, long_input_multiplier=2.0, long_output_multiplier=1.5),
    ModelPriceEntry("gpt-5.3-codex", 1.75, 14.00, 1.75, 1.75, 0.175, date(2025, 12, 1), PRICING_VERIFIED_DATE, CODEX_PRICING_URL),
    ModelPriceEntry("gpt-5-codex", 1.25, 10.00, 1.25, 1.25, 0.125, date(2025, 8, 1), NO_LONGER_LISTED, CODEX_PRICING_URL),
    ModelPriceEntry("gpt-5", 1.25, 10.00, 1.25, 1.25, 0.125, date(2025, 8, 1), NO_LONGER_LISTED, CODEX_PRICING_URL),
    ModelPriceEntry("gpt-4.1", 2.00, 8.00, 2.00, 2.00, 0.50, date(2025, 4, 1), PRICING_VERIFIED_DATE, CODEX_PRICING_URL),
    ModelPriceEntry("gpt-4o", 2.50, 10.00, 2.50, 2.50, 1.25, date(2024, 5, 1), PRICING_VERIFIED_DATE, CODEX_PRICING_URL),
    ModelPriceEntry("codex-mini", 1.50, 6.00, 1.50, 1.50, 0.375, date(2025, 5, 1), NO_LONGER_LISTED, CODEX_PRICING_URL),
    ModelPriceEntry("o4-mini", 1.10, 4.40, 1.10, 1.10, 0.275, date(2025, 4, 1), NO_LONGER_LISTED, CODEX_PRICING_URL),
    ModelPriceEntry("o3-mini", 1.10, 4.40, 1.10, 1.10, 0.55, date(2025, 1, 1), NO_LONGER_LISTED, CODEX_PRICING_URL),
    ModelPriceEntry("o3", 2.00, 8.00, 2.00, 2.00, 0.50, date(2025, 4, 1), NO_LONGER_LISTED, CODEX_PRICING_URL),
    ModelPriceEntry("o1", 15.00, 60.00, 15.00, 15.00, 7.50, date(2024, 12, 1), NO_LONGER_LISTED, CODEX_PRICING_URL),
)

_SORTED_REGISTRY: tuple[ModelPriceEntry, ...] = tuple(
    sorted(_PRICE_REGISTRY, key=lambda e: (-len(e.prefix), -e.effective_date.toordinal()))
)


def is_subscription_placeholder_model(model: Optional[str]) -> bool:
    """Return True when the model string is a plan-only placeholder rather than a priced SKU."""
    if not model:
        return False
    norm = _BRACKET_SUFFIX_RE.sub("", model.strip().lower())
    return any(
        norm == p or norm.startswith(p + "-") or norm.startswith(p + "_")
        for p in _SUBSCRIPTION_PLACEHOLDER_PREFIXES
    )


def _matches_boundary(norm_model: str, prefix: str) -> bool:
    if norm_model == prefix:
        return True
    if not norm_model.startswith(prefix):
        return False
    next_char = norm_model[len(prefix)]
    # "gpt-5.6" and "claude-opus-5-7" are other versions, not variants of "gpt-5" and
    # "claude-opus-5". A release date such as "-20250514" is the same model.
    if _OTHER_VERSION_RE.match(norm_model[len(prefix):]):
        return False
    return next_char in ("-", ".", "_", ":")


def lookup_model_price(
    model: Optional[str],
    *,
    as_of: Optional[date] = None,
) -> Optional[ModelPriceEntry]:
    """Resolve a model identifier to its pricing entry on ``as_of`` (default: today)."""
    if not model:
        return None
    if as_of is None:
        as_of = date.today()
    norm = _BRACKET_SUFFIX_RE.sub("", model.strip().lower())
    if not norm or norm == "unknown" or is_subscription_placeholder_model(norm):
        return None
    # Strip leading provider namespace if present (e.g. "anthropic/claude-sonnet-4-6" or "models/gemini-2.5-flash")
    if "/" in norm:
        norm = norm.rsplit("/", 1)[-1]

    for entry in _SORTED_REGISTRY:
        if entry.effective_date > as_of:
            continue
        if _matches_boundary(norm, entry.prefix):
            return entry
    return None


def has_known_price(model: Optional[str], *, as_of: Optional[date] = None) -> bool:
    """Return True when ``model`` maps to a verified API pricing entry."""
    return lookup_model_price(model, as_of=as_of) is not None


def calculate_token_cost_usd(
    model: Optional[str],
    *,
    new_input_tokens: int = 0,
    output_tokens: int = 0,
    cache_write_5m_tokens: int = 0,
    cache_write_1h_tokens: int = 0,
    cache_read_tokens: int = 0,
    reasoning_tokens: int = 0,
    as_of: Optional[date] = None,
    single_request: bool = True,
) -> Optional[float]:
    """Return API-rate USD cost for normalized token counts, or None when unpriced.

    Note: ``new_input_tokens`` must be uncached new input tokens (after provider
    normalization). ``reasoning_tokens`` are billed at the model's output rate
    when reported separately from ``output_tokens``; never pass them when the
    provider already includes them in its output count. Pass
    ``single_request=False`` for sums over many requests, where the long-prompt
    rates cannot be judged from the total.
    """
    entry = lookup_model_price(model, as_of=as_of)
    if entry is None:
        return None
    total_out = max(0, int(output_tokens or 0)) + max(0, int(reasoning_tokens or 0))
    new_in = max(0, int(new_input_tokens or 0))
    write_5m = max(0, int(cache_write_5m_tokens or 0))
    write_1h = max(0, int(cache_write_1h_tokens or 0))
    cache_read = max(0, int(cache_read_tokens or 0))
    in_mult = out_mult = 1.0
    prompt_tokens = new_in + write_5m + write_1h + cache_read
    if single_request and entry.long_prompt_over is not None and prompt_tokens > entry.long_prompt_over:
        in_mult = entry.long_input_multiplier
        out_mult = entry.long_output_multiplier
    usd = (
        in_mult
        * (
            new_in * entry.input_per_m
            + write_5m * entry.cache_write_5m_per_m
            + write_1h * entry.cache_write_1h_per_m
            + cache_read * entry.cache_read_per_m
        )
        + out_mult * total_out * entry.output_per_m
    ) / 1_000_000.0
    return round(usd, 6)
