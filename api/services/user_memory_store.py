"""Per-user MEMORY.md store.

Provides read/write access to ~/.youros/users/default/MEMORY.md.
The file is plain markdown with two optional top-level sections::

    # Preferences
    - Use plain language. No jargon.

    # Facts
    - I'm a product manager, not an engineer.

Each bullet may have an HTML comment with a UTC timestamp for provenance:
    - Some preference <!-- added 2026-05-17T01:23Z -->

Writes use a file lock for process-level safety on concurrent tab writes.
Reads use an mtime-based cache so disk is not hit on every chat turn.
"""

from __future__ import annotations

import logging
import re
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from services.atomic_io import exclusive_file_lock
from services.youros_paths import youros_home

_log = logging.getLogger(__name__)

_MEMORY_PATH = youros_home() / "users" / "default" / "MEMORY.md"
_TOPIC_DIR = youros_home() / "users" / "default" / "memory"
_WARN_SIZE_BYTES = 50 * 1024   # 50 KB
_OVERFLOW_KB = 30              # F5: soft threshold (kilobytes)
_OVERFLOW_LINES = 150          # F5: soft threshold (line count)
_HARD_CAP_BYTES = 200 * 1024   # F5: hard cap — total across index + topics

# Module-level mtime cache. Protected by a threading.Lock because uvicorn
# may service multiple concurrent requests in a single process.
_cache_lock = threading.Lock()
_cached_mtime: float = -1.0
_cached_content: str = ""

# Single-slot undo: the file content immediately before the last remove_bullet call.
_undo_snapshot: str | None = None


# ── public API ────────────────────────────────────────────────────────────────


def read() -> str:
    """Return the full contents of the user memory file.

    Returns an empty string when the file does not exist (silent, no log spam).
    Cache is invalidated on mtime change.
    """
    global _cached_mtime, _cached_content
    path = _memory_path()
    with _cache_lock:
        try:
            mtime = path.stat().st_mtime
        except FileNotFoundError:
            _cached_mtime = -1.0
            _cached_content = ""
            return ""
        if mtime == _cached_mtime:
            return _cached_content
        try:
            content = path.read_text(encoding="utf-8")
        except OSError:
            return ""
        _cached_mtime = mtime
        _cached_content = content
        return content


def append_bullet(section: str, text: str, *, deduplicate: bool = True) -> bool:
    """Append a bullet under *section* (e.g. "Preferences" or "Facts").

    Creates the file and directory structure on first write. Uses a
    file lock for an exclusive write. Appends an HTML comment with UTC timestamp.
    When *deduplicate* is True (default), skips writing and returns False if a
    case-insensitive or semantically equivalent bullet already exists.
    Logs a warning when the file exceeds the 50 KB soft threshold.

    Returns True when a new bullet was written, False when skipped as duplicate.
    """
    clean_text = " ".join((text or "").split())
    if not clean_text:
        return False

    path = _memory_path()
    path.parent.mkdir(parents=True, exist_ok=True)

    ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%MZ")
    bullet = f"- {clean_text} <!-- added {ts} -->"
    heading = f"# {section}"

    # Open in append+read mode so the file is created if absent.
    with _write_lock(path), open(path, "a+", encoding="utf-8") as fh:
        fh.seek(0)
        content = fh.read()
        if deduplicate and find_duplicate_bullet(clean_text, content) is not None:
            return False
        content = _ensure_section(content, section)
        content = _insert_bullet(content, heading, bullet)
        fh.seek(0)
        fh.truncate()
        fh.write(content)

    with _cache_lock:
        _reset_cache()

    size = path.stat().st_size
    if size >= _WARN_SIZE_BYTES:
        _log.warning(
            "user MEMORY.md is %d bytes (>= 50 KB). "
            "Consider editing it in Settings to trim old entries.",
            size,
        )
    return True


