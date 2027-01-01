"""Safe local file preview endpoints for the /chat right workspace pane.

Exposes two read-only endpoints under ``/api/chat/preview``:
- ``GET /api/chat/preview?path=<path>``: returns UTF-8 content for markdown/text
  files (capped at 512 KB) or metadata + ``raw_url`` for images, videos, and PDFs.
- ``GET /api/chat/preview/raw?path=<path>``: streams binary media (images, videos,
  PDFs) via Starlette ``FileResponse`` with native HTTP Range support.

Security invariants:
- Remote paired phones with ``view`` or ``interact`` permission are rejected with
  HTTP 403 (only local Mac and remote ``control`` devices may preview local files).
- Symlinks are resolved before allowlist evaluation; files outside the strict
  allowlist return HTTP 403.
- Secret/credential filenames and key extensions are unconditionally rejected
  with HTTP 403.
- Only explicitly allowlisted preview extensions are served; all others return
  HTTP 403.
"""

from __future__ import annotations

import asyncio
import os
import re
import time
from pathlib import Path
from urllib.parse import quote, unquote

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import FileResponse

from config import get_active_repo_path
from services.native_ai_tasks import discover_antigravity_artifacts
from services.app_paths import get_transcripts_dir
from services.remote_access import remote_tools_allowed
from services.youros_paths import youros_home

router = APIRouter(tags=["chat-preview"])

MAX_TEXT_PREVIEW_BYTES = 512 * 1024  # 512 KB UTF-8 cap

_LINE_ANCHOR_RE = re.compile(r"#L\d+(?:-L?\d+)?$")
_ANTIGRAVITY_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,128}$")
_ANTIGRAVITY_ARTIFACTS: tuple[tuple[str, str], ...] = (
    ("task.md", "Task"),
    ("implementation_plan.md", "Plan"),
)

_TEXT_KINDS: dict[str, str] = {
    ".md": "markdown",
    ".markdown": "markdown",
    ".txt": "text",
}

_BINARY_TYPES: dict[str, tuple[str, str]] = {
    ".png": ("image", "image/png"),
    ".jpg": ("image", "image/jpeg"),
    ".jpeg": ("image", "image/jpeg"),
    ".webp": ("image", "image/webp"),
    ".gif": ("image", "image/gif"),
    ".mp4": ("video", "video/mp4"),
    ".mov": ("video", "video/quicktime"),
    ".webm": ("video", "video/webm"),
    ".pdf": ("pdf", "application/pdf"),
}

_SECRET_SUBSTRINGS = (
    "secret",
    "credential",
    "token",
    "id_rsa",
    "id_ed25519",
)

_SECRET_EXTENSIONS = (".pem", ".key", ".p12")

_SECRET_EXACT_NAMES = frozenset(
    {
        "auth.json",
        "chatgpt_sign_in.json",
        "settings.json",
    }
)


def _require_local_or_control() -> None:
    """Block remote view/interact phones with HTTP 403, matching live_chats."""
    if not remote_tools_allowed():
        raise HTTPException(
            status_code=403,
            detail="Full control permission is required to preview local files.",
        )


def _get_workspace_root() -> Path:
    """Return the active workspace root, falling back to the current working directory."""
    try:
        return get_active_repo_path()
    except Exception:
        return Path(os.getcwd())


def _allowed_roots(extra_roots: list[Path] | None = None) -> list[Path]:
    """Return the strict list of resolved directories permitted for preview."""
    home = Path.home()
    yh = youros_home()
    candidates = [
        _get_workspace_root(),
        get_transcripts_dir(),
        yh / "plans",
        yh / "specs",
        yh / "research",
        home / ".claude",
        home / ".gemini" / "antigravity" / "brain",
        home / ".gemini" / "antigravity-cli" / "brain",
        home / ".codex",
    ]
    if extra_roots:
        candidates.extend(extra_roots)
    roots: list[Path] = []
    for candidate in candidates:
        try:
            roots.append(candidate.resolve(strict=False))
        except OSError:
            continue
    return roots


_REPO_PLAN_DIRS_TTL_SECONDS = 30.0
_repo_plan_dirs_cache: tuple[float, object, list[Path]] | None = None


def reset_preview_caches() -> None:
    """Clear in-memory preview caches (used by tests)."""
    global _repo_plan_dirs_cache
    _repo_plan_dirs_cache = None


