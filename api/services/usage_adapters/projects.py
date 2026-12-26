"""Stable project and repository attribution for normalized usage events.

Maps working directory paths (including nested ``/.claude/worktrees/<name>`` and
``/.codex/worktrees/<name>`` paths) back to their parent repository or registered
yourOS project, while keeping unidentifiable or temporary paths explicitly
``("unattributed", "Unattributed", None)`` rather than guessing the active repo.
"""

from __future__ import annotations

import functools
import hashlib
import re
from pathlib import Path
from typing import Optional

_WORKTREE_MARKER_RE = re.compile(r"/\.(?:claude|codex)/worktrees/[^/]+(?:/.*)?$")
_TEMP_PREFIXES = (
    "/tmp/",
    "/private/tmp/",
    "/var/folders/",
    "/private/var/folders/",
)

# Bump when the grouping rules below change so stored rows are regrouped.
PROJECT_RULES_VERSION = "2"


def _is_assistant_scratch(path: Path, home: Path) -> bool:
    """True for the home folder itself and folders assistants use for their own files.

    ``~/.claude/plans``, ``~/.youros`` and dated Codex chat folders hold notes
    about many projects, so naming a project after them would be a guess.
    """
    try:
        parts = path.relative_to(home).parts
    except ValueError:
        return False
    if not parts or parts[0].startswith("."):
        return True
    return parts[:2] == ("Documents", "Codex")


def _repo_root_from_git_entry(folder: Path) -> Path:
    """Return the main repo for ``folder``, following a linked worktree's ``.git`` file."""
    git_entry = folder / ".git"
    if git_entry.is_file():
        text = git_entry.read_text(encoding="utf-8", errors="replace").strip()
        if text.startswith("gitdir:"):
            git_dir = Path(text[len("gitdir:"):].strip())
            if git_dir.parent.name == "worktrees" and git_dir.parent.parent.name == ".git":
                return git_dir.parent.parent.parent
    return folder


@functools.lru_cache(maxsize=4096)
def _locate_project_folder(raw: str, home_str: str) -> Optional[str]:
    """Find the folder that names the project for ``raw``, or None when there is none."""
    home = Path(home_str)
    start = Path(raw)
    try:
        # A path may name a file, or something deleted since: search from its parents too.
        for folder in (start, *start.parents):
            if folder == home or folder == folder.parent:
                break
            if (folder / ".git").exists():
                root = _repo_root_from_git_entry(folder)
                return None if _is_assistant_scratch(root, home) else str(root)
    except OSError:
        pass

    canonical = normalize_repo_cwd(raw)
    if not canonical:
        return None
    path = Path(canonical)
    if _is_assistant_scratch(path, home):
        return None
    try:
        if path.exists():
            return str(path if path.is_dir() else path.parent)
        # Deleted folder: the first missing step below an existing one was the project.
        missing = path
        while not missing.parent.exists():
            missing = missing.parent
        if missing.is_relative_to(home):
            if missing == path and path.suffix:
                missing = path.parent
            return None if _is_assistant_scratch(missing, home) else str(missing)
    except OSError:
        pass
    return canonical


def clear_project_cache() -> None:
    _locate_project_folder.cache_clear()


def normalize_repo_cwd(cwd: Optional[str]) -> Optional[str]:
    """Strip agent worktree suffixes and return a canonical parent path string."""
    raw = (cwd or "").strip()
    if not raw:
        return None
    cleaned = _WORKTREE_MARKER_RE.sub("", raw).rstrip("/")
    if not cleaned or cleaned == "/":
        return None
    for prefix in _TEMP_PREFIXES:
        if cleaned.startswith(prefix.rstrip("/")):
            return None
    return cleaned


def resolve_project_from_cwd(
    cwd: Optional[str],
    registered_projects: Optional[dict[str, tuple[str, str]]] = None,
) -> tuple[str, str, Optional[str]]:
    """Return ``(project_id, project_label, canonical_repo_path)`` for ``cwd``.

    ``registered_projects`` optionally maps canonical repo path -> ``(id, label)``.
    When no path is available or it points to a throwaway temp directory,
    returns ``("unattributed", "Unattributed", None)``.
    """
    canonical = normalize_repo_cwd(cwd)
    if not canonical:
        return ("unattributed", "Unattributed", None)

    if registered_projects:
        # Match exact or deepest parent repo registered in yourOS
        best_match: Optional[str] = None
        for reg_path in registered_projects:
            norm_reg = reg_path.rstrip("/")
            if canonical == norm_reg or canonical.startswith(norm_reg + "/"):
                if best_match is None or len(norm_reg) > len(best_match):
                    best_match = norm_reg
        if best_match is not None:
            pid, label = registered_projects[best_match]
            return (pid, label, best_match)

    folder = _locate_project_folder((cwd or "").strip(), str(Path.home()))
    if not folder:
        return ("unattributed", "Unattributed", None)

    label = Path(folder).name or folder
    short_hash = hashlib.sha1(folder.encode("utf-8")).hexdigest()[:10]
    return (f"repo-{short_hash}", label, folder)
