"""Safe, concurrency-controlled spec frontmatter and acceptance criteria mutations.

Provides deterministic parsing and update primitives for markdown spec files:
  - YAML frontmatter scalar reads and in-place upserts
  - Optimistic concurrency control via ``spec_revision``
  - Exact, evidence-backed acceptance criteria verification updates
  - Process-wide per-path ``threading.RLock`` combined with cross-process
    ``fcntl.flock`` advisory locks and atomic file writes
"""

from __future__ import annotations

import fcntl
import hashlib
import re
import threading
from pathlib import Path
from typing import Any, Callable, Optional, TextIO, Union

from services.atomic_io import atomic_write_text
from services.youros_paths import youros_home

_AC_HEADING_RE = re.compile(r"^\s{0,3}(#{2,})\s+acceptance\s+criteria\b", re.IGNORECASE)
_ANY_HEADING_RE = re.compile(r"^\s{0,3}(#{1,6})\s+")
_FENCE_RE = re.compile(r"^\s{0,3}(`{3,}|~{3,})")
_CHECKBOX_LINE_RE = re.compile(r"^(\s*[-*]\s*)\[([ xX])\](\s+)(.*)$")

_LOCKS_GUARD = threading.Lock()
_PATH_LOCKS: dict[str, threading.RLock] = {}
_ACTIVE_FLOCKS: dict[str, tuple[TextIO, int]] = {}


class SpecRevisionConflictError(ValueError):
    """Raised when a spec's on-disk revision does not match ``expected_revision``."""

    def __init__(
        self,
        spec_path: str,
        expected_revision: int,
        current_revision: int,
        criteria: Optional[list[dict[str, Any]]] = None,
    ) -> None:
        self.spec_path: str = str(spec_path)
        self.expected_revision: int = expected_revision
        self.current_revision: int = current_revision
        self.criteria: list[dict[str, Any]] = list(criteria) if criteria is not None else []
        super().__init__(
            f"Spec revision conflict for {self.spec_path}: "
            f"expected {self.expected_revision}, current {self.current_revision}"
        )


def _find_frontmatter_end(lines: list[str]) -> Optional[int]:
    """Return the line index of the closing ``---`` delimiter, or None."""
    if not lines or lines[0].strip() != "---":
        return None
    for idx in range(1, len(lines)):
        if lines[idx].strip() == "---":
            return idx
    return None


def _strip_matching_quotes(raw: str) -> str:
    """Strip a matching pair of single or double quotes around a scalar value."""
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in ("'", '"'):
        return raw[1:-1]
    return raw


def read_frontmatter_value(content: str, key: str) -> str:
    """Read a top-level scalar YAML frontmatter key, stripping optional quotes."""
    if not content or not key:
        return ""
    lines = content.split("\n")
    end_idx = _find_frontmatter_end(lines)
    if end_idx is None:
        return ""
    key_pattern = re.compile(rf"^{re.escape(key)}\s*:(.*)$")
    for line in lines[1:end_idx]:
        match = key_pattern.match(line.rstrip("\r"))
        if match:
            return _strip_matching_quotes(match.group(1).strip())
    return ""


def upsert_frontmatter_key(content: str, key: str, value: str) -> str:
    """Insert or overwrite a top-level scalar key in YAML frontmatter.

    If valid frontmatter (``---`` ... ``---``) exists, overwrites ``key: ...``
    in place if present or inserts ``key: value`` right before the closing
    ``---`` if absent. If no frontmatter exists, prepends a clean
    ``---\\nkey: value\\n---\\n\\n`` block.
    """
    formatted = f"{key}: {value}"
    lines = content.split("\n")
    end_idx = _find_frontmatter_end(lines)
    if end_idx is None:
        body = content.lstrip("\n")
        return f"---\n{formatted}\n---\n\n{body}"

    key_pattern = re.compile(rf"^{re.escape(key)}\s*:")
    updated_fm: list[str] = []
    replaced = False
    for line in lines[1:end_idx]:
        if key_pattern.match(line.rstrip("\r")):
            if not replaced:
                updated_fm.append(formatted)
                replaced = True
            # Drop any duplicate entries for the same top-level key.
        else:
            updated_fm.append(line)

    if not replaced:
        updated_fm.append(formatted)

    return "\n".join([lines[0], *updated_fm, *lines[end_idx:]])