async def _authorized_repo_plan_dirs() -> list[Path]:
    """Return validated ``plans/`` directories for all authorized local repositories."""
    global _repo_plan_dirs_cache
    from routers import projects as projects_router

    loader = projects_router.list_git_repos
    now = time.monotonic()
    cached = _repo_plan_dirs_cache
    if (
        cached is not None
        and cached[1] is loader
        and (now - cached[0]) < _REPO_PLAN_DIRS_TTL_SECONDS
    ):
        return list(cached[2])

    plan_dirs: list[Path] = []
    seen: set[str] = set()

    def _add_repo_root(repo_root: Path) -> None:
        try:
            resolved_root = repo_root.expanduser().resolve()
            plans_dir = (resolved_root / "plans").resolve()
        except OSError:
            return
        if not plans_dir.is_relative_to(resolved_root):
            return
        key = str(plans_dir)
        if key not in seen:
            seen.add(key)
            plan_dirs.append(plans_dir)

    succeeded = False
    try:
        repos_resp = await loader()
        succeeded = True
    except Exception:
        repos_resp = {}
    discovered = repos_resp.get("repos", []) if isinstance(repos_resp, dict) else []
    for repo in discovered:
        if not isinstance(repo, dict):
            continue
        for key in ("canonical_repo_path", "path"):
            rval = repo.get(key)
            if isinstance(rval, str) and rval.strip():
                _add_repo_root(Path(rval.strip()))
        for wt in repo.get("worktrees") or []:
            if isinstance(wt, str) and wt.strip():
                _add_repo_root(Path(wt.strip()))
    if succeeded:
        _repo_plan_dirs_cache = (time.monotonic(), loader, list(plan_dirs))
    return plan_dirs


def _is_secret_filename(path: Path) -> bool:
    """Return True when the path basename or directory matches the secret blocklist."""
    if any(part.lower() == ".ssh" for part in path.parts):
        return True
    name = path.name.lower()
    if name.startswith(".env") or name.endswith(".env"):
        return True
    if name in _SECRET_EXACT_NAMES:
        return True
    if any(name.endswith(ext) for ext in _SECRET_EXTENSIONS):
        return True
    if any(sub in name for sub in _SECRET_SUBSTRINGS):
        return True
    return False


def _normalize_input_path(raw_path: str) -> str:
    """Strip optional file:// scheme and #L... line anchors."""
    if not raw_path or "\x00" in raw_path:
        raise HTTPException(status_code=400, detail="Path is required.")

    cleaned = raw_path
    had_file_scheme = False
    if cleaned.startswith("file://"):
        cleaned = cleaned[len("file://") :]
        had_file_scheme = True

    cleaned = _LINE_ANCHOR_RE.sub("", cleaned)

    if had_file_scheme:
        cleaned = unquote(cleaned)

    if not cleaned or "\x00" in cleaned:
        raise HTTPException(status_code=400, detail="Invalid path.")

    return cleaned


def _resolve_preview_path(
    raw_path: str,
    *,
    binary_only: bool = False,
    extra_allowed_roots: list[Path] | None = None,
) -> Path:
    """Validate and resolve a local file path for chat preview endpoints."""
    _require_local_or_control()

    cleaned = _normalize_input_path(raw_path)
    incoming = Path(cleaned).expanduser()

    if incoming.is_absolute():
        resolved = incoming.resolve(strict=False)
    else:
        workspace_root = _get_workspace_root().resolve(strict=False)
        resolved = (workspace_root / incoming).resolve(strict=False)
        if (
            not resolved.exists()
            and incoming.parts
            and incoming.parts[0] == "transcripts"
        ):
            transcripts_candidate = (
                get_transcripts_dir().parent / incoming
            ).resolve(strict=False)
            if transcripts_candidate.exists():
                resolved = transcripts_candidate

    # 1. Strict allowlist check (after symlink resolution).
    allowed = _allowed_roots(extra_roots=extra_allowed_roots)
    if not any(resolved.is_relative_to(root) for root in allowed):
        raise HTTPException(
            status_code=403,
            detail="Path is outside allowed preview directories.",
        )

    # 2. Secret-file blocklist check (both resolved target and original name).
    if _is_secret_filename(resolved) or _is_secret_filename(incoming):
        raise HTTPException(
            status_code=403,
            detail="Access to sensitive or secret files is not allowed.",
        )

    # 3. Strict extension allowlist.
    ext = resolved.suffix.lower()
    if binary_only:
        if ext not in _BINARY_TYPES:
            raise HTTPException(status_code=403, detail="Unsupported preview file type")
    else:
        if ext not in _TEXT_KINDS and ext not in _BINARY_TYPES:
            raise HTTPException(status_code=403, detail="Unsupported preview file type")

    # 4. Existence and file type check.
    if not resolved.exists():
        raise HTTPException(status_code=404, detail="File not found.")
    if not resolved.is_file():
        raise HTTPException(status_code=400, detail="Path is not a file.")

    return resolved


