#!/usr/bin/env python3
"""Pre-design audit: check existing patterns before proposing new infrastructure.

Usage:
    python3 scripts/pre-design-audit.py <concept> [<concept2>...] [--repo-root PATH]

Runs four signals for each concept name:
  1. Codebase search (literal filename glob + grep in src dirs)
  1b. Semantic search (camelCase splitting + synonym expansion across filenames)
  2. Recent git log on origin/main (last N commits)
  3. Needle/spec ledger (docs/spec/, ~/.youros/specs/, and ~/.myos/specs/)

Outputs a clearance report. Exits 0 in all cases (report is the output).
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path


# ---------------------------------------------------------------------------
# Signal 1: codebase search
# ---------------------------------------------------------------------------

_SRC_DIRS = ["app/src", "api", "scripts"]
_SRC_EXTS = {".tsx", ".ts", ".py", ".js", ".jsx", ".sh", ".md"}


def search_codebase(concept: str, repo_root: Path) -> list[dict]:
    """Find files whose name or content references <concept>.

    Returns a list of dicts: [{path, match_type}]
      match_type: "filename" or "content"
    """
    hits: list[dict] = []
    seen: set[str] = set()

    repo_root = Path(repo_root)

    # 1a. Filename glob restricted to known src dirs: keeps transcripts, logs,
    # and spec/draft files out of the literal signal.
    for rel_dir in _SRC_DIRS:
        src_dir = repo_root / rel_dir
        if not src_dir.is_dir():
            continue
        try:
            result = subprocess.run(
                ["find", str(src_dir), "-type", "f",
                 "-iname", f"*{concept}*",
                 "-not", "-path", "*/node_modules/*",
                 "-not", "-path", "*/.git/*",
                 "-not", "-path", "*/__pycache__/*",
                 "-not", "-path", "*/.venv/*",
                 "-not", "-path", "*/transcripts/*",
                 "-not", "-path", "*/.ostk/*",
                 "-not", "-name", "*.log",
                 "-not", "-path", "*/tests/*",
                 "-not", "-path", "*/__tests__/*",
                 "-not", "-name", "*.test.*",
                 "-not", "-name", "test_*"],
                capture_output=True, text=True, timeout=15,
            )
            for line in result.stdout.splitlines():
                p = line.strip()
                if p and p not in seen:
                    seen.add(p)
                    hits.append({"path": p, "match_type": "filename"})
        except Exception:
            pass

    # 1b. Grep in known src dirs for the concept name as a symbol.
    # Exclude test files and test directories to avoid false positives
    # (tests that reference a concept by name are not the same as it existing).
    for rel_dir in _SRC_DIRS:
        src_dir = repo_root / rel_dir
        if not src_dir.is_dir():
            continue
        try:
            result = subprocess.run(
                ["grep", "-rl",
                 "--include=*.tsx", "--include=*.ts",
                 "--include=*.py", "--include=*.js",
                 "--exclude=*test*", "--exclude=*spec*",
                 "--exclude-dir=tests", "--exclude-dir=__tests__",
                 "--exclude-dir=test", "--exclude-dir=.claude",
                 concept, str(src_dir)],
                capture_output=True, text=True, timeout=15,
            )
            for line in result.stdout.splitlines():
                p = line.strip()
                if p and p not in seen:
                    seen.add(p)
                    hits.append({"path": p, "match_type": "content"})
        except Exception:
            pass

    return hits


# ---------------------------------------------------------------------------
# Signal 1b: semantic search (same-purpose, different-name detection)
# ---------------------------------------------------------------------------

# Synonym map for common UI/component vocabulary.
# Keep conservative: false POSSIBLE MATCHes require human review; false negatives miss real dups.
_SYNONYMS: dict[str, list[str]] = {
    # Small inline display elements
    "badge":       ["chip", "pill", "tag", "indicator"],
    "chip":        ["badge", "pill", "tag"],
    "pill":        ["badge", "chip", "tag"],
    "tag":         ["badge", "chip", "label"],
    "label":       ["tag", "badge"],
    "indicator":   ["badge", "dot", "status"],
    # Source / attribution
    "source":      ["origin", "attribution", "claim", "provenance"],
    "attribution": ["source", "claim", "origin"],
    "claim":       ["source", "attribution"],
    "origin":      ["source", "provenance"],
    "provenance":  ["source", "origin"],
    # Actions
    "button":      ["btn", "action"],
    "btn":         ["button", "action"],
    "action":      ["button", "btn"],
    # Navigation
    "nav":         ["navigation", "menu", "sidebar"],
    "navigation":  ["nav", "menu"],
    "menu":        ["nav", "navigation", "sidebar"],
    "sidebar":     ["nav", "navigation", "panel"],
    # Dialogs
    "modal":       ["dialog", "popup", "overlay"],
    "dialog":      ["modal", "popup", "overlay"],
    "popup":       ["modal", "dialog", "overlay"],
    "overlay":     ["modal", "dialog", "popup"],
    # Containers
    "card":        ["tile", "panel", "block"],
    "tile":        ["card", "panel"],
    "panel":       ["card", "sidebar"],
    # Lists
    "list":        ["feed", "items", "rows"],
    "feed":        ["list", "stream", "items"],
    "table":       ["grid", "rows"],
    "grid":        ["table"],
    # Status
    "status":      ["state", "indicator"],
    "state":       ["status"],
    # User
    "user":        ["account", "profile", "person"],
    "profile":     ["user", "account"],
    "account":     ["user", "profile"],
    # Search/filter
    "search":      ["query", "filter", "lookup"],
    "filter":      ["search", "query"],
    "query":       ["search", "filter"],
    # Form
    "form":        ["input", "editor", "wizard"],
    "input":       ["field", "form"],
    "editor":      ["form", "input"],
    "field":       ["input"],
    # Avatar / image
    "avatar":      ["icon", "photo", "image"],
    "icon":        ["avatar", "logo"],
    "logo":        ["icon", "brand"],
}


def _split_camel(name: str) -> list[str]:
    """Split PascalCase/camelCase into lowercase word tokens.

    Examples:
        'SourceBadge'      → ['source', 'badge']
        'ClaimSourceChip'  → ['claim', 'source', 'chip']
        'myComponent'      → ['my', 'component']
    """
    # Insert a space before any uppercase letter that follows a lowercase letter or digit
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", name)
    return [w.lower() for w in spaced.split() if len(w) > 1]


def _expand_terms(tokens: list[str]) -> set[str]:
    """Return all synonyms for a list of tokens (plus the tokens themselves)."""
    expanded: set[str] = set(tokens)
    for t in tokens:
        expanded.update(_SYNONYMS.get(t, []))
    return expanded


def search_semantic(concept: str, repo_root: Path) -> list[dict]:
    """Find files that likely serve the same purpose as <concept> but have a different name.

    Algorithm:
      1. Split concept from PascalCase/camelCase into word tokens.
      2. Expand each token with synonyms from _SYNONYMS.
      3. For each source file, check the filename stem (no content read needed for first pass).
         A file is a POSSIBLE MATCH when:
           - At least 2 of the expanded terms appear in the filename stem, AND
           - At least 1 of the ORIGINAL (un-expanded) tokens appears in the stem.
         This prevents single-word coincidences from triggering false positives.
      4. If the filename yields only 1 original match, also scan the file content
         for additional synonym hits (capped at 50 KB to avoid large files).

    Returns list of dicts: [{path, match_type, score, matched_terms}]
      match_type: "semantic"
    """
    tokens = _split_camel(concept)
    if len(tokens) < 2:
        return []

    expanded = _expand_terms(tokens)
    original = set(tokens)
    concept_lower = concept.lower()

    hits: list[dict] = []
    seen: set[str] = set()
    repo_root = Path(repo_root)

    for rel_dir in _SRC_DIRS:
        src_dir = repo_root / rel_dir
        if not src_dir.is_dir():
            continue

        for path in src_dir.rglob("*"):
            if not path.is_file():
                continue
            if path.suffix not in _SRC_EXTS:
                continue
            # Skip third-party and generated dirs
            if any(seg in (".venv", "node_modules", "__pycache__") for seg in path.parts):
                continue
            # Skip test files
            if any(seg in ("tests", "__tests__", "test") for seg in path.parts):
                continue
            if ".test." in path.name or ".spec." in path.name or path.name.startswith("test_"):
                continue

            str_path = str(path)
            if str_path in seen:
                continue

            # --- filename stem check ---
            stem = path.stem.lower()

            # Exclude if this is the literal concept (already caught by signal 1)
            if concept_lower in stem:
                continue

            stem_matches_expanded = {t for t in expanded if t in stem}
            stem_matches_original = {t for t in original if t in stem}

            if len(stem_matches_original) >= 1 and len(stem_matches_expanded) >= 2:
                seen.add(str_path)
                hits.append({
                    "path": str_path,
                    "match_type": "semantic",
                    "score": len(stem_matches_expanded),
                    "matched_terms": sorted(stem_matches_expanded),
                })
                continue

            # --- content check (only when filename gives 1 original match) ---
            if len(stem_matches_original) >= 1 and path.stat().st_size < 50_000:
                try:
                    content = path.read_text(errors="ignore").lower()
                    remaining = expanded - stem_matches_expanded
                    content_extra = {t for t in remaining if t in content}
                    total = stem_matches_expanded | content_extra
                    if len(total) >= 2:
                        seen.add(str_path)
                        hits.append({
                            "path": str_path,
                            "match_type": "semantic",
                            "score": len(total),
                            "matched_terms": sorted(total),
                        })
                except Exception:
                    pass

    hits.sort(key=lambda h: -h["score"])
    return hits


# ---------------------------------------------------------------------------
# Signal 2: git log on origin/main
# ---------------------------------------------------------------------------


def search_git_log(concept: str, repo_root: Path, n: int = 30) -> list[str]:
    """Return commit one-liners from the last N commits on origin/main
    whose subject mentions <concept> (case-insensitive).
    """
    repo_root = Path(repo_root)
    try:
        # Fetch quietly so we get fresh data without blocking.
        subprocess.run(
            ["git", "fetch", "origin", "main", "--quiet"],
            cwd=str(repo_root), capture_output=True, timeout=15,
        )
    except Exception:
        pass

    try:
        result = subprocess.run(
            ["git", "log", "--oneline", f"-{n}", "origin/main"],
            cwd=str(repo_root), capture_output=True, text=True, timeout=15,
        )
        pattern = re.compile(re.escape(concept), re.IGNORECASE)
        return [
            line.strip()
            for line in result.stdout.splitlines()
            if line.strip() and pattern.search(line)
        ]
    except Exception:
        return []


# ---------------------------------------------------------------------------
# Signal 3: needle/spec ledger
# ---------------------------------------------------------------------------


def search_specs(concept: str, spec_root: Path) -> list[str]:
    """Return spec file paths whose slug/filename contains all tokens of <concept>.

    Matches against the filename stem only (split on hyphens/underscores), not
    file content.  Content search caused false-positives when the concept appeared
    as an example inside a spec that documents a different thing entirely.
    """
    spec_root = Path(spec_root)
    if not spec_root.is_dir():
        return []

    tokens = _split_camel(concept)
    if not tokens:
        tokens = [concept.lower()]

    hits: list[str] = []
    for md in spec_root.glob("**/*.md"):
        slug_words = set(re.split(r"[-_\s]+", md.stem.lower()))
        if all(t in slug_words for t in tokens):
            hits.append(str(md))
    return hits


def _find_spec_dirs(repo_root: Path) -> list[Path]:
    """Return spec search dirs: docs/spec/, YOUROS_HOME/specs (~/.youros/specs), and ~/.myos/specs."""
    candidates: list[Path] = [repo_root / "docs" / "spec"]
    if os.environ.get("YOUROS_USER_SPECS_DIR"):
        candidates.append(Path(os.environ["YOUROS_USER_SPECS_DIR"]))
    youros_home = Path(os.environ.get("YOUROS_HOME") or (Path.home() / ".youros"))
    candidates.append(youros_home / "specs")
    candidates.append(Path.home() / ".myos" / "specs")

    dirs: list[Path] = []
    seen: set[Path] = set()
    for cand in candidates:
        if cand.is_dir():
            resolved = cand.resolve()
            if resolved not in seen:
                seen.add(resolved)
                dirs.append(cand)
    return dirs


# ---------------------------------------------------------------------------
# Core: run_audit
# ---------------------------------------------------------------------------


def run_audit(concepts: list[str], repo_root: Path) -> dict:
    """Run the three-signal check (plus semantic) for each concept.

    Returns a report dict:
      {
        "match": bool,           # True if ANY literal signal fired
        "possible_match": bool,  # True if only semantic signal fired (no literal)
        "concepts": [...],
        "codebase": [{concept, hits}],
        "semantic": [{concept, hits}],
        "git_log": [{concept, hits}],
        "specs": [{concept, hits}],
      }
    """
    repo_root = Path(repo_root)
    spec_dirs = _find_spec_dirs(repo_root)

    codebase_results: list[dict] = []
    semantic_results: list[dict] = []
    git_results: list[dict] = []
    spec_results: list[dict] = []
    any_match = False
    any_possible = False

    for concept in concepts:
        cb = search_codebase(concept, repo_root)
        sm = search_semantic(concept, repo_root)
        gl = search_git_log(concept, repo_root)
        sp: list[str] = []
        for sd in spec_dirs:
            sp.extend(search_specs(concept, sd))

        codebase_results.append({"concept": concept, "hits": cb})
        semantic_results.append({"concept": concept, "hits": sm})
        git_results.append({"concept": concept, "hits": gl})
        spec_results.append({"concept": concept, "hits": sp})

        literal_hit = bool(cb or gl or sp)
        if literal_hit:
            any_match = True
        elif sm:
            any_possible = True

    return {
        "match": any_match,
        "possible_match": any_possible and not any_match,
        "concepts": concepts,
        "repo_root": str(repo_root),
        "codebase": codebase_results,
        "semantic": semantic_results,
        "git_log": git_results,
        "specs": spec_results,
    }


# ---------------------------------------------------------------------------
# Formatting
# ---------------------------------------------------------------------------


def _truncate(items: list, limit: int = 3, repo_root: Path | None = None) -> str:
    """Format a list of items, truncating long lists. Shows paths relative to repo_root."""
    if not items:
        return "none"
    strs = []
    for item in items[:limit]:
        if isinstance(item, dict):
            raw = item.get("path", str(item))
        else:
            raw = str(item)
        if repo_root:
            try:
                raw = str(Path(raw).relative_to(repo_root))
            except ValueError:
                pass
        strs.append(raw)
    suffix = f" (+{len(items) - limit} more)" if len(items) > limit else ""
    return ", ".join(strs) + suffix


def _semantic_summary(hits: list[dict], limit: int = 3, repo_root: Path | None = None) -> str:
    """Format semantic hits showing matched terms alongside the path."""
    if not hits:
        return "none"
    strs = []
    for h in hits[:limit]:
        raw = h.get("path", str(h))
        if repo_root:
            try:
                raw = str(Path(raw).relative_to(repo_root))
            except ValueError:
                pass
        terms = ", ".join(h.get("matched_terms", []))
        strs.append(f"{raw} [{terms}]")
    suffix = f" (+{len(hits) - limit} more)" if len(hits) > limit else ""
    return "; ".join(strs) + suffix


def format_report(report: dict) -> str:
    """Format the clearance report as a markdown table."""
    lines = []
    concepts = report["concepts"]
    repo_root = Path(report.get("repo_root", "")) if report.get("repo_root") else None

    for i, concept in enumerate(concepts):
        cb_hits = report["codebase"][i]["hits"]
        sm_hits = report.get("semantic", [{}] * (i + 1))[i].get("hits", [])
        gl_hits = report["git_log"][i]["hits"]
        sp_hits = report["specs"][i]["hits"]

        literal_hit = bool(cb_hits or gl_hits or sp_hits)
        semantic_only = bool(sm_hits and not literal_hit)

        lines.append(f"## Pre-design audit: `{concept}`\n")
        lines.append("| Signal | Finding |")
        lines.append("|--------|---------|")

        cb_val = _truncate([h["path"] for h in cb_hits], repo_root=repo_root) if cb_hits else "none"
        sm_val = _semantic_summary(sm_hits, repo_root=repo_root) if sm_hits else "none"
        gl_val = _truncate(gl_hits) if gl_hits else "none"
        sp_val = _truncate(sp_hits, repo_root=repo_root) if sp_hits else "none"

        lines.append(f"| Codebase (literal) | {cb_val} |")
        lines.append(f"| Codebase (semantic) | {sm_val} |")
        lines.append(f"| Git log  | {gl_val} |")
        lines.append(f"| Needles/Specs | {sp_val} |")
        lines.append("")

        if literal_hit:
            lines.append("**MATCH FOUND.** You must choose before proceeding:")
            lines.append("- [ ] Reuse the existing component (state which file and how)")
            lines.append("- [ ] Justify why a new implementation is needed (state the gap)")
        elif semantic_only:
            lines.append("**POSSIBLE MATCH**: a different-named component may serve the same purpose.")
            lines.append("Review the semantic hits above and choose before proceeding:")
            lines.append("- [ ] Reuse the existing component (state which file and how)")
            lines.append("- [ ] Confirm these are genuinely different (state the distinction)")
        else:
            lines.append("**CLEAR**: no existing equivalent found. Proceed with design.")

        lines.append("")

    if report["match"]:
        lines.append("---")
        lines.append("MATCH FOUND")
    elif report.get("possible_match"):
        lines.append("---")
        lines.append("POSSIBLE MATCH")
    else:
        lines.append("---")
        lines.append("CLEAR")

    return "\n".join(lines)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Pre-design audit: check for existing patterns before proposing new infra."
    )
    p.add_argument("concepts", nargs="+", help="Concept/component/service names to audit")
    p.add_argument(
        "--repo-root",
        default=None,
        help="Path to the repository root (default: auto-detect via git)",
    )
    return p.parse_args(argv)


def _find_repo_root() -> Path:
    """Auto-detect repo root from git, falling back to CWD."""
    try:
        result = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"],
            capture_output=True, text=True, timeout=5,
        )
        if result.returncode == 0:
            return Path(result.stdout.strip())
    except Exception:
        pass
    return Path.cwd()


def main(argv: list[str] | None = None) -> None:
    args = _parse_args(argv)
    repo_root = Path(args.repo_root) if args.repo_root else _find_repo_root()
    report = run_audit(args.concepts, repo_root)
    print(format_report(report))


if __name__ == "__main__":
    main()