def read_spec_revision(content: str) -> int:
    """Read ``spec_revision`` from frontmatter as int, defaulting to 1."""
    raw = read_frontmatter_value(content, "spec_revision")
    if not raw:
        return 1
    try:
        return int(raw)
    except ValueError:
        return 1


def normalize_criterion_text(text: str) -> str:
    """Normalize criterion text for exact comparison without substring matching.

    Strips outer whitespace, collapses internal whitespace runs to a single
    space, strips trailing sentence punctuation differences, and lowercases.
    """
    collapsed = re.sub(r"\s+", " ", (text or "").strip())
    stripped = re.sub(r"[\s.,;:!?]+$", "", collapsed)
    return stripped.lower()


def _criterion_text_hash(normalized_text: str) -> str:
    digest = hashlib.sha1(normalized_text.encode("utf-8")).hexdigest()[:8]
    return f"crit_{digest}"


def parse_acceptance_criteria(content: str) -> list[dict[str, Any]]:
    """Parse markdown checkbox bullets from a spec into deterministic records.

    Prefers bullets inside ``## Acceptance criteria`` / ``## Acceptance Criteria``
    when that section exists; otherwise parses all markdown task checkboxes in
    the file outside YAML frontmatter and fenced code blocks.
    """
    lines = content.split("\n")
    fm_end = _find_frontmatter_end(lines)
    body_start = (fm_end + 1) if fm_end is not None else 0

    # Track fenced code block lines so headings/checkboxes inside code blocks are skipped.
    in_fence = False
    fence_char = ""
    fence_len = 0
    code_lines: set[int] = set()
    for idx in range(body_start, len(lines)):
        raw_line = lines[idx].rstrip("\r")
        fence_match = _FENCE_RE.match(raw_line)
        if fence_match:
            marker = fence_match.group(1)
            if not in_fence:
                in_fence = True
                fence_char = marker[0]
                fence_len = len(marker)
            elif marker[0] == fence_char and len(marker) >= fence_len:
                in_fence = False
            code_lines.add(idx)
            continue
        if in_fence:
            code_lines.add(idx)

    scan_start = body_start
    scan_end = len(lines)
    ac_level: Optional[int] = None
    for idx in range(body_start, len(lines)):
        if idx in code_lines:
            continue
        ac_match = _AC_HEADING_RE.match(lines[idx].rstrip("\r"))
        if ac_match:
            ac_level = len(ac_match.group(1))
            scan_start = idx + 1
            break

    if ac_level is not None:
        for idx in range(scan_start, len(lines)):
            if idx in code_lines:
                continue
            heading_match = _ANY_HEADING_RE.match(lines[idx].rstrip("\r"))
            if heading_match and len(heading_match.group(1)) <= ac_level:
                scan_end = idx
                break

    criteria: list[dict[str, Any]] = []
    for idx in range(scan_start, scan_end):
        if idx in code_lines:
            continue
        line = lines[idx].rstrip("\r")
        cb_match = _CHECKBOX_LINE_RE.match(line)
        if not cb_match:
            continue
        text = cb_match.group(4).strip()
        if not text:
            continue
        normalized = normalize_criterion_text(text)
        criteria.append(
            {
                "criterion_id": f"ac_{len(criteria) + 1}",
                "text_hash": _criterion_text_hash(normalized),
                "text": text,
                "normalized_text": normalized,
                "checked": cb_match.group(2).lower() == "x",
                "line_index": idx,
            }
        )

    return criteria


def _check_checkbox_line(line: str) -> str:
    """Turn an unchecked markdown checkbox line into ``[x]`` preserving layout."""
    trailing_cr = "\r" if line.endswith("\r") else ""
    stripped = line[:-1] if trailing_cr else line
    updated = _CHECKBOX_LINE_RE.sub(r"\1[x]\3\4", stripped, count=1)
    return updated + trailing_cr


