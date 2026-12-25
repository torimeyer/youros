"""Safe, read-only, active-repo-scoped codebase context builder for chat models.

Supplies Gemini and Codex chat turns with real repository structure and
line-numbered source excerpts from the active repository without loosening
their strict no-tool sandboxes. Every candidate path is validated against a
strict secret and directory blocklist, checked against symlink escapes, and
redacted through ``services.secret_scanner.redact_secrets``.
"""
from __future__ import annotations

import os
import re
import subprocess
import time
from pathlib import Path
from typing import Optional

from services import secret_scanner


_BLOCKED_DIRS: frozenset[str] = frozenset(
    {
        ".git",
        ".ostk",
        "node_modules",
        ".venv",
        "venv",
        "dist",
        "build",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        ".ssh",
        ".aws",
        ".gnupg",
    }
)

_BLOCKED_EXACT_FILENAMES: frozenset[str] = frozenset(
    {
        "auth.json",
        "settings.json",
        ".npmrc",
        ".pypirc",
        ".netrc",
    }
)

_BLOCKED_SUFFIXES: tuple[str, ...] = (
    ".pem",
    ".key",
    ".crt",
    ".p12",
    ".pfx",
    ".jks",
    ".keystore",
)

_BLOCKED_SUBSTRINGS: tuple[str, ...] = (
    "secret",
    "credential",
    "token",
)

_BLOCKED_SEGMENT_PAIRS: frozenset[tuple[str, str]] = frozenset(
    {
        (".git", "config"),
        ("library", "messages"),
    }
)

_SOURCE_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".py",
        ".ts",
        ".tsx",
        ".js",
        ".jsx",
        ".md",
        ".json",
        ".toml",
        ".yaml",
        ".yml",
        ".css",
        ".html",
        ".sh",
        ".sql",
    }
)

_MAX_READABLE_BYTES = 512 * 1024

_STOPWORDS: frozenset[str] = frozenset(
    {
        "about",
        "add",
        "after",
        "all",
        "also",
        "and",
        "any",
        "are",
        "audit",
        "before",
        "build",
        "can",
        "change",
        "changes",
        "check",
        "code",
        "codebase",
        "could",
        "create",
        "current",
        "design",
        "does",
        "feature",
        "features",
        "file",
        "files",
        "fix",
        "for",
        "from",
        "get",
        "give",
        "has",
        "have",
        "help",
        "here",
        "how",
        "implement",
        "improve",
        "improvements",
        "inspect",
        "into",
        "its",
        "just",
        "like",
        "list",
        "look",
        "make",
        "more",
        "need",
        "new",
        "not",
        "now",
        "our",
        "out",
        "plan",
        "please",
        "project",
        "read",
        "real",
        "refactor",
        "repo",
        "repository",
        "review",
        "right",
        "see",
        "should",
        "show",
        "some",
        "tell",
        "that",
        "the",
        "their",
        "them",
        "then",
        "there",
        "these",
        "they",
        "this",
        "update",
        "upgrade",
        "use",
        "using",
        "want",
        "was",
        "were",
        "what",
        "when",
        "where",
        "which",
        "who",
        "why",
        "will",
        "with",
        "work",
        "working",
        "would",
        "write",
        "you",
        "your",
    }
)

_EXPLICIT_FILE_RE = re.compile(
    r"(?<![A-Za-z0-9_./-])"
    r"([A-Za-z0-9_./-]+\.(?:py|tsx|ts|jsx|js|md|json|yaml|yml|toml|css|html|sh|sql))"
    r"(?![A-Za-z0-9_./-])"
)
_WORD_RE = re.compile(r"[A-Za-z][A-Za-z0-9_-]{2,}")
_CAMEL_SPLIT_RE = re.compile(r"[A-Z]+(?=[A-Z][a-z]|\d|\b)|[A-Z]?[a-z]+|\d+")
_SYMBOL_LINE_RE = re.compile(
    r"^\s*(?:async\s+def|def|class|export\s+(?:default\s+)?(?:async\s+)?(?:function|const|class|interface|type)|"
    r"function|interface|type|const\s+[A-Za-z0-9_]+\s*=|@router\.|@app\.|#{1,3}\s+)"
)

_MANIFEST_CACHE_TTL_S = 15.0
_MANIFEST_CACHE: dict[tuple[str, int, tuple[float, ...]], tuple[float, str]] = {}


def clear_repo_context_cache() -> None:
    """Clear the cached repository manifest (used in tests)."""
    _MANIFEST_CACHE.clear()


