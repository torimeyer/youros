"""Optional local Playwright UI screenshot capture for the review gate.

Captures commit-scoped screenshots under ``~/.youros/reviews/<key>/<sha>/screenshots/``.
When the worktree contains a built static directory (``app/dist`` or ``dist``),
serves that exact commit read-only on an ephemeral loopback port; otherwise uses
the validated loopback ``review_gate_preview_url`` and labels provenance clearly.
"""
from __future__ import annotations

import functools
import http.server
import json
import logging
import os
import re
import shutil
import socketserver
import subprocess
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from services.review_gate import review_key, reviews_dir
from services.settings_store import validate_review_gate_preview_url

logger = logging.getLogger(__name__)

_UI_EXTENSIONS: frozenset[str] = frozenset({
    ".tsx",
    ".jsx",
    ".css",
    ".scss",
    ".html",
    ".vue",
    ".svelte",
})
_SAFE_PNG_RE = re.compile(r"^[a-zA-Z0-9._-]+\.png$")
_SAFE_SHA_PREFIX_RE = re.compile(r"^[0-9a-f]{7,40}$")
_MAX_COMMIT_DIRS_PER_BRANCH = 3
_CAPTURE_TIMEOUT_SECONDS = 30


def _repo_root_for_scripts() -> Path:
    return Path(__file__).resolve().parents[2]


def _capture_script_path() -> Path:
    return _repo_root_for_scripts() / "scripts" / "capture-review-preview.mjs"


def is_playwright_available() -> bool:
    """Return True if node, the capture script, and app/node_modules/playwright exist."""
    if not shutil.which("node"):
        return False
    script = _capture_script_path()
    if not script.exists():
        return False
    pw_pkg = _repo_root_for_scripts() / "app" / "node_modules" / "playwright" / "package.json"
    return pw_pkg.exists()


def has_ui_changes(changed_files: list[str]) -> bool:
    for rel in changed_files or []:
        suffix = Path(rel).suffix.lower()
        if suffix in _UI_EXTENSIONS:
            return True
    return False


def _commit_screenshots_dir(repo_path: str | Path, branch_name: str, head_sha: str) -> Path:
    key = review_key(repo_path, branch_name)
    sha_prefix = head_sha.strip()[:12]
    return reviews_dir() / key / sha_prefix / "screenshots"


def _prune_old_screenshot_dirs(branch_dir: Path, keep_sha_prefix: str) -> None:
    if not branch_dir.exists() or not branch_dir.is_dir():
        return
    commit_dirs = [
        p for p in branch_dir.iterdir()
        if p.is_dir() and not p.is_symlink() and _SAFE_SHA_PREFIX_RE.match(p.name)
    ]
    if len(commit_dirs) <= _MAX_COMMIT_DIRS_PER_BRANCH:
        return
    commit_dirs.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    kept = 0
    for d in commit_dirs:
        if d.name == keep_sha_prefix or kept < _MAX_COMMIT_DIRS_PER_BRANCH:
            kept += 1
            continue
        shutil.rmtree(d, ignore_errors=True)


class _QuietStaticHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args) -> None:
        return


def _start_ephemeral_static_server(static_dir: Path) -> tuple[socketserver.TCPServer, int, threading.Thread]:
    handler = functools.partial(_QuietStaticHandler, directory=str(static_dir))
    httpd = socketserver.TCPServer(("127.0.0.1", 0), handler)
    port = int(httpd.server_address[1])
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    return httpd, port, thread


def _find_worktree_static_dir(worktree_path: Optional[Path]) -> Optional[Path]:
    if worktree_path is None or not worktree_path.exists():
        return None
    for candidate in (worktree_path / "app" / "dist", worktree_path / "dist"):
        if candidate.is_dir() and (candidate / "index.html").is_file():
            return candidate
    return None