def apply_criteria_updates(
    content: str, criteria_results: list[dict[str, Any]]
) -> tuple[str, list[dict[str, Any]], list[dict[str, Any]]]:
    """Apply verified acceptance criteria checkoffs without bulk or fuzzy matching.

    Returns ``(updated_content, applied, rejected)``.
    """
    criteria = parse_acceptance_criteria(content)
    by_id: dict[str, dict[str, Any]] = {c["criterion_id"]: c for c in criteria}
    by_hash: dict[str, list[dict[str, Any]]] = {}
    by_norm: dict[str, list[dict[str, Any]]] = {}
    for c in criteria:
        by_hash.setdefault(c["text_hash"], []).append(c)
        by_norm.setdefault(c["normalized_text"], []).append(c)

    lines = content.split("\n")
    checked_lines: set[int] = {c["line_index"] for c in criteria if c["checked"]}

    applied: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []

    for item in criteria_results:
        if not isinstance(item, dict):
            rejected.append(
                {"criterion_id": None, "exact_text": None, "reason": "invalid_entry"}
            )
            continue

        raw_cid = item.get("criterion_id")
        criterion_id = raw_cid.strip() if isinstance(raw_cid, str) and raw_cid.strip() else None
        raw_text = item.get("exact_text")
        exact_text = raw_text.strip() if isinstance(raw_text, str) and raw_text.strip() else None

        if item.get("check_all"):
            rejected.append(
                {
                    "criterion_id": criterion_id,
                    "exact_text": exact_text,
                    "reason": "check_all_not_supported",
                }
            )
            continue

        passed = item.get("passed")
        if passed is not True:
            rejected.append(
                {
                    "criterion_id": criterion_id,
                    "exact_text": exact_text,
                    "reason": "not_passed",
                }
            )
            continue

        raw_evidence = item.get("evidence")
        evidence = raw_evidence.strip() if isinstance(raw_evidence, str) else ""
        if not evidence:
            rejected.append(
                {
                    "criterion_id": criterion_id,
                    "exact_text": exact_text,
                    "reason": "missing_evidence",
                }
            )
            continue

        target: Optional[dict[str, Any]] = None
        reject_reason: Optional[str] = None

        if criterion_id is not None:
            if criterion_id in by_id:
                target = by_id[criterion_id]
            else:
                hash_matches = by_hash.get(criterion_id, [])
                if len(hash_matches) == 1:
                    target = hash_matches[0]
                elif len(hash_matches) > 1:
                    reject_reason = "ambiguous_criterion"
                else:
                    reject_reason = "criterion_not_found"
        elif exact_text is not None:
            norm = normalize_criterion_text(exact_text)
            text_matches = by_norm.get(norm, [])
            if len(text_matches) == 1:
                target = text_matches[0]
            elif len(text_matches) > 1:
                reject_reason = "ambiguous_criterion"
            else:
                reject_reason = "criterion_not_found"
        else:
            reject_reason = "missing_identifier"

        if target is None:
            rejected.append(
                {
                    "criterion_id": criterion_id,
                    "exact_text": exact_text,
                    "reason": reject_reason or "criterion_not_found",
                }
            )
            continue

        line_idx = target["line_index"]
        if line_idx in checked_lines:
            applied.append(
                {
                    "criterion_id": target["criterion_id"],
                    "text_hash": target["text_hash"],
                    "text": target["text"],
                    "evidence": evidence,
                    "already_checked": True,
                }
            )
            continue

        lines[line_idx] = _check_checkbox_line(lines[line_idx])
        checked_lines.add(line_idx)
        applied.append(
            {
                "criterion_id": target["criterion_id"],
                "text_hash": target["text_hash"],
                "text": target["text"],
                "evidence": evidence,
                "already_checked": False,
            }
        )

    return "\n".join(lines), applied, rejected


def _get_path_lock(resolved_key: str) -> threading.RLock:
    with _LOCKS_GUARD:
        lock = _PATH_LOCKS.get(resolved_key)
        if lock is None:
            lock = threading.RLock()
            _PATH_LOCKS[resolved_key] = lock
        return lock