async def _resolve_preview_path_with_repo_plans(
    raw_path: str,
    *,
    binary_only: bool = False,
) -> Path:
    """Resolve a preview path against static roots first, then authorized repo plans/."""
    try:
        return _resolve_preview_path(raw_path, binary_only=binary_only)
    except HTTPException as exc:
        if exc.status_code != 403 or exc.detail != "Path is outside allowed preview directories.":
            raise
    repo_plan_dirs = await _authorized_repo_plan_dirs()
    if not repo_plan_dirs:
        raise HTTPException(
            status_code=403,
            detail="Path is outside allowed preview directories.",
        )
    return _resolve_preview_path(
        raw_path,
        binary_only=binary_only,
        extra_allowed_roots=repo_plan_dirs,
    )


def _read_text_capped(path: Path) -> tuple[str, bool]:
    """Read up to MAX_TEXT_PREVIEW_BYTES of UTF-8 text from ``path``."""
    try:
        with path.open("rb") as f:
            raw = f.read(MAX_TEXT_PREVIEW_BYTES + 1)
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"Could not read file: {exc}") from exc

    truncated = len(raw) > MAX_TEXT_PREVIEW_BYTES
    if truncated:
        raw = raw[:MAX_TEXT_PREVIEW_BYTES]
    return raw.decode("utf-8", errors="replace"), truncated


@router.get("/chat/preview")
async def chat_preview(path: str = Query(..., description="Local file path or file:// URI")):
    """Return preview content for markdown/text or metadata for image/video/PDF files."""
    resolved = await _resolve_preview_path_with_repo_plans(path, binary_only=False)
    ext = resolved.suffix.lower()

    if ext in _TEXT_KINDS:
        content, truncated = await asyncio.to_thread(_read_text_capped, resolved)
        return {
            "kind": _TEXT_KINDS[ext],
            "name": resolved.name,
            "path": str(resolved),
            "content": content,
            "truncated": truncated,
        }

    kind, _mime = _BINARY_TYPES[ext]
    raw_url = f"/api/chat/preview/raw?path={quote(str(resolved), safe='')}"
    return {
        "kind": kind,
        "name": resolved.name,
        "path": str(resolved),
        "raw_url": raw_url,
    }


@router.get("/chat/preview/raw")
async def chat_preview_raw(path: str = Query(..., description="Local binary file path or file:// URI")):
    """Stream an allowlisted image, video, or PDF file with Range support."""
    resolved = await _resolve_preview_path_with_repo_plans(path, binary_only=True)
    ext = resolved.suffix.lower()
    _kind, mime = _BINARY_TYPES[ext]

    return FileResponse(
        path=resolved,
        media_type=mime,
        headers={
            "X-Content-Type-Options": "nosniff",
            "Content-Disposition": "inline",
        },
    )


@router.get("/chat/antigravity-artifacts")
async def chat_antigravity_artifacts(
    session_id: str = Query(..., description="Antigravity conversation session ID"),
    include_content: bool = Query(
        default=False,
        description="When true, include capped UTF-8 content and truncated flag inline for each artifact.",
    ),
):
    """Return user-facing files in either Antigravity app, with Task and Plan first."""
    _require_local_or_control()

    if not _ANTIGRAVITY_SESSION_ID_RE.fullmatch(session_id):
        raise HTTPException(status_code=400, detail="Invalid Antigravity session ID.")

    artifacts: list[dict[str, object]] = []
    labels = dict(_ANTIGRAVITY_ARTIFACTS)
    for store in ("antigravity", "antigravity-cli"):
        brain_root = (Path.home() / ".gemini" / store / "brain").resolve()
        session_dir = brain_root / session_id
        if session_dir.is_symlink():
            continue
        files = await asyncio.to_thread(discover_antigravity_artifacts, session_dir)
        for file in files:
            path = Path(file["path"])
            ext = path.suffix.lower()
            if _is_secret_filename(path) or not path.resolve().is_relative_to(session_dir):
                continue
            if ext not in _TEXT_KINDS and ext not in _BINARY_TYPES:
                continue
            item = {
                "path": str(path),
                "name": file["name"],
                "label": labels.get(file["name"], file["label"]),
                "kind": _TEXT_KINDS[ext] if ext in _TEXT_KINDS else _BINARY_TYPES[ext][0],
            }
            if include_content and ext in _TEXT_KINDS:
                item["content"], item["truncated"] = await asyncio.to_thread(_read_text_capped, path)
            artifacts.append(item)
    priority = {name: index for index, name in enumerate(labels)}
    artifacts.sort(key=lambda file: priority.get(file["name"], len(labels)))
    return {"artifacts": artifacts}
