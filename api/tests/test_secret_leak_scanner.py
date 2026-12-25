"""Tests for the automated secret-leak scanner and repository hygiene check.

All realistic-shaped test tokens in this module are constructed dynamically
at runtime so this test file itself never contains literal credentials.
"""
from __future__ import annotations

import base64
import json
import sys
from pathlib import Path

import pytest

API_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = API_DIR.parent
sys.path.insert(0, str(API_DIR))

from services.secret_scanner import (  # noqa: E402
    SecretFinding,
    redact_secrets,
    scan_directory,
    scan_text,
)


# ---------------------------------------------------------------------------
# Dynamic synthetic token builders (no literal secrets in source code)
# ---------------------------------------------------------------------------

def _make_anthropic_api03_key() -> str:
    body = "9kLmN2pQrStUvWxYz45678mKpQzR9wVnX3bJcF7hTgD8sL2yU6vB4e"
    return "".join(["sk", "-ant-", "api03-", body])


def _make_anthropic_short_prefix_key() -> str:
    body = "7qWrTzUiOpAsDfGhJkLzXcVbNm3849201"
    return "".join(["sk", "-ant-", body])


def _make_openai_proj_key() -> str:
    body = "8nBvCxZlKjHgFdSaPmKrTyUiOp4928374651zQxW"
    return "".join(["sk", "-proj-", body])


def _make_openai_svcacct_key() -> str:
    body = "5mNbVcXzAsDfGhJkLpWeRtYuIoP7382916450zXyW"
    return "".join(["sk", "-svcacct-", body])


def _make_openai_legacy_key() -> str:
    body = "4rTgBnHyUjMkIoLpQwAsZxCv9871236540DfGhJk"
    return "".join(["sk", "-", body])


def _make_google_api_key() -> str:
    # 35 chars after the 4-char prefix = 39 chars total
    body = "SyD9kLmN2pQrStUvWxYz45678mKpQzR9wVn"
    assert len(body) == 35
    return "".join(["AI", "za", body])


def _make_google_oauth_token() -> str:
    body = "a0AfB_byC8kLmN2pQrStUvWxYz45678mKpQzR9wVnX3bJc"
    return "".join(["ya", "29.", body])


def _make_github_pat_classic() -> str:
    body = "9kLmN2pQrStUvWxYz45678mKpQzR9wVnX389"
    assert len(body) == 36
    return "".join(["gh", "p_", body])


def _make_github_oauth_token() -> str:
    body = "7qWrTzUiOpAsDfGhJkLzXcVbNm3849201zQx"
    assert len(body) == 36
    return "".join(["gh", "o_", body])


def _make_github_fine_grained_pat() -> str:
    body = "11AB2C3D4E5F6G7H8I9J0K_9kLmN2pQrStUvWxYz45678"
    return "".join(["github", "_pat_", body])


def _make_slack_token(kind_char: str = "b") -> str:
    seg1 = "482917364512"
    seg2 = "9182736451234"
    seg3 = "kL9mNpQrStUvWxYz23456789"
    return "".join(["xo", "x", kind_char, "-", seg1, "-", seg2, "-", seg3])


def _make_pem_block(key_type: str = "RSA ") -> str:
    header = "".join(["-----", "BEGIN ", key_type, "PRIVATE KEY", "-----"])
    footer = "".join(["-----", "END ", key_type, "PRIVATE KEY", "-----"])
    body_line = "MIIEpAIBAAKCAQEA7kLmN2pQrStUvWxYz45678mKpQzR9wVnX3bJcF7hTgD8sL2y"
    return f"{header}\n{body_line}\n{footer}"


def _make_jwt() -> str:
    header = base64.urlsafe_b64encode(
        json.dumps({"alg": "HS256", "typ": "JWT"}).encode()
    ).decode().rstrip("=")
    payload = base64.urlsafe_b64encode(
        json.dumps({"sub": "usr_849201", "role": "admin", "iat": 1735150000}).encode()
    ).decode().rstrip("=")
    sig = "9kLmN2pQrStUvWxYz45678mKpQzR9wVnX3bJcF7hTgD"
    return f"{header}.{payload}.{sig}"