def mutate_spec_locked(
    spec_path: Union[str, Path],
    mutator: Callable[[str, int], tuple[str, Any]],
    *,
    expected_revision: Optional[int] = None,
    bump_revision: bool = True,
    locks_dir: Optional[Path] = None,
) -> tuple[str, int, Any]:
    """Mutate a spec file under both an in-process RLock and cross-process flock.

    Reads the latest file content inside the lock, validates ``expected_revision``
    if supplied, runs ``mutator(text, current_revision)``, optionally bumps
    ``spec_revision`` when content changed, and writes via ``atomic_write_text``.
    """
    spec_path_obj = Path(spec_path)
    resolved = spec_path_obj.resolve()
    resolved_key = str(resolved)

    lock_root = Path(locks_dir) if locks_dir is not None else (youros_home() / "locks" / "specs")
    lock_root.mkdir(parents=True, exist_ok=True)
    lock_digest = hashlib.sha1(resolved_key.encode("utf-8")).hexdigest()
    lock_file_path = lock_root / f"{lock_digest}.lock"

    thread_lock = _get_path_lock(resolved_key)
    with thread_lock:
        active = _ACTIVE_FLOCKS.get(resolved_key)
        if active is not None:
            lock_fh, depth = active
            _ACTIVE_FLOCKS[resolved_key] = (lock_fh, depth + 1)
        else:
            lock_fh = lock_file_path.open("a+", encoding="utf-8")
            try:
                fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX)
            except Exception:
                lock_fh.close()
                raise
            _ACTIVE_FLOCKS[resolved_key] = (lock_fh, 1)

        try:
            text = resolved.read_text(encoding="utf-8")
            current_revision = read_spec_revision(text)
            if expected_revision is not None and expected_revision != current_revision:
                raise SpecRevisionConflictError(
                    spec_path=str(spec_path),
                    expected_revision=expected_revision,
                    current_revision=current_revision,
                    criteria=parse_acceptance_criteria(text),
                )

            new_text, result = mutator(text, current_revision)
            modified = new_text != text
            if bump_revision and modified:
                new_rev = current_revision + 1
                new_text = upsert_frontmatter_key(new_text, "spec_revision", str(new_rev))
            else:
                new_rev = current_revision

            if modified:
                atomic_write_text(resolved, new_text)

            return new_text, new_rev, result
        finally:
            active_fh, depth = _ACTIVE_FLOCKS[resolved_key]
            if depth > 1:
                _ACTIVE_FLOCKS[resolved_key] = (active_fh, depth - 1)
            else:
                _ACTIVE_FLOCKS.pop(resolved_key, None)
                try:
                    fcntl.flock(active_fh.fileno(), fcntl.LOCK_UN)
                finally:
                    active_fh.close()


def edit_spec_text(
    spec_path: Union[str, Path],
    edit: Callable[[str], str],
    *,
    expected_revision: Optional[int] = None,
    bump_revision: bool = True,
) -> tuple[str, int]:
    """Rewrite a spec under the per-spec lock and return ``(text, revision)``.

    Every in-app writer goes through here so it cannot overwrite a report or
    scanner update that landed between its read and its write. ``edit``
    receives the current file text and returns the new text; raising inside it
    leaves the file untouched.

    Pass ``bump_revision=False`` for engine bookkeeping (linked task IDs,
    release notes) that leaves the content an external session was handed
    unchanged. Files without frontmatter are never given a block just to hold
    a revision.
    """

    def _mutate(text: str, revision: int) -> tuple[str, int]:
        updated = edit(text)
        if (
            not bump_revision
            or updated == text
            or _find_frontmatter_end(updated.split("\n")) is None
        ):
            return updated, revision
        return upsert_frontmatter_key(updated, "spec_revision", str(revision + 1)), revision + 1

    new_text, _, new_revision = mutate_spec_locked(
        spec_path, _mutate, expected_revision=expected_revision, bump_revision=False
    )
    return new_text, new_revision
