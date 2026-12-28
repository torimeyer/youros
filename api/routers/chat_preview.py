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
from pathlib import Path
from urllib.parse import quote, unquote

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import FileResponse

from config import get_active_repo_path
from services.app_paths import get_transcripts_dir
from services.remote_access import remote_tools_allowed
from services.youros_paths import youros_home

router = APIRouter(tags=["chat-preview"])

MAX_TEXT_PREVIEW_BYTES = 512 * 1024  # 512 KB UTF-8 cap

_LINE_ANCHOR_RE = re.compile(r"#L\d+(?:-L?\d+)?$")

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


def _allowed_roots() -> list[Path]:
    """Return the strict list of resolved directories permitted for preview."""
    home = Path.home()
    candidates = [
        _get_workspace_root(),
        youros_home(),
        get_transcripts_dir(),
        home / ".claude",
        home / ".gemini" / "antigravity" / "brain",
        home / ".codex",
        home / "Desktop",
    ]
    roots: list[Path] = []
    for candidate in candidates:
        try:
            roots.append(candidate.resolve(strict=False))
        except OSError:
            continue
    return roots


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


def _resolve_preview_path(raw_path: str, *, binary_only: bool = False) -> Path:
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
    allowed = _allowed_roots()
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
    resolved = _resolve_preview_path(path, binary_only=False)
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
    resolved = _resolve_preview_path(path, binary_only=True)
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
