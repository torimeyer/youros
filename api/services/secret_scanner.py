"""Automated secret-leak scanner and redaction utilities.

Detects real-shaped API keys, OAuth tokens, private keys, and high-entropy
JWTs in text, logs, docs, and test fixtures while filtering out obvious
synthetic placeholder values used in unit tests.
"""
from __future__ import annotations

import math
import os
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable


@dataclass(frozen=True)
class SecretFinding:
    """A single detected secret with a redacted preview (never the raw token)."""

    kind: str
    path: str
    line: int
    redacted_preview: str


DEFAULT_EXCLUDE_DIRS: frozenset[str] = frozenset(
    {
        ".git",
        ".venv",
        "venv",
        "node_modules",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        "dist",
        "build",
    }
)

_BINARY_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".bin",
        ".bz2",
        ".db",
        ".dll",
        ".dmg",
        ".dylib",
        ".eot",
        ".exe",
        ".gif",
        ".gz",
        ".icns",
        ".ico",
        ".jpeg",
        ".jpg",
        ".mov",
        ".mp3",
        ".mp4",
        ".pdf",
        ".pkg",
        ".png",
        ".pyc",
        ".pyo",
        ".so",
        ".sqlite",
        ".sqlite3",
        ".tar",
        ".ttf",
        ".wav",
        ".webp",
        ".woff",
        ".woff2",
        ".xz",
        ".zip",
    }
)

# Ordered from most specific to least specific so overlapping patterns
# (such as Anthropic sk-ant-* vs generic OpenAI sk-*) classify cleanly.
_SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "anthropic_api_key",
        re.compile(
            r"(?<![A-Za-z0-9_-])"
            r"sk-ant-(?:api\d{2}-|admin\d{2}-|oat\d{2}-)?[A-Za-z0-9_-]{24,}"
            r"(?![A-Za-z0-9_-])"
        ),
    ),
    (
        "openai_api_key",
        re.compile(
            r"(?<![A-Za-z0-9_-])"
            r"sk-(?:proj-[A-Za-z0-9_-]{24,}|svcacct-[A-Za-z0-9_-]{24,}|(?!ant-)[A-Za-z0-9]{32,})"
            r"(?![A-Za-z0-9_-])"
        ),
    ),
    (
        "google_api_key",
        re.compile(r"(?<![A-Za-z0-9_-])AIza[0-9A-Za-z_-]{35}(?![A-Za-z0-9_-])"),
    ),
    (
        "google_oauth_token",
        re.compile(
            r"(?<![A-Za-z0-9._-])"
            r"ya29\.[0-9A-Za-z._-]{24,}[0-9A-Za-z_-]"
            r"(?![A-Za-z0-9_-])"
        ),
    ),
    (
        "github_token",
        re.compile(
            r"(?<![A-Za-z0-9_-])"
            r"(?:ghp_[A-Za-z0-9]{36}|gho_[A-Za-z0-9]{36}|github_pat_[A-Za-z0-9_]{30,})"
            r"(?![A-Za-z0-9_-])"
        ),
    ),
    (
        "slack_token",
        re.compile(r"(?<![A-Za-z0-9_-])xox[baprs]-[0-9A-Za-z-]{20,}(?![A-Za-z0-9_-])"),
    ),
    (
        "private_key",
        re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----"),
    ),
    (
        "jwt",
        re.compile(
            r"(?<![A-Za-z0-9_-])"
            r"eyJ[A-Za-z0-9_-]{12,}\.eyJ[A-Za-z0-9_-]{12,}\.[A-Za-z0-9_-]{16,}"
            r"(?![A-Za-z0-9_-])"
        ),
    ),
)

_PEM_BLOCK_RE = re.compile(
    r"-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----"
    r"[\s\S]*?"
    r"-----END (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----"
)

