"""Agent undo router.

Lets the user inspect and safely undo the last commit made by a specific agent:
  GET  /api/agents/{name}/last-change  -> {commit_sha, message, files_changed, diff, diff_preview, repo_name}
  POST /api/agents/{name}/undo         <- {commit_sha, confirm: true} -> safe revert commit
"""

from __future__ import annotations

import asyncio
import re
import subprocess
from pathlib import Path
from typing import Any, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

import config
from services.secret_scanner import redact_secrets

router = APIRouter(tags=["agent-undo"])

# Optional test-override hook. When None (production default), repo resolution
# checks agent metadata first and then falls back to config.get_active_repo_path().
_REPO_ROOT: Optional[Path] = None

_SHA_RE = re.compile(r"^[0-9a-f]{7,40}$", re.IGNORECASE)
_MAX_DIFF_PREVIEW_CHARS = 12_000
_TRUNCATION_SUFFIX = "\n... (diff truncated)"


def _validate_sha(sha: str) -> None:
    if not _SHA_RE.match(sha):
        raise HTTPException(status_code=400, detail="Invalid commit SHA format.")


def _is_git_repo(path: Path) -> bool:
    """Return True when path is an existing directory with a .git directory or file."""
    git_marker = path / ".git"
    return path.is_dir() and (git_marker.is_dir() or git_marker.is_file())


def _get_agent_meta(agent_name: str) -> dict[str, Any]:
    """Return recorded metadata for *agent_name* if available, else empty dict."""
    try:
        from routers import agents as agents_router

        canonical = agent_name
        resolver = getattr(agents_router, "_resolve_agent_name", None)
        if callable(resolver):
            resolved = resolver(agent_name)
            if isinstance(resolved, str) and resolved:
                canonical = resolved
        meta = agents_router.agent_metadata.get(canonical) or agents_router.agent_metadata.get(agent_name)
        return dict(meta) if isinstance(meta, dict) else {}
    except Exception:
        return {}


def _resolve_agent_repo_root(agent_name: str) -> Path:
    """Resolve the git repository root for *agent_name*.

    Priority:
      1. Recorded repo_path or project_path in agent metadata (if existing git repo).
      2. Module-level _REPO_ROOT override (used by legacy test monkeypatching).
      3. Active repo path from config.get_active_repo_path().
    """
    meta = _get_agent_meta(agent_name)
    for key in ("repo_path", "project_path"):
        raw = meta.get(key)
        if isinstance(raw, str) and raw.strip():
            try:
                candidate = Path(raw.strip()).expanduser().resolve()
                if _is_git_repo(candidate):
                    return candidate
            except OSError:
                continue

    if _REPO_ROOT is not None:
        return Path(_REPO_ROOT)

    return config.get_active_repo_path()


def _extract_recorded_commit_sha(meta: dict[str, Any]) -> Optional[str]:
    """Return a recorded commit SHA from agent metadata or receipt if present."""
    for key in ("commit_sha", "merged_sha", "last_commit_sha", "commit", "head_sha"):
        val = meta.get(key)
        if isinstance(val, str) and _SHA_RE.match(val.strip()):
            return val.strip()

    for nested_key in ("receipt", "git_receipt"):
        receipt = meta.get(nested_key)
        if not isinstance(receipt, dict):
            continue
        for key in ("commit_sha", "sha", "merged_sha", "last_commit_sha"):
            val = receipt.get(key)
            if isinstance(val, str) and _SHA_RE.match(val.strip()):
                return val.strip()
        commits = receipt.get("commits")
        if isinstance(commits, list):
            for item in commits:
                if isinstance(item, dict):
                    sha = item.get("sha") or item.get("commit_sha")
                    if isinstance(sha, str) and _SHA_RE.match(sha.strip()):
                        return sha.strip()
                elif isinstance(item, str) and _SHA_RE.match(item.strip()):
                    return item.strip()

    return None


def _run_git(args: list[str], cwd: Path, timeout: int = 15) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        capture_output=True,
        text=True,
        timeout=timeout,
        cwd=str(cwd),
    )


def _verify_commit_in_repo(sha: str, repo: Path) -> Optional[str]:
    """Resolve *sha* to its full 40-char commit hash if it exists in *repo*."""
    result = _run_git(["rev-parse", "--verify", "--quiet", f"{sha}^{{commit}}"], repo)
    if result.returncode != 0:
        return None
    resolved = result.stdout.strip().splitlines()[0] if result.stdout.strip() else ""
    return resolved if _SHA_RE.match(resolved) else None


def _is_merge_commit(repo: Path, sha: str) -> Optional[bool]:
    """Return True if *sha* has more than one parent, False if single/root, None if missing."""
    parents = _run_git(["rev-list", "--parents", "-n", "1", sha], repo)
    if parents.returncode != 0 or not parents.stdout.strip():
        return None
    parts = parents.stdout.strip().split()
    return len(parts) > 2


def _cap_preview(text: str, max_chars: int = _MAX_DIFF_PREVIEW_CHARS) -> str:
    if len(text) <= max_chars:
        return text
    cutoff = max(0, max_chars - len(_TRUNCATION_SUFFIX))
    return text[:cutoff] + _TRUNCATION_SUFFIX