def find_duplicate_bullet(text: str, content: Optional[str] = None) -> Optional[str]:
    """Return the existing bare bullet text if *text* duplicates a saved bullet.

    Checks exact normalized equality first, then same-polarity semantic overlap
    so repeated preferences phrased slightly differently are not saved twice
    while opposite-polarity or contradictory bullets remain allowed.
    """
    candidate = _strip_bullet_body(text)
    if not candidate:
        return None
    haystack = read() if content is None else content
    for raw_bullet in _extract_bullets(haystack):
        existing = _strip_bullet_body(raw_bullet)
        if existing and _is_duplicate_bullet(candidate, existing):
            return existing
    return None


def remove_bullet(query: str) -> "str | list[str] | None":
    """Find and remove a bullet matching *query* from the memory file.

    Matches by exact/substring check, semantic equivalence, and meaningful
    keyword overlap (ignoring common stopwords). Returns:
      - The removed bullet text (str) on a single match.
      - A list of candidate bullet texts (list[str]) on multiple matches.
      - None if no bullet matches.

    On single-match removal, saves a snapshot of the pre-removal content
    into ``_undo_snapshot`` so ``restore_undo()`` can reverse it.
    """
    global _undo_snapshot

    path = _memory_path()
    if not path.exists():
        return None

    with _write_lock(path), open(path, "r+", encoding="utf-8") as fh:
        content = fh.read()
        bullets = _extract_bullets(content)
        matches = _match_bullets_for_removal(query, bullets)

        if not matches:
            return None
        if len(matches) > 1:
            return [_strip_provenance(b) for b in matches]

        # Single match: remove it and save undo snapshot.
        _undo_snapshot = content
        new_content = _remove_line_containing(content, matches[0])
        fh.seek(0)
        fh.truncate()
        fh.write(new_content)

    with _cache_lock:
        _reset_cache()

    return _strip_provenance(matches[0])


def remove_bullet_at(
    bullet_text: str,
    line_index: Optional[int] = None,
) -> tuple[bool, str, str]:
    """Remove exactly one matching bullet line from the memory file.

    Matches by ``line_index`` when provided and that line is a bullet with
    matching text; otherwise removes the first exact bullet match. Never
    deletes multiple identical bullets in one call.

    Returns ``(removed_ok, removed_text, section_name)``.
    """
    global _undo_snapshot

    needle_clean = _strip_provenance((bullet_text or "").strip())
    needle = needle_clean[2:].strip() if needle_clean.startswith("- ") else needle_clean
    if not needle:
        return (False, "", "")

    path = _memory_path()
    if not path.exists():
        return (False, "", "")

    removed_text = ""
    section_name = ""

    with _write_lock(path), open(path, "r+", encoding="utf-8") as fh:
        content = fh.read()
        lines = content.splitlines(keepends=True)

        sections: list[str] = []
        current_section = ""
        for line in lines:
            stripped = line.lstrip()
            if stripped.startswith("#"):
                current_section = stripped.lstrip("#").strip()
            sections.append(current_section)

        def _bullet_bare_text(raw_line: str) -> Optional[str]:
            s = raw_line.lstrip()
            if not s.startswith("- "):
                return None
            cleaned = _strip_provenance(s)
            if not cleaned.startswith("- "):
                return None
            return cleaned[2:].strip()

        match_idx: Optional[int] = None
        if line_index is not None and 0 <= line_index < len(lines):
            cand = _bullet_bare_text(lines[line_index])
            if cand is not None and cand == needle:
                match_idx = line_index

        if match_idx is None:
            for idx, line in enumerate(lines):
                cand = _bullet_bare_text(line)
                if cand is not None and cand == needle:
                    match_idx = idx
                    break

        if match_idx is None:
            return (False, "", "")

        _undo_snapshot = content
        removed_text = _bullet_bare_text(lines[match_idx]) or needle
        section_name = sections[match_idx]
        new_content = "".join(lines[:match_idx] + lines[match_idx + 1 :])
        fh.seek(0)
        fh.truncate()
        fh.write(new_content)

    with _cache_lock:
        _reset_cache()

    return (True, removed_text, section_name)