_PREFIX_STRIPPERS: dict[str, re.Pattern[str]] = {
    "anthropic_api_key": re.compile(r"^sk-ant-(?:api\d{2}-|admin\d{2}-|oat\d{2}-)?"),
    "openai_api_key": re.compile(r"^sk-(?:proj-|svcacct-)?"),
    "google_api_key": re.compile(r"^AIza"),
    "google_oauth_token": re.compile(r"^ya29\."),
    "github_token": re.compile(r"^(?:ghp_|gho_|github_pat_)"),
    "slack_token": re.compile(r"^xox[baprs]-"),
}

_PLACEHOLDER_MARKERS: tuple[str, ...] = (
    "test",
    "fake",
    "dummy",
    "example",
    "placeholder",
    "sample",
    "mock",
    "stub",
    "redacted",
    "your_",
    "your-",
    "changeme",
    "replaceme",
    "replace_me",
    "insert_",
    "invalid",
    "notareal",
    "not_a_real",
    "not-a-real",
    "not-valid",
    "not_valid",
    "secretvalue",
    "secret_value",
    "secret-value",
    "fixture",
    "demo",
)

_TRIVIAL_SEQUENCES: tuple[str, ...] = (
    "0000",
    "1111",
    "9999",
    "xxxx",
    "aaaa",
    "123456",
    "012345",
    "654321",
    "abcdef",
    "fedcba",
    "abc123",
    "qwerty",
)

_REPEATED_CHAR_RE = re.compile(r"(.)\1{4,}")
_LONG_LOWERCASE_WORD_RE = re.compile(r"[a-z]{16,}")


def _char_class_count(value: str) -> int:
    """Count distinct alphanumeric character classes (upper, lower, digit)."""
    has_upper = any("A" <= ch <= "Z" for ch in value)
    has_lower = any("a" <= ch <= "z" for ch in value)
    has_digit = any("0" <= ch <= "9" for ch in value)
    return int(has_upper) + int(has_lower) + int(has_digit)


def _shannon_entropy(value: str) -> float:
    """Compute Shannon entropy in bits per character."""
    if not value:
        return 0.0
    counts = Counter(value)
    length = len(value)
    return -sum((c / length) * math.log2(c / length) for c in counts.values())


