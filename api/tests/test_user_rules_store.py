"""TDD tests for imported user rules and custom skills store.

All realistic-shaped test tokens in this module are constructed dynamically at
runtime so this test file never contains literal credentials.
"""
from __future__ import annotations

import stat
import sys
from pathlib import Path

import pytest

API_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(API_DIR))

from services import user_rules_store  # noqa: E402


def _make_synthetic_anthropic_key() -> str:
    body = "9kLmN2pQrStUvWxYz45678mKpQzR9wVnX3bJcF7hTgD8sL2yU6vB4e"
    return "".join(["sk", "-ant-", "api03-", body])


def _make_synthetic_github_token() -> str:
    body = "9kLmN2pQrStUvWxYz45678mKpQzR9wVnX389"
    return "".join(["gh", "p_", body])


def _make_synthetic_openai_key() -> str:
    body = "8nBvCxZlKjHgFdSaPmKrTyUiOp4928374651zQxW"
    return "".join(["sk", "-proj-", body])


def test_save_rule_writes_atomic_0600_and_redacts_secrets(tmp_path: Path):
    data_dir = tmp_path / "youros_data"
    anthropic_key = _make_synthetic_anthropic_key()
    github_token = _make_synthetic_github_token()

    written_path, redaction_count = user_rules_store.save_rule(
        f"Plan Audit {github_token}",
        f"Always verify file paths before writing plans.\nStaging key: {anthropic_key}\n",
        source="Antigravity (Gemini)",
        slug_hint="plan-audit",
        data_dir=data_dir,
    )

    assert written_path == data_dir / "users" / "default" / "rules" / "plan-audit.md"
    assert written_path.exists()
    assert redaction_count == 2

    # Owner read/write only (0o600)
    mode = stat.S_IMODE(written_path.stat().st_mode)
    assert mode == 0o600

    saved_text = written_path.read_text(encoding="utf-8")
    assert saved_text.startswith("# Plan Audit [REDACTED:github_token]\n\n_Imported from Antigravity (Gemini)_\n\n")
    assert "Always verify file paths before writing plans." in saved_text
    assert "[REDACTED:anthropic_api_key]" in saved_text
    assert anthropic_key not in saved_text
    assert github_token not in saved_text


def test_save_rule_uses_youros_home_when_data_dir_omitted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    home_data = tmp_path / "env_home"
    monkeypatch.setenv("YOUROS_HOME", str(home_data))

    written_path, redaction_count = user_rules_store.save_rule(
        "Plain Language",
        "Write clear, concise sentences with zero jargon.",
        source="Claude",
    )

    assert redaction_count == 0
    assert written_path == home_data / "users" / "default" / "rules" / "plain-language.md"
    assert written_path.exists()


def test_list_rules_returns_sorted_metadata_and_skips_symlinks_and_secrets(tmp_path: Path):
    data_dir = tmp_path / "youros_data"
    rules_folder = data_dir / "users" / "default" / "rules"

    # Empty / missing directory returns empty list cleanly
    assert user_rules_store.list_rules(data_dir=data_dir) == []

    user_rules_store.save_rule(
        "Zeta Rule",
        "Last alphabetically.",
        source="Codex",
        slug_hint="zeta-rule",
        data_dir=data_dir,
    )
    user_rules_store.save_rule(
        "Alpha Guardrail",
        "First alphabetically.",
        source="Claude",
        slug_hint="alpha-guardrail",
        data_dir=data_dir,
    )

    # Plant a secret-named markdown file, a non-markdown file, and a symlink
    (rules_folder / "oauth_tokens.md").write_text("# Secret\nshould skip\n", encoding="utf-8")
    (rules_folder / "notes.txt").write_text("not markdown\n", encoding="utf-8")
    outside = tmp_path / "outside.md"
    outside.write_text("# Escaped\nshould skip\n", encoding="utf-8")
    (rules_folder / "linked.md").symlink_to(outside)

    entries = user_rules_store.list_rules(data_dir=data_dir)
    assert [e["id"] for e in entries] == ["alpha-guardrail", "zeta-rule"]
    assert entries[0]["title"] == "Alpha Guardrail"
    assert entries[0]["path"] == str(rules_folder / "alpha-guardrail.md")
    assert entries[0]["size_bytes"] > 0
    assert isinstance(entries[0]["updated_at"], str) and entries[0]["updated_at"]
    assert entries[1]["title"] == "Zeta Rule"