def restore_undo() -> bool:
    """Restore the file to the snapshot saved by the last ``remove_bullet`` call.

    Returns True on success, False if no snapshot exists.
    """
    global _undo_snapshot
    if _undo_snapshot is None:
        return False

    snapshot = _undo_snapshot
    _undo_snapshot = None
    replace_all(snapshot)
    return True


def compute_overflow_status() -> dict:
    """Return overflow + hard-cap status for the memory store.

    Returns a dict::

        {
            "overflowed": bool,   # True if index exceeds 30KB or 150 lines
            "reason": str,        # "kb" | "lines" | ""
            "kb": float,          # current index size in KB
            "lines": int,         # current index line count
            "total_kb": float,    # index + all topic files combined
            "hard_cap": bool,     # True if total > 200KB
        }
    """
    path = _memory_path()
    if not path.exists():
        return {"overflowed": False, "reason": "", "kb": 0.0, "lines": 0,
                "total_kb": 0.0, "hard_cap": False}

    size_bytes = path.stat().st_size
    kb = size_bytes / 1024
    content = path.read_text(encoding="utf-8")
    lines = len(content.splitlines())

    total_bytes = size_bytes
    topic_dir = _TOPIC_DIR
    if topic_dir.exists():
        for tf in topic_dir.glob("*.md"):
            total_bytes += tf.stat().st_size
    total_kb = total_bytes / 1024

    hard_cap = total_bytes > _HARD_CAP_BYTES

    if kb > _OVERFLOW_KB:
        return {"overflowed": True, "reason": "kb", "kb": kb, "lines": lines,
                "total_kb": total_kb, "hard_cap": hard_cap}
    if lines > _OVERFLOW_LINES:
        return {"overflowed": True, "reason": "lines", "kb": kb, "lines": lines,
                "total_kb": total_kb, "hard_cap": hard_cap}
    return {"overflowed": False, "reason": "", "kb": kb, "lines": lines,
            "total_kb": total_kb, "hard_cap": hard_cap}


def split_into_topic(bullet_text: str, topic_name: str) -> bool:
    """Move a bullet from the index into a topic file.

    Creates the topic file (and ``memory/`` subdirectory) if absent.
    Replaces the bullet in the index with a ``[topic](memory/<topic>.md)``
    link if no link for that topic already exists.
    Saves an undo snapshot so ``restore_undo()`` can reverse the operation.

    Returns True on success, False if the bullet was not found.
    """
    global _undo_snapshot

    path = _memory_path()
    if not path.exists():
        return False

    with _write_lock(path), open(path, "r+", encoding="utf-8") as fh:
        content = fh.read()
        bullets = _extract_bullets(content)
        q_lower = bullet_text.lower()
        matches = [b for b in bullets if _fuzzy_match(q_lower, b.lower())]
        if not matches:
            return False

        target = matches[0]
        _undo_snapshot = content

        # Remove the matched bullet from the index.
        new_content = _remove_line_containing(content, target)

        # Append topic link to index if not already present.
        link = f"[{topic_name}](memory/{topic_name}.md)"
        if link not in new_content:
            if not new_content.endswith("\n"):
                new_content += "\n"
            new_content += f"\n{link}\n"

        fh.seek(0)
        fh.truncate()
        fh.write(new_content)

    # Write bullet to topic file (create if absent).
    topic_dir = _TOPIC_DIR
    topic_dir.mkdir(parents=True, exist_ok=True)
    topic_file = topic_dir / f"{topic_name}.md"

    bullet_clean = _strip_provenance(target)
    heading = f"# {topic_name}"
    if topic_file.exists():
        existing = topic_file.read_text(encoding="utf-8")
        if heading not in existing:
            existing = f"{heading}\n{existing}"
        existing = _insert_bullet(existing, heading, bullet_clean)
        topic_file.write_text(existing, encoding="utf-8")
    else:
        topic_file.write_text(f"{heading}\n{bullet_clean}\n", encoding="utf-8")

    with _cache_lock:
        _reset_cache()

    return True