def _is_short_repeating_cycle(value: str) -> bool:
    """Return True if value is mostly a repeated 1 to 6 character motif."""
    length = len(value)
    if length < 12:
        return False
    lowered = value.lower()
    for period in range(1, 7):
        motif = lowered[:period]
        repeated = (motif * ((length // period) + 1))[:length]
        matches = sum(a == b for a, b in zip(lowered, repeated))
        if matches / length >= 0.75:
            return True
    return False


def _extract_payload(kind: str, token: str) -> str:
    """Return the variable secret body to inspect for placeholders and entropy."""
    if kind == "jwt":
        parts = token.split(".")
        return parts[2] if len(parts) == 3 else token
    stripper = _PREFIX_STRIPPERS.get(kind)
    if stripper is not None:
        return stripper.sub("", token, count=1)
    return token


def _is_synthetic_placeholder(kind: str, token: str) -> bool:
    """Return True when a matched token is clearly a fake test placeholder."""
    if kind == "private_key":
        return False

    payload = _extract_payload(kind, token)
    if not payload:
        return True

    lowered = payload.lower()
    if any(marker in lowered for marker in _PLACEHOLDER_MARKERS):
        return True
    if kind == "jwt" and "signature" in lowered:
        return True
    if any(seq in lowered for seq in _TRIVIAL_SEQUENCES):
        return True
    if _REPEATED_CHAR_RE.search(lowered):
        return True
    if _LONG_LOWERCASE_WORD_RE.search(payload):
        return True
    if _char_class_count(payload) < 2:
        return True
    if _is_short_repeating_cycle(payload):
        return True

    min_entropy = 3.0 if kind == "slack_token" else 3.2
    if _shannon_entropy(payload) < min_entropy:
        return True

    return False


def _redact_preview(secret: str, kind: str) -> str:
    """Build a safe preview that never exposes the raw credential."""
    if kind == "private_key":
        return "-----BEGIN...[REDACTED:private_key]"
    if len(secret) < 16:
        return f"[REDACTED:{kind}]"
    return f"{secret[:6]}...[REDACTED:{kind}]"


def _find_line_matches(line: str) -> list[tuple[int, int, str, str]]:
    """Return sorted non-overlapping (start, end, kind, token) matches in a line."""
    accepted: list[tuple[int, int, str, str]] = []
    occupied: list[tuple[int, int]] = []

    for kind, pattern in _SECRET_PATTERNS:
        for match in pattern.finditer(line):
            start, end = match.span()
            if any(start < occ_end and end > occ_start for occ_start, occ_end in occupied):
                continue
            token = match.group(0)
            if _is_synthetic_placeholder(kind, token):
                continue
            occupied.append((start, end))
            accepted.append((start, end, kind, token))

    accepted.sort(key=lambda item: item[0])
    return accepted


def scan_text(text: str, source_name: str = "<memory>") -> list[SecretFinding]:
    """Scan text for real-shaped credentials and return redacted findings."""
    findings: list[SecretFinding] = []
    for line_no, line in enumerate(text.splitlines(), start=1):
        for _start, _end, kind, token in _find_line_matches(line):
            findings.append(
                SecretFinding(
                    kind=kind,
                    path=source_name,
                    line=line_no,
                    redacted_preview=_redact_preview(token, kind),
                )
            )
    return findings


def redact_secrets(text: str) -> str:
    """Replace any detected secret in text with ``[REDACTED:<kind>]``."""
    masked = _PEM_BLOCK_RE.sub("[REDACTED:private_key]", text)
    output_lines: list[str] = []
    for line in masked.splitlines(keepends=True):
        matches = _find_line_matches(line)
        if not matches:
            output_lines.append(line)
            continue
        rebuilt: list[str] = []
        cursor = 0
        for start, end, kind, _token in matches:
            rebuilt.append(line[cursor:start])
            rebuilt.append(f"[REDACTED:{kind}]")
            cursor = end
        rebuilt.append(line[cursor:])
        output_lines.append("".join(rebuilt))
    return "".join(output_lines)


def _is_binary_file(path: Path) -> bool:
    """Return True if the file extension or initial bytes indicate binary data."""
    if path.suffix.lower() in _BINARY_EXTENSIONS:
        return True
    try:
        with path.open("rb") as handle:
            sample = handle.read(8192)
    except OSError:
        return True
    return b"\x00" in sample


def _scan_file(path: Path) -> list[SecretFinding]:
    """Scan a single text file, skipping binary or unreadable files."""
    if path.is_symlink() or not path.is_file() or _is_binary_file(path):
        return []
    try:
        content = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return []
    return scan_text(content, source_name=str(path))


def scan_directory(
    root: Path,
    *,
    exclude_dirs: set[str] | None = None,
) -> list[SecretFinding]:
    """Recursively scan text files under ``root`` for leaked secrets.

    Always skips default excluded directories (such as ``.git``, ``.venv``,
    ``node_modules``, and ``__pycache__``) plus any additional directory names
    passed via ``exclude_dirs``. Binary files and symlinks are skipped.
    """
    base = Path(root)
    if not base.exists():
        return []
    if base.is_file():
        return _scan_file(base)

    effective_excludes: Iterable[str] = (
        DEFAULT_EXCLUDE_DIRS | exclude_dirs if exclude_dirs else DEFAULT_EXCLUDE_DIRS
    )
    excluded_set = set(effective_excludes)

    findings: list[SecretFinding] = []
    for dirpath, dirnames, filenames in os.walk(base, topdown=True, followlinks=False):
        dirnames[:] = sorted(d for d in dirnames if d not in excluded_set)
        parent = Path(dirpath)
        for filename in sorted(filenames):
            findings.extend(_scan_file(parent / filename))
    return findings