def _is_blocked_path_string(rel_path: str) -> bool:
    """Pure path-string check against secret files, excluded dirs, and traversal."""
    if not isinstance(rel_path, str):
        return True
    cleaned = rel_path.strip().replace("\\", "/")
    if not cleaned:
        return True
    if cleaned.startswith("/") or cleaned.startswith("~"):
        return True
    if len(cleaned) >= 2 and cleaned[1] == ":" and cleaned[0].isalpha():
        return True

    raw_parts = [part for part in cleaned.split("/") if part != ""]
    if not raw_parts:
        return True
    if any(part == ".." for part in raw_parts):
        return True

    parts_lower = [part.lower() for part in raw_parts]
    for part in parts_lower:
        if part in _BLOCKED_DIRS:
            return True
        if part == ".env" or part.startswith(".env."):
            return True
        if any(sub in part for sub in _BLOCKED_SUBSTRINGS):
            return True

    for i in range(len(parts_lower) - 1):
        if (parts_lower[i], parts_lower[i + 1]) in _BLOCKED_SEGMENT_PAIRS:
            return True

    filename = parts_lower[-1]
    if filename in _BLOCKED_EXACT_FILENAMES:
        return True
    if any(filename.endswith(suffix) for suffix in _BLOCKED_SUFFIXES):
        return True

    return False


def is_blocked_secret_path(rel_path: str, *, repo_root: Optional[Path] = None) -> bool:
    """Return True if ``rel_path`` points to a secret, excluded dir, traversal,
    or (when ``repo_root`` is supplied) a symlink escaping ``repo_root`` or
    aliasing a blocked file inside ``repo_root``.
    """
    if _is_blocked_path_string(rel_path):
        return True

    if repo_root is not None:
        try:
            root_resolved = Path(repo_root).resolve()
            candidate = root_resolved / rel_path.strip().replace("\\", "/")
            resolved = candidate.resolve()
        except OSError:
            return True
        if not resolved.is_relative_to(root_resolved):
            return True
        try:
            resolved_rel = resolved.relative_to(root_resolved).as_posix()
        except ValueError:
            return True
        if resolved_rel and _is_blocked_path_string(resolved_rel):
            return True

    return False


def _is_safe_repo_file(root_resolved: Path, candidate: Path) -> Optional[str]:
    """Validate a file under ``root_resolved`` and return its POSIX relative path."""
    try:
        rel_str = candidate.relative_to(root_resolved).as_posix()
    except ValueError:
        return None
    if _is_blocked_path_string(rel_str):
        return None
    try:
        resolved = candidate.resolve()
    except OSError:
        return None
    if not resolved.is_relative_to(root_resolved):
        return None
    if not resolved.is_file():
        return None
    try:
        resolved_rel = resolved.relative_to(root_resolved).as_posix()
    except ValueError:
        return None
    if _is_blocked_path_string(resolved_rel):
        return None
    return rel_str


def _is_test_filename(name: str) -> bool:
    low = name.lower()
    return (
        low.startswith("test_")
        or ".test." in low
        or ".spec." in low
        or low.endswith("_test.py")
    )


