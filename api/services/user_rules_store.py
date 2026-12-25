"""Persistent store for imported user rules and custom skills.

Saves personal guardrails, standing instructions, and custom skills as
individual markdown files under ``<data_dir>/users/default/rules/<slug>.md``
with automatic secret redaction and owner-only permissions (``0o600``), and
builds a bounded prompt block that chat providers can inject cleanly.
"""
from __future__ import annotations

import logging
import re
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from services import secret_scanner
from services.atomic_io import SECRET_FILE_MODE, atomic_write_text
from services.youros_paths import youros_home

logger = logging.getLogger(__name__)

_MAX_READ_BYTES = 256 * 1024
_TRUNCATION_SUFFIX = "...(truncated)"

_SECRET_EXACT_NAMES: frozenset[str] = frozenset({"auth.json", ".env"})
_SECRET_SUFFIXES: frozenset[str] = frozenset({".key", ".pem", ".crt", ".p12", ".pfx", ".env"})
_SECRET_SUBSTRINGS: tuple[str, ...] = ("credentials", "token", "secret", "oauth")

_CACHE_LOCK = threading.Lock()
_PROMPT_CACHE: dict[tuple[str, tuple[tuple[str, int, int], ...], int], str] = {}
_PROMPT_CACHE_MAX_ENTRIES = 16


def rules_dir(data_dir: Optional[Path] = None) -> Path:
    """Return the user rules directory for ``data_dir`` (default ``youros_home()``)."""
    base = Path(data_dir).expanduser() if data_dir is not None else youros_home()
    return base / "users" / "default" / "rules"


def _is_secret_filename(path: Path) -> bool:
    name = path.name.lower()
    if name in _SECRET_EXACT_NAMES:
        return True
    if name.startswith(".env.") or path.suffix.lower() in _SECRET_SUFFIXES:
        return True
    return any(marker in name for marker in _SECRET_SUBSTRINGS)


def _slugify(value: str) -> str:
    cleaned = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    cleaned = cleaned[:64].strip("-")
    return cleaned or "rule"


def _format_mtime_iso(mtime: float) -> str:
    return datetime.fromtimestamp(mtime, tz=timezone.utc).isoformat()


def _split_frontmatter(text: str) -> tuple[dict[str, str], str]:
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}, text
    end_idx: Optional[int] = None
    for idx in range(1, min(len(lines), 80)):
        if lines[idx].strip() == "---":
            end_idx = idx
            break
    if end_idx is None:
        return {}, text

    meta: dict[str, str] = {}
    for line in lines[1:end_idx]:
        if ":" not in line:
            continue
        key, _, val = line.partition(":")
        k = key.strip().lower()
        v = val.strip().strip('"').strip("'")
        if k and v:
            meta[k] = v
    body = "\n".join(lines[end_idx + 1 :]).lstrip("\n")
    return meta, body


def _extract_title_and_body(text: str, fallback: str) -> tuple[str, str]:
    meta, body = _split_frontmatter(text)
    title = meta.get("title") or meta.get("name") or ""
    lines = body.splitlines()

    if not title:
        for idx, line in enumerate(lines):
            stripped = line.strip()
            if stripped.startswith("#"):
                heading = stripped.lstrip("#").strip()
                if heading:
                    title = heading
                    remaining = lines[:idx] + lines[idx + 1 :]
                    body = "\n".join(remaining).lstrip("\n")
                    break
    else:
        for idx, line in enumerate(lines):
            stripped = line.strip()
            if not stripped:
                continue
            if stripped.startswith("#") and stripped.lstrip("#").strip() == title:
                remaining = lines[:idx] + lines[idx + 1 :]
                body = "\n".join(remaining).lstrip("\n")
            break

    return (title or fallback), body.strip()


def _read_utf8_safe(path: Path) -> Optional[str]:
    try:
        if path.is_symlink() or not path.is_file():
            return None
        raw = path.read_bytes()[:_MAX_READ_BYTES]
    except OSError:
        return None
    if b"\x00" in raw:
        return None
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return None