def read_for_context(context_keywords: "list[str]") -> str:
    """Return memory content appropriate for system-prompt injection.

    When the index is under the overflow threshold:
      - Returns full index content (same as ``read()``).

    When the index is over the threshold AND topic files exist:
      - Always returns the full index.
      - Additionally loads topic files whose filenames match any keyword
        in *context_keywords* (plain substring match, case-insensitive).

    This keeps injection fast and cache-friendly — only relevant topic
    files are included in the system prompt.
    """
    status = compute_overflow_status()
    index_content = read()

    topic_dir = _TOPIC_DIR
    topic_files = list(topic_dir.glob("*.md")) if topic_dir.exists() else []

    if not status["overflowed"] or not topic_files:
        return index_content

    # Overflow mode: index + keyword-matched topic files.
    parts = [index_content] if index_content.strip() else []
    kw_lower = [k.lower() for k in context_keywords]
    for tf in sorted(topic_files):
        topic_name = tf.stem.lower()
        if any(kw in topic_name or topic_name in kw for kw in kw_lower):
            try:
                tc = tf.read_text(encoding="utf-8").strip()
                if tc:
                    parts.append(tc)
            except OSError:
                pass

    return "\n\n".join(parts)


def replace_all(text: str) -> None:
    """Replace the entire memory file with *text*.

    Creates parent directories if they do not exist. Uses a file lock.
    """
    path = _memory_path()
    path.parent.mkdir(parents=True, exist_ok=True)

    with _write_lock(path), open(path, "w", encoding="utf-8") as fh:
        fh.write(text)

    with _cache_lock:
        _reset_cache()


# ── private helpers ───────────────────────────────────────────────────────────


def _write_lock(path: Path):
    """Lock beside the memory file: Windows blocks readers of a locked file."""
    return exclusive_file_lock(path.with_name(f".{path.name}.lock"))


def _extract_bullets(content: str) -> list[str]:
    """Return all bullet lines (starting with '- ') from *content*."""
    return [line.strip() for line in content.splitlines() if line.lstrip().startswith("- ")]


_NEGATION_TOKENS: frozenset[str] = frozenset({
    "never", "no", "not", "dont", "cannot", "cant", "wont", "shouldnt",
    "avoid", "hate", "dislike", "detest", "loathe", "stop", "quit",
    "without", "skip",
})

_SEMANTIC_STOPWORDS: frozenset[str] = frozenset({
    "i", "we", "you", "me", "my", "our", "your", "the", "a", "an",
    "to", "of", "in", "on", "at", "for", "with", "by", "as", "is",
    "are", "am", "be", "im", "were", "that", "this", "it", "id",
    "prefer", "rather", "always", "please", "from", "now", "make",
    "sure", "remember", "remembering", "note", "use", "using", "keep",
    "ever", "do", "does", "did", "just", "really", "strongly",
    "absolutely", "usually", "generally", "typically", "mostly",
    "currently", "going", "forward", "rule", "and", "or", "stand",
    "about", "preference", "memory", "fact", "what", "said", "anymore",
}) | _NEGATION_TOKENS

_QUERY_STOPWORDS: frozenset[str] = frozenset({
    "the", "and", "for", "that", "this", "with", "from", "about",
    "into", "your", "our", "use", "using", "prefer", "like", "hate",
    "dislike", "always", "never", "remember", "remembering", "forget",
    "preference", "preferences", "memory", "memories", "rule", "rules",
    "fact", "facts", "saved", "please", "just", "really",
    "also", "have", "been", "was", "were", "are", "said", "what",
    "anymore", "old", "dont", "not",
})

_SHORT_STOPWORDS: frozenset[str] = frozenset({
    "a", "an", "am", "as", "at", "be", "by", "do", "he", "if",
    "in", "is", "it", "me", "my", "no", "of", "on", "or", "so",
    "to", "up", "us", "we", "i",
})


def _strip_bullet_body(bullet: str) -> str:
    """Strip provenance comments and leading '- ' from a bullet string."""
    cleaned = _strip_provenance((bullet or "").strip())
    if cleaned.startswith("- "):
        cleaned = cleaned[2:].strip()
    return cleaned