def _dir_mtime(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        return -1.0


def _recent_git_commits(root_resolved: Path, limit: int = 10) -> list[str]:
    """Return up to ``limit`` recent one-line git commits, failing safely."""
    try:
        proc = subprocess.run(
            ["git", "log", "--oneline", f"-{limit}"],
            cwd=str(root_resolved),
            capture_output=True,
            text=True,
            timeout=2,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    if proc.returncode != 0 or not proc.stdout:
        return []
    lines = [line.strip() for line in proc.stdout.splitlines() if line.strip()]
    return [secret_scanner.redact_secrets(line) for line in lines[:limit]]


def _allocate_bucket_limits(counts: list[int], total_budget: int) -> list[int]:
    """Distribute ``total_budget`` fairly across buckets without exceeding any count."""
    if total_budget <= 0 or not counts:
        return [0] * len(counts)
    limits = [0] * len(counts)
    remaining = total_budget
    active = [idx for idx, count in enumerate(counts) if count > 0]
    while remaining > 0 and active:
        share = max(1, remaining // len(active))
        next_active: list[int] = []
        for idx in active:
            if remaining <= 0:
                break
            room = counts[idx] - limits[idx]
            take = min(share, room, remaining)
            limits[idx] += take
            remaining -= take
            if limits[idx] < counts[idx]:
                next_active.append(idx)
        active = next_active
    return limits


def build_repo_manifest(repo_root: Path, *, max_files: int = 120) -> str:
    """Build a compact listing of real non-secret source files and recent commits."""
    if max_files <= 0:
        return ""
    try:
        root_resolved = Path(repo_root).resolve()
        if not root_resolved.is_dir():
            return ""
    except OSError:
        return ""

    watched_dirs = (
        root_resolved,
        root_resolved / "api" / "routers",
        root_resolved / "api" / "services",
        root_resolved / "app" / "src" / "pages",
        root_resolved / "app" / "src" / "components",
    )
    mtime_sig = tuple(_dir_mtime(d) for d in watched_dirs)
    cache_key = (str(root_resolved), max_files, mtime_sig)
    now = time.monotonic()
    cached = _MANIFEST_CACHE.get(cache_key)
    if cached is not None and (now - cached[0]) < _MANIFEST_CACHE_TTL_S:
        return cached[1]

    bucket_specs = (
        ("Top-level docs", root_resolved, ("*.md",)),
        ("api/routers/", root_resolved / "api" / "routers", ("*.py",)),
        ("api/services/", root_resolved / "api" / "services", ("*.py",)),
        ("app/src/pages/", root_resolved / "app" / "src" / "pages", ("*.tsx", "*.ts")),
        ("app/src/components/", root_resolved / "app" / "src" / "components", ("*.tsx", "*.ts")),
    )

    buckets: list[tuple[str, list[str]]] = []
    for label, directory, patterns in bucket_specs:
        if not directory.is_dir():
            continue
        names: list[str] = []
        seen: set[str] = set()
        for pattern in patterns:
            try:
                candidates = sorted(directory.glob(pattern))
            except OSError:
                continue
            for candidate in candidates:
                if candidate.name == "__init__.py" or _is_test_filename(candidate.name):
                    continue
                rel_str = _is_safe_repo_file(root_resolved, candidate)
                if not rel_str or candidate.name in seen:
                    continue
                seen.add(candidate.name)
                names.append(candidate.name)
        if names:
            buckets.append((label, sorted(names)))

    # Fallback for repositories that do not use api/ + app/src/ layout.
    if not buckets:
        grouped: dict[str, list[str]] = {}
        for dirpath, dirnames, filenames in os.walk(root_resolved, topdown=True, followlinks=False):
            current = Path(dirpath)
            try:
                rel_dir = current.relative_to(root_resolved)
            except ValueError:
                dirnames[:] = []
                continue
            depth = len(rel_dir.parts)
            dirnames[:] = sorted(
                d for d in dirnames
                if not _is_blocked_path_string((rel_dir / d).as_posix()) and depth < 3
            )
            group_label = f"{rel_dir.as_posix()}/" if rel_dir.parts else "Top-level"
            for filename in sorted(filenames):
                if filename == "__init__.py" or _is_test_filename(filename):
                    continue
                candidate = current / filename
                if candidate.suffix.lower() not in _SOURCE_EXTENSIONS:
                    continue
                if _is_safe_repo_file(root_resolved, candidate) is None:
                    continue
                grouped.setdefault(group_label, []).append(filename)
        for label in sorted(grouped):
            buckets.append((label, grouped[label]))

    lines: list[str] = []
    if buckets:
        limits = _allocate_bucket_limits([len(items) for _, items in buckets], max_files)
        for (label, items), limit in zip(buckets, limits):
            if limit <= 0:
                continue
            shown = items[:limit]
            suffix = f" (+{len(items) - limit} more)" if len(items) > limit else ""
            lines.append(f"- {label} ({len(items)}): {', '.join(shown)}{suffix}")

    commits = _recent_git_commits(root_resolved, limit=10)
    if commits:
        lines.append("Recent git commits:")
        for commit in commits:
            lines.append(f"- {commit}")

    result = "\n".join(lines)
    _MANIFEST_CACHE[cache_key] = (now, result)
    # Cap cache size cleanly so tests with many temp repos do not accumulate entries.
    if len(_MANIFEST_CACHE) > 32:
        oldest_key = min(_MANIFEST_CACHE, key=lambda k: _MANIFEST_CACHE[k][0])
        _MANIFEST_CACHE.pop(oldest_key, None)
    return result


def _extract_query_signals(query: str) -> tuple[set[str], set[str], list[str], bool]:
    """Return (explicit_paths, explicit_basenames, keywords, wants_tests)."""
    explicit_paths: set[str] = set()
    explicit_basenames: set[str] = set()

    for match in _EXPLICIT_FILE_RE.finditer(query):
        raw = match.group(1).strip().replace("\\", "/")
        if _is_blocked_path_string(raw):
            continue
        low = raw.lower()
        explicit_paths.add(low)
        explicit_basenames.add(Path(low).name)

    keywords: list[str] = []
    seen_kw: set[str] = set()
    wants_tests = False

    for match in _WORD_RE.finditer(query):
        token = match.group(0)
        pieces = [token]
        for part in re.split(r"[_-]+", token):
            if part:
                pieces.append(part)
                pieces.extend(_CAMEL_SPLIT_RE.findall(part))
        for piece in pieces:
            low = piece.lower()
            if low in ("test", "tests", "pytest", "vitest", "spec"):
                wants_tests = True
            if len(low) < 3 or low in _STOPWORDS:
                continue
            if low not in seen_kw:
                seen_kw.add(low)
                keywords.append(low)

    return explicit_paths, explicit_basenames, keywords, wants_tests


def _stem_tokens(filename: str) -> set[str]:
    stem = Path(filename).stem
    tokens: set[str] = {stem.lower()}
    for part in re.split(r"[_-]+", stem):
        if part:
            tokens.add(part.lower())
            for sub in _CAMEL_SPLIT_RE.findall(part):
                if len(sub) >= 2:
                    tokens.add(sub.lower())
    return tokens


def _read_text_lines_safe(path: Path) -> Optional[list[str]]:
    try:
        if path.stat().st_size > _MAX_READABLE_BYTES:
            return None
        with path.open("rb") as handle:
            raw = handle.read()
    except OSError:
        return None
    if b"\x00" in raw[:8192]:
        return None
    return raw.decode("utf-8", errors="replace").splitlines()


def _symbol_line_score(lines: list[str], keywords: list[str]) -> tuple[int, list[int]]:
    """Score top definition/export lines against keywords and return matched 1-based lines."""
    if not keywords:
        return 0, []
    score = 0
    matched_lines: list[int] = []
    for line_no, line in enumerate(lines[:250], start=1):
        if not _SYMBOL_LINE_RE.match(line):
            continue
        low = line.lower()
        hits = sum(1 for kw in keywords if kw in low)
        if hits:
            score += min(hits * 6, 12)
            matched_lines.append(line_no)
            if score >= 24:
                break
    return score, matched_lines


def _pick_snippet_range(lines: list[str], keywords: list[str], symbol_lines: list[int], window: int = 40) -> tuple[int, int]:
    """Choose a 1-based inclusive (start, end) line window covering the best match."""
    total = len(lines)
    if total == 0:
        return 1, 0
    if total <= window:
        return 1, total

    anchor: Optional[int] = symbol_lines[0] if symbol_lines else None
    if anchor is None and keywords:
        for line_no, line in enumerate(lines, start=1):
            low = line.lower()
            if any(kw in low for kw in keywords):
                anchor = line_no
                break
    if anchor is None:
        return 1, min(window, total)

    start = max(1, anchor - 5)
    end = min(total, start + window - 1)
    start = max(1, end - window + 1)
    return start, end


def extract_relevant_excerpts(
    repo_root: Path,
    query: str,
    *,
    max_files: int = 5,
    max_chars_total: int = 10_000,
) -> str:
    """Match query keywords and explicit file names to non-secret source files
    and return bounded, line-numbered, secret-redacted snippets.
    """
    if not query or not query.strip() or max_files <= 0 or max_chars_total <= 0:
        return ""
    try:
        root_resolved = Path(repo_root).resolve()
        if not root_resolved.is_dir():
            return ""
    except OSError:
        return ""

    explicit_paths, explicit_basenames, keywords, wants_tests = _extract_query_signals(query)
    if not explicit_paths and not explicit_basenames and not keywords:
        return ""

    candidates: list[tuple[str, Path]] = []
    for dirpath, dirnames, filenames in os.walk(root_resolved, topdown=True, followlinks=False):
        current = Path(dirpath)
        try:
            rel_dir = current.relative_to(root_resolved)
        except ValueError:
            dirnames[:] = []
            continue
        dirnames[:] = sorted(
            d for d in dirnames
            if not _is_blocked_path_string((rel_dir / d).as_posix())
        )
        for filename in sorted(filenames):
            candidate = current / filename
            if candidate.suffix.lower() not in _SOURCE_EXTENSIONS:
                continue
            if not wants_tests and _is_test_filename(filename):
                if filename.lower() not in explicit_basenames:
                    continue
            rel_str = _is_safe_repo_file(root_resolved, candidate)
            if rel_str is None:
                continue
            candidates.append((rel_str, candidate))

    scored: list[tuple[int, str, Path, Optional[list[str]], list[int]]] = []
    fallback_symbol_candidates: list[tuple[str, Path]] = []

    for rel_str, path in candidates:
        rel_low = rel_str.lower()
        name_low = path.name.lower()
        stem_low = path.stem.lower()
        tokens = _stem_tokens(path.name)
        dir_parts = {p.lower() for p in Path(rel_str).parts[:-1]}

        score = 0
        if rel_low in explicit_paths:
            score += 120
        elif name_low in explicit_basenames:
            score += 100

        for kw in keywords:
            if stem_low == kw or kw in tokens:
                score += 40
            elif kw in stem_low:
                score += 24
            elif kw in dir_parts:
                score += 10

        if score > 0:
            scored.append((score, rel_str, path, None, []))
        elif len(fallback_symbol_candidates) < 450:
            fallback_symbol_candidates.append((rel_str, path))

    # If filename/path scoring produced fewer than max_files hits, scan top symbol
    # definitions across source files to catch symbol-level matches.
    if len(scored) < max_files and keywords:
        for rel_str, path in fallback_symbol_candidates:
            lines = _read_text_lines_safe(path)
            if not lines:
                continue
            sym_score, sym_lines = _symbol_line_score(lines, keywords)
            if sym_score > 0:
                scored.append((sym_score, rel_str, path, lines, sym_lines))

    if not scored:
        return ""

    scored.sort(key=lambda item: (-item[0], item[1]))
    top_matches = scored[:max_files]

    sections: list[str] = []
    used_chars = 0

    for _score, rel_str, path, cached_lines, sym_lines in top_matches:
        lines = cached_lines if cached_lines is not None else _read_text_lines_safe(path)
        if not lines:
            continue
        if not sym_lines and keywords:
            _, sym_lines = _symbol_line_score(lines, keywords)

        start, end = _pick_snippet_range(lines, keywords, sym_lines, window=40)
        if end < start:
            continue

        header = f"### {rel_str}:L{start}-L{end}\n"
        sep_len = 2 if sections else 0
        remaining = max_chars_total - used_chars - sep_len
        if remaining <= len(header) + 12:
            break

        body_lines: list[str] = []
        chunk_len = len(header)
        actual_end = start - 1
        for line_no in range(start, end + 1):
            redacted_line = secret_scanner.redact_secrets(lines[line_no - 1])
            formatted = f"{line_no}: {redacted_line}\n"
            if chunk_len + len(formatted) > remaining:
                break
            body_lines.append(formatted)
            chunk_len += len(formatted)
            actual_end = line_no

        if not body_lines:
            break

        final_header = f"### {rel_str}:L{start}-L{actual_end}\n"
        section = (final_header + "".join(body_lines)).rstrip("\n")
        # Re-check strict budget after header line-number adjustment.
        if len(section) > remaining:
            section = section[:remaining].rstrip()
        if not section:
            break

        sections.append(section)
        used_chars += sep_len + len(section)
        if used_chars >= max_chars_total:
            break

    combined = "\n\n".join(sections)
    combined = secret_scanner.redact_secrets(combined)
    if len(combined) > max_chars_total:
        combined = combined[:max_chars_total].rstrip()
    return combined


def build_safe_repo_context(
    repo_root: Optional[Path],
    user_query: str,
    *,
    max_chars: int = 14_000,
) -> str:
    """Build a bounded, secret-filtered active-repository context block.

    Fails open (returns ``""``) if ``repo_root`` is missing or unreadable so
    chat turns never break in minimal test environments.
    """
    if repo_root is None or max_chars <= 0:
        return ""
    try:
        root_resolved = Path(repo_root).resolve()
        if not root_resolved.is_dir():
            return ""
    except OSError:
        return ""

    try:
        header = f"Active repository: {root_resolved.name}"
        manifest = build_repo_manifest(root_resolved)
        manifest_budget = min(4_500, max(500, int(max_chars * 0.4)))
        if len(manifest) > manifest_budget:
            manifest = manifest[:manifest_budget].rsplit("\n", 1)[0].rstrip()

        parts = [header]
        if manifest:
            parts.append("Repository manifest (read-only, secret-filtered):\n" + manifest)

        prefix = "\n\n".join(parts)
        excerpts_header = "Matched files from the active repo (read-only, secret-filtered):"
        excerpts_budget = max_chars - len(prefix) - len(excerpts_header) - 4
        if excerpts_budget > 120 and user_query and user_query.strip():
            excerpts = extract_relevant_excerpts(
                root_resolved,
                user_query,
                max_files=5,
                max_chars_total=excerpts_budget,
            )
            if excerpts:
                parts.append(f"{excerpts_header}\n{excerpts}")

        result = secret_scanner.redact_secrets("\n\n".join(parts))
        if len(result) > max_chars:
            result = result[:max_chars].rsplit("\n", 1)[0].rstrip()
        return result
    except Exception:
        return ""