def save_rule(
    title: str,
    content: str,
    *,
    source: str = "imported",
    slug_hint: str = "",
    data_dir: Optional[Path] = None,
) -> tuple[Path, int]:
    """Save a rule or custom skill atomically with secret redaction and 0o600 mode."""
    source_label = " ".join(str(source or "imported").splitlines()).strip() or "imported"
    title_findings = secret_scanner.scan_text(title, source_name=source_label)
    body_findings = secret_scanner.scan_text(content, source_name=source_label)
    clean_title = secret_scanner.redact_secrets(title).strip() or "Imported Rule"
    clean_body = secret_scanner.redact_secrets(content).strip()
    redaction_count = len(title_findings) + len(body_findings)

    slug_source = slug_hint.strip() if slug_hint and slug_hint.strip() else clean_title
    slug = _slugify(slug_source)
    target_dir = rules_dir(data_dir)
    dest_path = target_dir / f"{slug}.md"

    if clean_body:
        rendered = f"# {clean_title}\n\n_Imported from {source_label}_\n\n{clean_body}\n"
    else:
        rendered = f"# {clean_title}\n\n_Imported from {source_label}_\n"

    atomic_write_text(dest_path, rendered, mode=SECRET_FILE_MODE)
    return dest_path, redaction_count


def _iter_rule_files(target_dir: Path) -> list[Path]:
    if not target_dir.is_dir() or target_dir.is_symlink():
        return []
    try:
        entries = sorted(target_dir.iterdir(), key=lambda p: p.name)
    except OSError:
        return []
    valid: list[Path] = []
    for entry in entries:
        if entry.is_symlink() or not entry.is_file():
            continue
        if _is_secret_filename(entry):
            continue
        if entry.suffix.lower() != ".md":
            continue
        valid.append(entry)
    return valid


def list_rules(data_dir: Optional[Path] = None) -> list[dict]:
    """Return sorted metadata dicts for all non-secret markdown rules on disk."""
    target_dir = rules_dir(data_dir)
    results: list[dict] = []
    for entry in _iter_rule_files(target_dir):
        text = _read_utf8_safe(entry)
        if text is None:
            continue
        try:
            st = entry.stat()
        except OSError:
            continue
        fallback_title = entry.stem.replace("_", " ").replace("-", " ").title()
        title, _body = _extract_title_and_body(text, fallback_title)
        results.append(
            {
                "id": entry.stem,
                "title": title,
                "path": str(entry),
                "size_bytes": st.st_size,
                "updated_at": _format_mtime_iso(st.st_mtime),
            }
        )
    return results


def _truncate_prompt_block(text: str, max_chars: int) -> str:
    if max_chars <= 0:
        return ""
    if len(text) <= max_chars:
        return text
    if max_chars <= len(_TRUNCATION_SUFFIX):
        return _TRUNCATION_SUFFIX[:max_chars]
    cutoff = max_chars - len(_TRUNCATION_SUFFIX)
    prefix = text[:cutoff].rstrip()
    return f"{prefix}{_TRUNCATION_SUFFIX}"


def build_rules_prompt_block(
    data_dir: Optional[Path] = None,
    *,
    max_chars: int = 12_000,
) -> str:
    """Assemble all saved user rules and custom skills into a bounded prompt block.

    Fails open and returns ``""`` when the rules folder is missing, empty, or unreadable.
    """
    try:
        target_dir = rules_dir(data_dir)
        files = _iter_rule_files(target_dir)
        if not files:
            return ""

        fingerprint_items: list[tuple[str, int, int]] = []
        for entry in files:
            try:
                st = entry.stat()
            except OSError:
                continue
            fingerprint_items.append((entry.name, st.st_mtime_ns, st.st_size))

        if not fingerprint_items:
            return ""

        cache_key = (str(target_dir.resolve()), tuple(fingerprint_items), max_chars)
        with _CACHE_LOCK:
            cached = _PROMPT_CACHE.get(cache_key)
        if cached is not None:
            return cached

        sections: list[str] = []
        for entry in files:
            text = _read_utf8_safe(entry)
            if not text or not text.strip():
                continue
            fallback_title = entry.stem.replace("_", " ").replace("-", " ").title()
            title, body = _extract_title_and_body(text, fallback_title)
            if not body:
                continue
            sections.append(f"### {title}\n{body}")

        if not sections:
            return ""

        header = (
            "User rules and custom skills "
            "(imported personal guardrails; follow these across every reply and plan):"
        )
        assembled = f"{header}\n\n" + "\n\n".join(sections)
        redacted = secret_scanner.redact_secrets(assembled)
        bounded = _truncate_prompt_block(redacted, max_chars)

        with _CACHE_LOCK:
            if len(_PROMPT_CACHE) >= _PROMPT_CACHE_MAX_ENTRIES:
                _PROMPT_CACHE.clear()
            _PROMPT_CACHE[cache_key] = bounded
        return bounded
    except Exception as exc:
        logger.warning("Failed to build user rules prompt block: %s", exc)
        return ""