def _build_diff_preview(
    repo: Path,
    sha: str,
    patch: Optional[str] = None,
    max_chars: int = _MAX_DIFF_PREVIEW_CHARS,
) -> str:
    """Build a bounded, secret-redacted stat + unified diff preview for *sha*."""
    stat_result = _run_git(["show", sha, "--stat", "--format="], repo)
    stat_text = stat_result.stdout.strip() if stat_result.returncode == 0 else ""

    if patch is None:
        patch_result = _run_git(["show", sha, "--format=", "-p"], repo)
        patch_text = patch_result.stdout.strip() if patch_result.returncode == 0 else ""
    else:
        patch_text = patch.strip()

    if stat_text and patch_text:
        combined = f"{stat_text}\n\n{patch_text}"
    else:
        combined = stat_text or patch_text

    if not combined:
        return ""

    redacted = redact_secrets(combined)
    return _cap_preview(redacted, max_chars=max_chars)


async def _find_last_agent_commit(name: str, repo: Path) -> Optional[str]:
    """Return the SHA of the most recent commit attributed to *name*.

    Checks recorded metadata/receipt commit SHA first, then falls back to
    --author (matches git user name) and --grep (searches commit message body).
    """
    meta = _get_agent_meta(name)
    recorded_sha = _extract_recorded_commit_sha(meta)
    if recorded_sha:
        verified = await asyncio.to_thread(_verify_commit_in_repo, recorded_sha, repo)
        if verified:
            return verified

    for flag, pattern in [("--author", name), ("--grep", name)]:
        result = await asyncio.to_thread(
            _run_git,
            ["log", "--all", "-1", "--format=%H", flag, pattern],
            repo,
        )
        sha = result.stdout.strip()
        if sha and _SHA_RE.match(sha):
            return sha
    return None


@router.get("/agents/{name}/last-change")
async def get_last_change(name: str):
    """Return the most recent commit made by *name*, with a safe diff preview."""
    repo = _resolve_agent_repo_root(name)
    sha = await _find_last_agent_commit(name, repo)
    if not sha:
        raise HTTPException(
            status_code=404,
            detail=f"No commits found for agent '{name}'.",
        )

    # Commit metadata
    meta = await asyncio.to_thread(
        _run_git,
        ["show", sha, "--no-patch", "--format=%s"],
        repo,
    )
    message = meta.stdout.strip().splitlines()[0] if meta.stdout.strip() else ""

    # Changed file list (--name-only, skip the empty first line)
    files_result = await asyncio.to_thread(
        _run_git,
        ["show", sha, "--name-only", "--format="],
        repo,
    )
    files_changed = [f for f in files_result.stdout.strip().splitlines() if f]

    # Full patch (secret-redacted) + bounded preview with stat header
    diff_result = await asyncio.to_thread(
        _run_git,
        ["show", sha, "--format=", "-p"],
        repo,
    )
    raw_diff = diff_result.stdout
    safe_diff = redact_secrets(raw_diff)
    diff_preview = await asyncio.to_thread(_build_diff_preview, repo, sha, raw_diff)

    return {
        "commit_sha": sha,
        "message": message,
        "files_changed": files_changed,
        "diff": safe_diff,
        "diff_preview": diff_preview,
        "repo_name": repo.name,
    }


class UndoRequest(BaseModel):
    commit_sha: str
    confirm: bool = False


@router.post("/agents/{name}/undo")
async def undo_last_change(name: str, body: UndoRequest):
    """Safely revert the specified commit, creating a new undo commit.

    Refuses to run when the working tree has uncommitted edits or the target
    is a merge commit. Automatically aborts git revert on conflicts so the
    working tree is never left half-reverted.
    """
    if not body.confirm:
        raise HTTPException(status_code=400, detail="confirm must be true to apply undo.")

    _validate_sha(body.commit_sha)
    repo = _resolve_agent_repo_root(name)

    # 1. Dirty working tree guard
    status_result = await asyncio.to_thread(_run_git, ["status", "--porcelain"], repo)
    if status_result.returncode != 0:
        raise HTTPException(
            status_code=409,
            detail="Cannot undo right now because this folder is not a valid git repository.",
        )
    if status_result.stdout.strip():
        raise HTTPException(
            status_code=409,
            detail=(
                "Cannot undo right now because this folder has uncommitted changes. "
                "Commit or stash your edits first so nothing gets overwritten."
            ),
        )

    # 2. Merge commit guard
    is_merge = await asyncio.to_thread(_is_merge_commit, repo, body.commit_sha)
    if is_merge is None:
        raise HTTPException(
            status_code=404,
            detail=f"Commit '{body.commit_sha}' was not found in this repository.",
        )
    if is_merge:
        raise HTTPException(
            status_code=409,
            detail="This change is a merge commit and cannot be safely undone with one click.",
        )

    # 3. Revert with automatic conflict abort
    result = await asyncio.to_thread(
        _run_git,
        ["revert", "--no-edit", body.commit_sha],
        repo,
        30,
    )
    if result.returncode != 0:
        await asyncio.to_thread(_run_git, ["revert", "--abort"], repo, 15)
        raise HTTPException(
            status_code=409,
            detail=(
                "Cannot safely undo this change because later edits conflict with it. "
                "The undo was cancelled and your files were left unchanged."
            ),
        )

    # Return the new revert commit SHA and bounded diff preview.
    head = await asyncio.to_thread(_run_git, ["rev-parse", "HEAD"], repo)
    revert_sha = head.stdout.strip()
    diff_preview = await asyncio.to_thread(_build_diff_preview, repo, revert_sha)

    return {
        "reverted": body.commit_sha,
        "revert_commit": revert_sha,
        "message": f"Change by agent '{name}' has been undone.",
        "diff_preview": diff_preview,
        "repo_name": repo.name,
    }