def capture_review_previews(
    *,
    repo_path: str | Path,
    branch_name: str,
    head_sha: str,
    worktree_path: Optional[Path] = None,
    preview_url: str = "",
    changed_files: Optional[list[str]] = None,
) -> tuple[list[dict], str]:
    """Capture local desktop + mobile screenshots for UI changes.

    Returns ``(previews_list, preview_status)`` where ``preview_status`` is one of
    ``captured``, ``skipped_no_ui_changes``, ``unavailable``, or ``failed``.
    Never raises so screenshot errors never break code review.
    """
    if changed_files is not None and not has_ui_changes(changed_files):
        return [], "skipped_no_ui_changes"

    if not is_playwright_available():
        return [], "unavailable"

    validated_url = ""
    if preview_url and preview_url.strip():
        try:
            validated_url = validate_review_gate_preview_url(preview_url)
        except ValueError:
            return [], "failed"

    static_dir = _find_worktree_static_dir(worktree_path)
    httpd: Optional[socketserver.TCPServer] = None
    verified_commit = False
    target_url = validated_url

    if static_dir is not None:
        try:
            httpd, port, _thread = _start_ephemeral_static_server(static_dir)
            target_url = f"http://127.0.0.1:{port}/"
            verified_commit = True
        except OSError:
            httpd = None

    if not target_url:
        return [], "unavailable"

    out_dir = _commit_screenshots_dir(repo_path, branch_name, head_sha)
    out_dir.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(out_dir.parent, 0o700)
        os.chmod(out_dir, 0o700)
    except OSError:
        pass

    node_bin = shutil.which("node") or "node"
    script = _capture_script_path()
    try:
        res = subprocess.run(
            [node_bin, str(script), "--url", target_url, "--out-dir", str(out_dir)],
            capture_output=True,
            text=True,
            timeout=_CAPTURE_TIMEOUT_SECONDS,
            stdin=subprocess.DEVNULL,
        )
    except Exception as exc:
        logger.warning("review_preview.capture_error err=%s", exc)
        return [], "failed"
    finally:
        if httpd is not None:
            try:
                httpd.shutdown()
                httpd.server_close()
            except Exception:
                pass

    if res.returncode != 0:
        logger.warning("review_preview.capture_nonzero rc=%s stderr=%s", res.returncode, res.stderr[:300])
        return [], "failed"

    try:
        parsed = json.loads(res.stdout.strip() or "{}")
    except json.JSONDecodeError:
        return [], "failed"

    captured_at = datetime.now(timezone.utc).isoformat()
    previews: list[dict] = []
    for item in parsed.get("captured") or []:
        fname = str(item.get("filename") or "").strip()
        if not _SAFE_PNG_RE.match(fname):
            continue
        file_path = out_dir / fname
        if not file_path.is_file() or file_path.is_symlink():
            continue
        previews.append(
            {
                "filename": fname,
                "viewport": str(item.get("viewport") or fname),
                "url": str(item.get("url") or target_url),
                "commit_sha": head_sha,
                "captured_at": captured_at,
                "verified_commit": verified_commit,
            }
        )

    _prune_old_screenshot_dirs(out_dir.parent.parent, head_sha.strip()[:12])
    return previews, ("captured" if previews else "failed")


def resolve_registered_screenshot_path(
    *,
    record: dict,
    commit_prefix: str,
    filename: str,
) -> Optional[Path]:
    """Validate and return a safe registered PNG path (rejects symlinks and traversal)."""
    if not _SAFE_SHA_PREFIX_RE.match(commit_prefix or ""):
        return None
    if not _SAFE_PNG_RE.match(filename or ""):
        return None

    # Only serve files explicitly registered on a round of this branch's review record.
    registered = False
    for rnd in record.get("rounds") or []:
        for p in rnd.get("previews") or []:
            sha = str(p.get("commit_sha") or "")
            if sha.startswith(commit_prefix) and p.get("filename") == filename:
                registered = True
                break
        if registered:
            break
    if not registered:
        return None

    base_reviews = reviews_dir().resolve()
    key = review_key(record["repo_path"], record["branch_name"])
    branch_dir = reviews_dir() / key
    commit_dir = branch_dir / commit_prefix
    shots_dir = commit_dir / "screenshots"
    target = shots_dir / filename

    for node in (branch_dir, commit_dir, shots_dir, target):
        if node.is_symlink():
            return None

    try:
        resolved = target.resolve(strict=True)
        resolved.relative_to(base_reviews)
    except (OSError, ValueError):
        return None
    if not resolved.is_file():
        return None
    return resolved