# ---------------------------------------------------------------------------
# Category detection tests
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    ("builder", "expected_kind"),
    [
        (_make_anthropic_api03_key, "anthropic_api_key"),
        (_make_anthropic_short_prefix_key, "anthropic_api_key"),
        (_make_openai_proj_key, "openai_api_key"),
        (_make_openai_svcacct_key, "openai_api_key"),
        (_make_openai_legacy_key, "openai_api_key"),
        (_make_google_api_key, "google_api_key"),
        (_make_google_oauth_token, "google_oauth_token"),
        (_make_github_pat_classic, "github_token"),
        (_make_github_oauth_token, "github_token"),
        (_make_github_fine_grained_pat, "github_token"),
        (lambda: _make_slack_token("b"), "slack_token"),
        (lambda: _make_slack_token("p"), "slack_token"),
        (_make_pem_block, "private_key"),
        (lambda: _make_pem_block("EC "), "private_key"),
        (lambda: _make_pem_block("OPENSSH "), "private_key"),
        (lambda: _make_pem_block(""), "private_key"),
        (_make_jwt, "jwt"),
    ],
)
def test_scan_text_detects_each_secret_category_and_redacts_preview(
    builder, expected_kind
):
    secret = builder()
    text = f"line one is clean\nAuthorization: Bearer {secret}\nline three is clean\n"

    findings = scan_text(text, source_name="sample.log")

    assert len(findings) == 1
    finding = findings[0]
    assert isinstance(finding, SecretFinding)
    assert finding.kind == expected_kind
    assert finding.path == "sample.log"
    assert finding.line == 2
    # The preview must never echo the full secret value.
    assert secret not in finding.redacted_preview
    assert "REDACTED" in finding.redacted_preview


def test_scan_text_reports_multiple_secrets_with_accurate_line_numbers():
    k1 = _make_anthropic_api03_key()
    k2 = _make_github_pat_classic()
    k3 = _make_google_oauth_token()
    text = f"clean line\nANTHROPIC_API_KEY={k1}\n\nGH={k2} GOOGLE={k3}\n"

    findings = scan_text(text, source_name="env.dump")

    assert [(f.kind, f.line) for f in findings] == [
        ("anthropic_api_key", 2),
        ("github_token", 4),
        ("google_oauth_token", 4),
    ]
    for secret, finding in zip([k1, k2, k3], findings):
        assert secret not in finding.redacted_preview


def test_scan_text_anthropic_key_is_not_double_reported_as_openai():
    key = _make_anthropic_api03_key()
    findings = scan_text(f"key={key}")
    assert len(findings) == 1
    assert findings[0].kind == "anthropic_api_key"


# ---------------------------------------------------------------------------
# Placeholder / false-positive suppression tests
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "placeholder_text",
    [
        "API_KEY=sk-test",
        "API_KEY=" + "sk" + "-ant-test-1234567890abcdef1234567890",
        "API_KEY=" + "sk" + "-ant-api03-fake-key-for-unit-tests-only-0000",
        "API_KEY=" + "sk" + "-ant-api03-dummy_placeholder_value_for_tests",
        "API_KEY=" + "sk" + "-ant-api03-xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx",
        "API_KEY=" + "sk" + "-proj-example-token-000000000000000000000000",
        "API_KEY=" + "sk" + "-000000000000000000000000000000000000",
        "API_KEY=" + "sk" + "-123456789012345678901234567890123456",
        "API_KEY=" + "sk" + "-abc123abc123abc123abc123abc123abc123",
        "TOKEN=ya29.test",
        "TOKEN=" + "ya" + "29.test_dummy_oauth_token_for_local_tests",
        "TOKEN=" + "ya" + "29.drive-token-not-valid-for-gemini",
        "API_KEY=" + "sk" + "-ant-api03-verylongsecretvalue-Ab12Cd34",
        "KEY=" + "AI" + "zaSyFakeExample000000000000000000000",
        "GH=" + "gh" + "p_xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx",
        "GH=" + "gh" + "p_1234567890abcdef1234567890abcdef1234",
        "SLACK=" + "xo" + "xb-000000000000-000000000000-exampledummyvalue",
        "JWT=eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiJ0ZXN0In0.placeholder_signature_0000",
    ],
)
def test_scan_text_ignores_obvious_synthetic_placeholders(placeholder_text):
    assert scan_text(placeholder_text, source_name="test_fixture.py") == []