def _normalize_exact_key(text: str) -> str:
    """Normalize text for exact case/punctuation-insensitive comparison."""
    lowered = text.lower().replace("'", "").replace("\u2019", "")
    collapsed = re.sub(r"[^a-z0-9]+", " ", lowered).strip()
    return collapsed


def _stem_token(token: str) -> str:
    """Apply lightweight plural normalization so 'em-dash' matches 'em-dashes'."""
    if len(token) < 4:
        return token
    if token.endswith("ies") and len(token) >= 5:
        return token[:-3] + "y"
    if re.search(r"(?:sh|ch|x|s|z)es$", token) and len(token) >= 5:
        return token[:-2]
    if token.endswith("s") and not token.endswith(("ss", "us", "is")):
        return token[:-1]
    return token


def _semantic_signature(text: str) -> tuple[str, frozenset[str]]:
    """Return (polarity, content_tokens) for semantic deduplication."""
    key = _normalize_exact_key(text)
    raw_tokens = key.split()
    polarity = "negative" if any(tok in _NEGATION_TOKENS for tok in raw_tokens) else "positive"
    content_tokens = frozenset(
        _stem_token(tok)
        for tok in raw_tokens
        if tok not in _SEMANTIC_STOPWORDS
    )
    return polarity, content_tokens


def _is_duplicate_bullet(candidate: str, existing: str) -> bool:
    """Return True when *candidate* duplicates *existing* without losing nuance."""
    cand_key = _normalize_exact_key(candidate)
    exist_key = _normalize_exact_key(existing)
    if not cand_key or not exist_key:
        return False
    if cand_key == exist_key:
        return True

    cand_pol, cand_toks = _semantic_signature(candidate)
    exist_pol, exist_toks = _semantic_signature(existing)
    if cand_pol != exist_pol:
        return False
    if not cand_toks or not exist_toks:
        return False
    if cand_toks == exist_toks:
        return True
    if len(cand_toks) >= 2 and len(exist_toks) >= 2:
        overlap = len(cand_toks & exist_toks) / len(cand_toks | exist_toks)
        return overlap >= 0.8
    return False


def _meaningful_tokens(norm_text: str) -> list[str]:
    """Return stemmed non-stopword tokens for removal precision checks."""
    return [
        _stem_token(w)
        for w in norm_text.split()
        if len(w) >= 2 and w not in _QUERY_STOPWORDS and w not in _SHORT_STOPWORDS
    ]


def _contains_whole_phrase(phrase: str, haystack: str) -> bool:
    """Return True if *phrase* appears as whole words inside *haystack*."""
    return re.search(rf"\b{re.escape(phrase)}\b", haystack) is not None


def _is_specific_value_match(keyword: str, raw_bullet_body: str) -> bool:
    """Return True when *keyword* matches a proper noun or fact value in *raw_bullet_body*."""
    words = re.findall(r"[A-Za-z0-9][A-Za-z0-9'\-]*", raw_bullet_body)
    for idx, word in enumerate(words):
        if idx > 0 and word[0].isupper():
            for part in re.findall(r"[a-z0-9]+", word.lower()):
                if _stem_token(part) == keyword:
                    return True
    m = re.search(
        r"\b(?:is|are)\s+([A-Za-z0-9][A-Za-z0-9'\-]*)\s*[.!?]?$",
        raw_bullet_body,
        re.IGNORECASE,
    )
    if m:
        val = _stem_token(re.sub(r"[^a-z0-9]+", "", m.group(1).lower()))
        if val == keyword:
            return True
    return False


