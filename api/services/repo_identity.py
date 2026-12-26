"""Canonical git repository identity, worktree deduplication, and path validation."""

from __future__ import annotations

import hashlib
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Optional


@dataclass
class RepoIdentity:
    """Resolved identity for a git repository or one of its worktrees."""

    project_id: str
    project_label: str
    canonical_repo_path: str
    worktree_path: Optional[str]
    target_branch: str


def is_git_repo(path: Path) -> bool:
    """Return True when path is an existing directory containing a .git dir or file."""
    try:
        target = Path(path)
        if not target.is_dir():
            return False
        git_marker = target / ".git"
        return git_marker.is_dir() or git_marker.is_file()
    except OSError:
        return False


def _parse_gitdir_file(repo_path: Path) -> Optional[Path]:
    """Parse a worktree .git file and resolve back to the canonical parent repo root."""
    git_marker = repo_path / ".git"
    try:
        marker_text = git_marker.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None

    gitdir_raw = ""
    for line in marker_text.splitlines():
        stripped = line.strip()
        if stripped.lower().startswith("gitdir:"):
            gitdir_raw = stripped.split(":", 1)[1].strip()
            break
    if not gitdir_raw:
        return None

    try:
        gitdir_path = Path(gitdir_raw).expanduser()
        if not gitdir_path.is_absolute():
            gitdir_path = (repo_path / gitdir_path).resolve()
        else:
            gitdir_path = gitdir_path.resolve()
    except OSError:
        return None

    # Linked worktrees carry a commondir file pointing at the parent .git directory.
    commondir_file = gitdir_path / "commondir"
    try:
        if commondir_file.is_file():
            common_raw = commondir_file.read_text(encoding="utf-8", errors="replace").strip()
            if common_raw:
                common_path = Path(common_raw).expanduser()
                if not common_path.is_absolute():
                    common_path = (gitdir_path / common_path).resolve()
                else:
                    common_path = common_path.resolve()
                if common_path.name == ".git" and common_path.is_dir():
                    return common_path.parent.resolve()
    except OSError:
        pass

    # Structural fallback for .git/worktrees/<name> pointers without a commondir file.
    if (
        gitdir_path.parent.name == "worktrees"
        and gitdir_path.parent.parent.name == ".git"
    ):
        try:
            return gitdir_path.parent.parent.parent.resolve()
        except OSError:
            return None

    return None


def canonicalize_repo_path(raw_path: str | Path) -> Path:
    """Resolve symlinks and map any git worktree back to its canonical parent repo root."""
    resolved = Path(raw_path).expanduser().resolve()
    git_marker = resolved / ".git"

    try:
        if git_marker.is_dir():
            return resolved
        if git_marker.is_file():
            parsed = _parse_gitdir_file(resolved)
            if parsed is not None:
                return parsed
    except OSError:
        pass

    if resolved.is_dir():
        try:
            proc = subprocess.run(
                ["git", "-C", str(resolved), "rev-parse", "--git-common-dir"],
                capture_output=True,
                text=True,
                timeout=3,
                check=False,
            )
            if proc.returncode == 0:
                common_raw = (proc.stdout or "").strip()
                if common_raw:
                    common_dir = Path(common_raw).expanduser()
                    if not common_dir.is_absolute():
                        common_dir = (resolved / common_dir).resolve()
                    else:
                        common_dir = common_dir.resolve()
                    if common_dir.name == ".git":
                        return common_dir.parent.resolve()
        except (OSError, subprocess.SubprocessError):
            pass

    return resolved


def compute_project_id(canonical_repo_path: str | Path) -> str:
    """Compute the deterministic Usage-ledger project ID for a canonical repository path."""
    resolved_str = str(Path(canonical_repo_path).expanduser().resolve())
    digest = hashlib.sha1(resolved_str.encode("utf-8")).hexdigest()[:10]
    return f"repo-{digest}"


def _read_packed_head_refs(git_dir: Path) -> set[str]:
    """Return local branch names present in .git/packed-refs."""
    packed_file = git_dir / "packed-refs"
    branches: set[str] = set()
    try:
        if not packed_file.is_file():
            return branches
        for line in packed_file.read_text(encoding="utf-8", errors="replace").splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#") or stripped.startswith("^"):
                continue
            parts = stripped.split()
            if len(parts) >= 2 and parts[1].startswith("refs/heads/"):
                branches.add(parts[1][len("refs/heads/"):])
    except OSError:
        return set()
    return branches