# ---------------------------------------------------------------------------
# Redaction utility tests
# ---------------------------------------------------------------------------

def test_redact_secrets_masks_real_tokens_and_preserves_surrounding_text():
    anth = _make_anthropic_api03_key()
    gh = _make_github_pat_classic()
    placeholder = "sk-test"
    original = (
        f"header: keep me\n"
        f"ANTHROPIC={anth} and GH={gh} (dummy={placeholder})\n"
        f"footer: untouched\n"
    )

    redacted = redact_secrets(original)

    assert anth not in redacted
    assert gh not in redacted
    assert "[REDACTED:anthropic_api_key]" in redacted
    assert "[REDACTED:github_token]" in redacted
    assert "header: keep me" in redacted
    assert f"(dummy={placeholder})" in redacted
    assert "footer: untouched" in redacted


def test_redact_secrets_masks_full_pem_private_key_block():
    pem = _make_pem_block("RSA ")
    original = f"before\n{pem}\nafter\n"

    redacted = redact_secrets(original)

    assert "PRIVATE KEY" not in redacted
    assert "MIIEpAIBAAKCAQEA" not in redacted
    assert redacted == "before\n[REDACTED:private_key]\nafter\n"


def test_redact_secrets_masks_truncated_single_line_pem_header():
    header = "".join(["-----", "BEGIN ", "OPENSSH ", "PRIVATE KEY", "-----"])
    original = f"truncated log: {header}"
    assert redact_secrets(original) == "truncated log: [REDACTED:private_key]"


def test_redact_secrets_leaves_clean_text_unchanged():
    clean = "No credentials here, only plain prose and ya29.test placeholders."
    assert redact_secrets(clean) == clean


# ---------------------------------------------------------------------------
# Directory scanning tests
# ---------------------------------------------------------------------------

def test_scan_directory_handles_missing_path(tmp_path):
    assert scan_directory(tmp_path / "does_not_exist") == []

def test_scan_directory_finds_leaks_and_skips_excluded_and_binary_files(tmp_path):
    # Clean file
    (tmp_path / "clean.md").write_text("Just documentation.\n", encoding="utf-8")

    # Leaking file in nested dir
    nested = tmp_path / "sub"
    nested.mkdir()
    leaked_key = _make_google_api_key()
    (nested / "leak.txt").write_text(f"google_key={leaked_key}\n", encoding="utf-8")

    # Binary file containing a secret-shaped byte pattern must be skipped
    (tmp_path / "blob.bin").write_bytes(b"\x00\x01\x02" + leaked_key.encode() + b"\x00")
    (tmp_path / "image.png").write_bytes(b"\x89PNG\r\n\x1a\n" + leaked_key.encode())

    # Default excluded dirs must be skipped
    for dirname in (".git", ".venv", "node_modules", "__pycache__"):
        d = tmp_path / dirname
        d.mkdir()
        (d / "ignored.txt").write_text(f"secret={leaked_key}\n", encoding="utf-8")

    # Custom excluded dir must also be skipped
    custom = tmp_path / "vendor_cache"
    custom.mkdir()
    (custom / "ignored.txt").write_text(f"secret={leaked_key}\n", encoding="utf-8")

    findings = scan_directory(tmp_path, exclude_dirs={"vendor_cache"})

    assert len(findings) == 1
    assert findings[0].kind == "google_api_key"
    assert findings[0].path.endswith("sub/leak.txt")
    assert findings[0].line == 1
    assert leaked_key not in findings[0].redacted_preview


# ---------------------------------------------------------------------------
# Real repository hygiene test
# ---------------------------------------------------------------------------

def test_repo_tests_docs_and_marketing_have_no_leaked_secrets():
    targets = [
        REPO_ROOT / "api" / "tests",
        REPO_ROOT / "docs",
        REPO_ROOT / "marketing",
    ]
    all_findings: list[SecretFinding] = []
    for target in targets:
        if target.exists():
            all_findings.extend(scan_directory(target))

    assert all_findings == [], (
        "Potential leaked secrets detected:\n"
        + "\n".join(
            f"  {f.path}:{f.line} [{f.kind}] {f.redacted_preview}"
            for f in all_findings
        )
    )