def _match_bullets_for_removal(query: str, bullets: list[str]) -> list[str]:
    """Select matching bullets for remove_bullet with stopword-aware precision.

    Requires strong token overlap so a single generic shared word (such as
    "sidebar" against "Always keep the sidebar open on my Mac") never deletes
    an unrelated saved memory, while preserving short explicit lookups like
    "Arc" against "My default browser is Arc" or "plain" against short bullets.
    """
    q_norm = _normalize_exact_key(query)
    if not q_norm:
        return []

    entries = [
        (b, _strip_bullet_body(b), _normalize_exact_key(_strip_bullet_body(b)))
        for b in bullets
    ]

    # 1. Exact normalized match.
    exact = [b for b, _raw, norm in entries if norm == q_norm]
    if exact:
        return exact

    # 2. Semantic duplicate match (e.g. "I hate em-dashes" matches "Never use em-dashes").
    semantic = [b for b, raw, _norm in entries if _is_duplicate_bullet(query, raw)]
    if semantic:
        return semantic

    q_tokens = _meaningful_tokens(q_norm)
    q_set = set(q_tokens)
    if not q_set:
        return []

    # 3. Multi-keyword whole-phrase match on normalized text.
    if len(q_set) >= 2:
        phrase_matches = [
            b for b, _raw, norm in entries
            if _contains_whole_phrase(q_norm, norm)
        ]
        if phrase_matches:
            return phrase_matches

    # 4. Meaningful keyword overlap using exact stemmed token sets (never raw substrings).
    scored: list[tuple[str, str, set[str], set[str]]] = []
    for b, raw, norm in entries:
        b_set = set(_meaningful_tokens(norm))
        shared = q_set & b_set
        if shared:
            scored.append((b, raw, b_set, shared))

    if not scored:
        return []

    if len(q_set) == 1:
        kw = next(iter(q_set))
        return [
            b for b, raw, b_set, _shared in scored
            if len(b_set) <= 2 or _is_specific_value_match(kw, raw)
        ]

    # Multi-keyword query: prefer bullets containing every meaningful query keyword.
    all_kw_matches = [
        b for b, _raw, _b_set, shared in scored
        if len(shared) == len(q_set)
    ]
    if all_kw_matches:
        return all_kw_matches

    # Partial overlap requires at least 2 meaningful shared tokens,
    # >= 60% of query tokens, and >= 50% of bullet tokens so noisy
    # multi-word phrases never delete loosely related memories.
    return [
        b for b, _raw, b_set, shared in scored
        if len(shared) >= 2
        and (len(shared) / len(q_set)) >= 0.6
        and (len(shared) / len(b_set)) >= 0.5
    ]


def _fuzzy_match(query: str, bullet_lower: str) -> bool:
    """Return True if *query* overlaps *bullet_lower* by substring or keyword."""
    if query in bullet_lower:
        return True
    # Keyword overlap: any query word >= 3 chars that appears in the bullet
    keywords = [w for w in query.split() if len(w) >= 3]
    return any(kw in bullet_lower for kw in keywords)


def _strip_provenance(bullet: str) -> str:
    """Remove the '<!-- added ... -->' comment from a bullet line."""
    return re.sub(r"\s*<!--.*?-->", "", bullet).strip()


def _remove_line_containing(content: str, bullet: str) -> str:
    """Return *content* with the line containing *bullet* removed."""
    bullet_text = _strip_provenance(bullet)
    lines = content.splitlines(keepends=True)
    result = []
    for line in lines:
        stripped = _strip_provenance(line.rstrip())
        if stripped == bullet_text:
            continue
        result.append(line)
    return "".join(result)


def _memory_path() -> Path:
    return _MEMORY_PATH


def _reset_cache() -> None:
    """Reset mtime cache. Caller must hold _cache_lock."""
    global _cached_mtime, _cached_content
    _cached_mtime = -1.0
    _cached_content = ""


def _ensure_section(content: str, section: str) -> str:
    """Return *content* guaranteed to contain a *# section* heading."""
    heading = f"# {section}"
    if heading in content:
        return content
    if content and not content.endswith("\n"):
        content += "\n"
    content += f"\n{heading}\n"
    return content


def _insert_bullet(content: str, heading: str, bullet: str) -> str:
    """Insert *bullet* on the line immediately after *heading*."""
    lines = content.splitlines(keepends=True)
    result: list[str] = []
    inserted = False
    for line in lines:
        result.append(line)
        if not inserted and line.rstrip() == heading:
            result.append(bullet + "\n")
            inserted = True
    if not inserted:
        result.append(f"\n{heading}\n{bullet}\n")
    return "".join(result)