def test_build_rules_prompt_block_missing_or_empty_returns_empty_string(tmp_path: Path):
    missing_dir = tmp_path / "missing_data"
    assert user_rules_store.build_rules_prompt_block(data_dir=missing_dir) == ""

    empty_rules = missing_dir / "users" / "default" / "rules"
    empty_rules.mkdir(parents=True)
    assert user_rules_store.build_rules_prompt_block(data_dir=missing_dir) == ""


def test_build_rules_prompt_block_formats_redacts_and_bounds_max_chars(tmp_path: Path):
    data_dir = tmp_path / "youros_data"
    rules_folder = data_dir / "users" / "default" / "rules"
    openai_key = _make_synthetic_openai_key()

    user_rules_store.save_rule(
        "Communication Style",
        "Use plain language. Never use jargon.",
        source="Claude",
        slug_hint="01-communication",
        data_dir=data_dir,
    )
    user_rules_store.save_rule(
        "Plan Audit Skill",
        "Verify every file path and helper before writing a plan.",
        source="Antigravity (Gemini)",
        slug_hint="02-plan-audit",
        data_dir=data_dir,
    )

    # Simulate a manually edited rule file on disk that accidentally contains a raw secret
    (rules_folder / "03-manual-rule.md").write_text(
        f"# Manual Rule\n\nNever leak {openai_key} in responses.\n",
        encoding="utf-8",
    )

    block = user_rules_store.build_rules_prompt_block(data_dir=data_dir)
    assert block.startswith(
        "User rules and custom skills (imported personal guardrails; follow these across every reply and plan):"
    )
    assert "### Communication Style\n" in block
    assert "Use plain language. Never use jargon." in block
    assert "### Plan Audit Skill\n" in block
    assert "Verify every file path and helper before writing a plan." in block
    assert "### Manual Rule\n" in block
    assert "[REDACTED:openai_api_key]" in block
    assert openai_key not in block

    # Ordering is sorted by filename
    assert block.index("### Communication Style") < block.index("### Plan Audit Skill")
    assert block.index("### Plan Audit Skill") < block.index("### Manual Rule")

    # Strict max_chars truncation
    bounded = user_rules_store.build_rules_prompt_block(data_dir=data_dir, max_chars=220)
    assert len(bounded) <= 220
    assert bounded.endswith("...(truncated)")


def test_all_three_chat_providers_inject_imported_user_rules(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from services import chat_providers

    data_dir = tmp_path / "youros_data"
    monkeypatch.setenv("YOUROS_HOME", str(data_dir))
    user_rules_store.save_rule(
        "Plan Audit Guardrail",
        "Verify exact file paths and existing helpers before writing any plan.",
        source="Antigravity (Gemini)",
        slug_hint="plan-audit-guardrail",
        data_dir=data_dir,
    )

    claude_prompt = chat_providers._compose_system_prompt(None, messages=[])
    claude_cached = chat_providers._build_cached_system_blocks(None, messages=[])
    gemini_prompt = chat_providers._build_gemini_system_prompt(None, messages=[])
    codex_prompt = chat_providers._build_codex_system_prompt(messages=[])

    marker = "Verify exact file paths and existing helpers before writing any plan."
    assert marker in claude_prompt
    assert any(marker in block.get("text", "") for block in claude_cached)
    assert marker in gemini_prompt
    assert marker in codex_prompt