def detect_target_branch(canonical_repo_path: str | Path) -> str:
    """Detect a repository's default target branch cleanly without raising."""
    try:
        repo = canonicalize_repo_path(canonical_repo_path)
    except OSError:
        return "main"

    git_dir = repo / ".git"

    # 1. Fast file read of .git/refs/remotes/origin/HEAD
    origin_head_file = git_dir / "refs" / "remotes" / "origin" / "HEAD"
    try:
        if origin_head_file.is_file():
            raw = origin_head_file.read_text(encoding="utf-8", errors="replace").strip()
            if raw.startswith("ref: refs/remotes/origin/"):
                branch = raw[len("ref: refs/remotes/origin/"):].strip()
                if branch:
                    return branch
            elif raw.startswith("ref: "):
                branch = raw[len("ref: "):].strip()
                if branch.startswith("origin/"):
                    branch = branch[len("origin/"):]
                if branch:
                    return branch
    except OSError:
        pass

    # 2. Subprocess fallback for symbolic origin/HEAD (for example, in packed-refs)
    if repo.is_dir():
        try:
            proc = subprocess.run(
                ["git", "-C", str(repo), "symbolic-ref", "--short", "refs/remotes/origin/HEAD"],
                capture_output=True,
                text=True,
                timeout=3,
                check=False,
            )
            if proc.returncode == 0:
                branch = (proc.stdout or "").strip()
                if branch.startswith("origin/"):
                    branch = branch[len("origin/"):]
                if branch:
                    return branch
        except (OSError, subprocess.SubprocessError):
            pass

    # 3. Local main or master branch in loose refs or packed-refs
    heads_dir = git_dir / "refs" / "heads"
    for candidate in ("main", "master"):
        try:
            if (heads_dir / candidate).is_file():
                return candidate
        except OSError:
            pass

    packed_heads = _read_packed_head_refs(git_dir)
    for candidate in ("main", "master"):
        if candidate in packed_heads:
            return candidate

    # 4. Current HEAD branch
    head_file = git_dir / "HEAD"
    try:
        if head_file.is_file():
            head_raw = head_file.read_text(encoding="utf-8", errors="replace").strip()
            if head_raw.startswith("ref: refs/heads/"):
                branch = head_raw[len("ref: refs/heads/"):].strip()
                if branch:
                    return branch
    except OSError:
        pass

    return "main"


def resolve_repo_identity(raw_path: str | Path) -> RepoIdentity:
    """Resolve full canonical identity metadata for a repository or worktree path."""
    resolved = Path(raw_path).expanduser().resolve()
    canonical = canonicalize_repo_path(resolved)
    worktree_path = str(resolved) if resolved != canonical else None
    return RepoIdentity(
        project_id=compute_project_id(canonical),
        project_label=canonical.name,
        canonical_repo_path=str(canonical),
        worktree_path=worktree_path,
        target_branch=detect_target_branch(canonical),
    )


def deduplicate_canonical_repos(repo_paths: list[str | Path]) -> list[dict]:
    """Collapse sibling and nested worktree paths into unique canonical repositories."""
    grouped: dict[str, dict] = {}
    worktree_sets: dict[str, set[str]] = {}

    for raw_path in repo_paths:
        try:
            resolved = Path(raw_path).expanduser().resolve()
        except (OSError, TypeError, ValueError):
            continue
        if not is_git_repo(resolved):
            continue

        identity = resolve_repo_identity(resolved)
        key = identity.canonical_repo_path
        if key not in grouped:
            grouped[key] = {
                "project_id": identity.project_id,
                "project_label": identity.project_label,
                "canonical_repo_path": identity.canonical_repo_path,
                "target_branch": identity.target_branch,
            }
            worktree_sets[key] = set()

        if identity.worktree_path is not None:
            worktree_sets[key].add(identity.worktree_path)

    results = [
        {
            **entry,
            "worktrees": sorted(worktree_sets[key]),
        }
        for key, entry in grouped.items()
    ]
    results.sort(key=lambda item: (item["project_label"].lower(), item["canonical_repo_path"]))
    return results


def _iter_discovered_repo_paths(discovered_repos: list[dict]) -> list[str]:
    """Extract candidate path strings from discovered repository records."""
    paths: list[str] = []
    for repo in discovered_repos:
        if not isinstance(repo, dict):
            continue
        for key in ("canonical_repo_path", "path"):
            val = repo.get(key)
            if isinstance(val, str) and val.strip():
                paths.append(val.strip())
        worktrees = repo.get("worktrees")
        if isinstance(worktrees, list):
            for wt in worktrees:
                if isinstance(wt, str) and wt.strip():
                    paths.append(wt.strip())
    return paths


def validate_authorized_repo(
    raw_path: str,
    discovered_repos: list[dict] | None = None,
) -> RepoIdentity:
    """Validate that raw_path is an existing git repository authorized for use."""
    if not isinstance(raw_path, str):
        raise ValueError("Invalid repository path.")
    candidate = raw_path.strip()
    if not candidate or "\x00" in raw_path:
        raise ValueError("Invalid repository path.")

    try:
        resolved = Path(candidate).expanduser().resolve()
    except (OSError, ValueError) as exc:
        raise ValueError(f"Invalid repository path: {exc}") from exc

    if not resolved.exists():
        raise ValueError(f"Repository path does not exist: {resolved}")
    if not resolved.is_dir():
        raise ValueError(f"Repository path is not a directory: {resolved}")
    if not is_git_repo(resolved):
        raise ValueError(f"Directory is not a git repository (missing .git): {resolved}")

    identity = resolve_repo_identity(resolved)
    canonical_path = Path(identity.canonical_repo_path)

    if discovered_repos is not None:
        authorized = False
        for rpath in _iter_discovered_repo_paths(discovered_repos):
            try:
                discovered_resolved = Path(rpath).expanduser().resolve()
            except (OSError, ValueError):
                continue
            if resolved == discovered_resolved or canonical_path == discovered_resolved:
                authorized = True
                break
            if is_git_repo(discovered_resolved):
                try:
                    discovered_canonical = canonicalize_repo_path(discovered_resolved)
                except OSError:
                    discovered_canonical = discovered_resolved
                if canonical_path == discovered_canonical:
                    authorized = True
                    break

        if not authorized:
            raise ValueError(
                "Target folder is not one of your discovered project repositories."
            )

    return identity
