import asyncio
import base64
import os
import shutil
import socket
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Body, HTTPException, Query
from pydantic import BaseModel

from services import platform_helpers, recent_deletes
from services.pillar_store import pillar_store
from services.repo_identity import canonicalize_repo_path, detect_target_branch
from services.youros_paths import youros_home

router = APIRouter(tags=["projects"])

from config import PROJECT_ROOT, get_active_repo_path
from services import settings_store as settings_store_mod

# The working directory where the OS lives.
TORIOS_DIR = PROJECT_ROOT

# Hidden directories and known non-project entries to skip.
SKIP = {".git", ".ostk", ".vite", ".claude", ".DS_Store", "node_modules", "__pycache__"}

# Core yourOS application directories that must never be deleted when
# the projects root points at PROJECT_ROOT itself.
_CORE_APP_DIRS = {"api", "app", "ops", "scripts", "docs", "tests", "marketing"}


def _trash_dir() -> Path:
    """Return the Trash directory used for safe folder deletes, creating it if needed."""
    env_override = (os.environ.get("YOUROS_TRASH_DIR") or "").strip()
    if env_override:
        trash = Path(env_override).expanduser()
    elif sys.platform == "darwin":
        trash = Path.home() / ".Trash"
    else:
        trash = Path.home() / ".local" / "share" / "Trash" / "files"
    trash.mkdir(parents=True, exist_ok=True)
    return trash


def _move_project_to_trash(name: str) -> dict:
    """Validate and safely move a single top-level workspace folder to Trash."""
    if (
        not name
        or not name.strip()
        or "/" in name
        or "\\" in name
        or "\x00" in name
        or name in {".", ".."}
        or name.startswith(".")
        or name in SKIP
    ):
        raise HTTPException(
            status_code=400,
            detail=f"Invalid project folder name: {name!r}",
        )

    root = _projects_root().resolve()
    target = root / name

    if target.is_symlink():
        raise HTTPException(
            status_code=400,
            detail="Cannot move a symbolic link to Trash from Projects.",
        )

    if not target.exists() or not target.is_dir():
        raise HTTPException(
            status_code=404,
            detail=f"Project folder not found: {name}",
        )

    resolved_target = target.resolve()
    if resolved_target.parent != root:
        raise HTTPException(
            status_code=403,
            detail="Folder is outside the workspace root.",
        )

    app_root = Path(PROJECT_ROOT).resolve()
    active_root = Path(get_active_repo_path()).resolve()
    if resolved_target == app_root or resolved_target == active_root:
        raise HTTPException(
            status_code=409,
            detail="Cannot move the currently active repository to Trash. Switch to another folder first.",
        )

    if root == app_root and name in _CORE_APP_DIRS:
        raise HTTPException(
            status_code=409,
            detail="Cannot delete a core yourOS application folder.",
        )

    trash_dir = _trash_dir()
    dest = trash_dir / name
    if dest.exists() or dest.is_symlink():
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        candidate = trash_dir / f"{name}-{stamp}"
        counter = 1
        while candidate.exists() or candidate.is_symlink():
            candidate = trash_dir / f"{name}-{stamp}-{counter}"
            counter += 1
        dest = candidate

    try:
        shutil.move(str(target), str(dest))
    except OSError as exc:
        raise HTTPException(
            status_code=500,
            detail=f"Could not move folder to Trash: {exc}",
        )

    recent_deletes.record_id(f"project:{resolved_target}")
    return {
        "name": name,
        "original_path": str(target),
        "trash_path": str(dest),
    }


def _is_git_repo(path: Path) -> bool:
    """Return True when path is an existing directory containing a .git dir or worktree file."""
    try:
        if not path.is_dir():
            return False
        git_marker = path / ".git"
        return git_marker.is_dir() or git_marker.is_file()
    except OSError:
        return False


def _is_linked_git_worktree(path: Path) -> bool:
    """Return True when path is a secondary git worktree (its .git is a gitdir pointer file)."""
    try:
        git_marker = path / ".git"
        if not git_marker.is_file():
            return False
        content = git_marker.read_text(encoding="utf-8", errors="replace")
        return "gitdir:" in content and ("/worktrees/" in content or "\\worktrees\\" in content)
    except OSError:
        return False


_OSTK_SOCKET_PROBE_TIMEOUT_SECONDS = 0.25
_OSTK_INIT_TIMEOUT_SECONDS = 15.0
_OSTK_INIT_IMPORT_TIMEOUT_SECONDS = 120.0


def _probe_unix_socket(
    sock_path: Path, timeout: float = _OSTK_SOCKET_PROBE_TIMEOUT_SECONDS
) -> bool:
    """Return True only when sock_path is an actively listening AF_UNIX socket."""
    try:
        if not sock_path.exists():
            return False
    except OSError:
        return False

    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        sock.settimeout(timeout)
        sock.connect(str(sock_path))
        return True
    except OSError:
        return False
    finally:
        try:
            sock.close()
        except OSError:
            pass


def _cleanup_incomplete_ostk_dir(ostk_dir: Path, had_ostk_before: bool) -> None:
    """Remove an incomplete .ostk/ directory created during a failed init attempt."""
    if had_ostk_before:
        return
    try:
        if ostk_dir.is_dir() and not ostk_dir.is_symlink():
            shutil.rmtree(ostk_dir, ignore_errors=True)
        elif ostk_dir.exists() or ostk_dir.is_symlink():
            ostk_dir.unlink(missing_ok=True)
    except OSError:
        pass


def _ostk_repo_status(repo_dir: Path) -> dict:
    """Return .ostk/ directory and daemon socket readiness flags for a repository."""
    try:
        ostk_initialized = (repo_dir / ".ostk").is_dir()
    except OSError:
        ostk_initialized = False
    ostk_socket_live = (
        _probe_unix_socket(repo_dir / ".ostk" / "ostk.sock")
        if ostk_initialized
        else False
    )
    return {
        "ostk_initialized": ostk_initialized,
        "ostk_socket_live": ostk_socket_live,
    }


def _read_git_branch(repo_path: Path) -> Optional[str]:
    """Read the checked-out git branch directly from .git/HEAD without subprocesses."""
    git_marker = repo_path / ".git"
    try:
        if git_marker.is_dir():
            head_path = git_marker / "HEAD"
        elif git_marker.is_file():
            marker_text = git_marker.read_text(encoding="utf-8", errors="replace")
            gitdir_raw = ""
            for line in marker_text.splitlines():
                stripped = line.strip()
                if stripped.lower().startswith("gitdir:"):
                    gitdir_raw = stripped.split(":", 1)[1].strip()
                    break
            if not gitdir_raw:
                return None
            gitdir_path = Path(gitdir_raw)
            if not gitdir_path.is_absolute():
                gitdir_path = (repo_path / gitdir_path).resolve()
            head_path = gitdir_path / "HEAD"
        else:
            return None

        head_raw = head_path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return None

    if not head_raw:
        return None
    if head_raw.startswith("ref: refs/heads/"):
        return head_raw[len("ref: refs/heads/"):]
    if head_raw.startswith("ref: "):
        return head_raw[len("ref: "):]
    return head_raw[:7]


def _projects_root() -> Path:
    """Return the canonical projects directory.

    Priority: ~/myos > ~/.youros/projects > ~/.youros/projects > TORIOS_DIR.
    Rooting at ~/myos surfaces the user's peer folders (projects, files,
    observations) so all are reachable from one browser. Checked at request
    time so the user can rename the folder without a restart.
    """
    for candidate in [
        Path.home() / "myos",
        youros_home() / "projects",
        youros_home() / "projects",
    ]:
        if candidate.is_dir():
            return candidate
    return TORIOS_DIR


_SENSITIVE_DIR_PARTS = {".git", ".ostk", ".ssh"}


def _is_sensitive_path(resolved: Path) -> bool:
    """Return True when a resolved path points to a secret, credential, or VCS file."""
    parts_lower = [part.lower() for part in resolved.parts]
    if any(part in _SENSITIVE_DIR_PARTS for part in parts_lower):
        return True

    name_lower = resolved.name.lower()
    if name_lower == ".env" or name_lower.startswith(".env.") or name_lower.endswith(".env"):
        return True
    if name_lower.endswith(".key") or name_lower.endswith(".pem"):
        return True
    if name_lower == "settings.json":
        return True
    if name_lower.endswith(".json") and ("token" in name_lower or "credentials" in name_lower):
        return True
    return False


def _resolve_safe_path(relative_path: str) -> Path:
    """Resolve a path and ensure it stays within the projects root.

    Raises HTTPException 403 if the resolved path escapes the projects root.
    Raises HTTPException 404 if the path does not exist.
    """
    projects_root = _projects_root()
    workspace_root = projects_root.resolve()
    resolved = (projects_root / relative_path).resolve()
    if not resolved.is_relative_to(workspace_root):
        raise HTTPException(status_code=403, detail="Path is outside the workspace.")
    if not resolved.exists():
        raise HTTPException(status_code=404, detail="Path not found.")
    return resolved


def _resolve_readable_path(path_str: str) -> Path:
    """Resolve a path for read-only preview endpoints.

    Accepts the same two roots that ``GET /docs/recent`` emits:

    * Workspace-relative paths anchored under ``TORIOS_DIR``.
    * Absolute paths under ``~/myos/`` (the user's real workspace),
      ``~/.youros/files/`` (agent-output and Roadmap artifacts), or the
      legacy ``~/.youros/projects/`` location.

    This is intentionally broader than ``_resolve_safe_path`` because
    Recent Documents legitimately lists .md files from both locations,
    and every path that endpoint emits must be previewable.

    Raises HTTPException 403 if the resolved path escapes both roots or
    matches the sensitive-path denylist (traversal via ``..`` still trips
    this check because we resolve before comparing). Raises 404 if the
    path does not exist.
    """
    if not path_str:
        raise HTTPException(status_code=400, detail="Path is required.")

    workspace_root = TORIOS_DIR.resolve()
    active_repo_root = get_active_repo_path().resolve()
    myos_files_root = (youros_home() / "files").resolve()
    myos_projects_root = (youros_home() / "projects").resolve()
    myos_root = (Path.home() / "myos").resolve()

    incoming = Path(path_str)
    if incoming.is_absolute():
        resolved = incoming.resolve()
    else:
        resolved = (TORIOS_DIR / incoming).resolve()
        if not resolved.exists() and active_repo_root != workspace_root:
            alt = (active_repo_root / incoming).resolve()
            if alt.exists():
                resolved = alt

    allowed_roots = [
        workspace_root,
        active_repo_root,
        myos_files_root,
        myos_projects_root,
        myos_root,
    ]
    in_allowed_root = any(resolved.is_relative_to(root) for root in allowed_roots)
    if not in_allowed_root:
        raise HTTPException(
            status_code=403,
            detail="Path must live inside the workspace or ~/myos.",
        )
    if _is_sensitive_path(resolved):
        raise HTTPException(
            status_code=403,
            detail="Access to sensitive files is forbidden.",
        )
    if not resolved.exists():
        raise HTTPException(status_code=404, detail="Path not found.")
    return resolved


def _format_size(size_bytes: int) -> str:
    """Return a human-readable file size string."""
    if size_bytes < 1024:
        return f"{size_bytes} B"
    elif size_bytes < 1024 * 1024:
        return f"{size_bytes / 1024:.1f} KB"
    elif size_bytes < 1024 * 1024 * 1024:
        return f"{size_bytes / (1024 * 1024):.1f} MB"
    else:
        return f"{size_bytes / (1024 * 1024 * 1024):.1f} GB"


@router.get("/projects")
async def list_projects():
    projects = []

    projects_dir = _projects_root()
    if not projects_dir.exists():
        return {"projects": []}

    # Theme tags (spec S009 Track 0.2). Loaded once for the whole listing.
    project_pillars = pillar_store.get_all("projects")

    for entry in sorted(projects_dir.iterdir()):
        name = entry.name

        # Skip hidden dirs, files, and known non-project items
        if name.startswith(".") or name in SKIP:
            continue
        if not entry.is_dir():
            continue

        # Gather basic info about this directory
        has_git = (entry / ".git").is_dir()
        file_count = sum(1 for f in entry.iterdir() if not f.name.startswith("."))

        # Last modified time
        try:
            mtime = entry.stat().st_mtime
            last_modified = datetime.fromtimestamp(mtime, tz=timezone.utc).isoformat()
        except OSError:
            last_modified = None

        # Try to read a description from README or CLAUDE.md
        description = None
        for readme_name in ("README.md", "CLAUDE.md"):
            readme = entry / readme_name
            if readme.is_file():
                try:
                    text = readme.read_text(errors="replace").strip()
                    # Grab the first non-heading, non-empty, non-HTML line as a description
                    for line in text.splitlines():
                        stripped = line.strip()
                        if stripped and not stripped.startswith("#") and not stripped.startswith("<"):
                            description = stripped[:120]
                            break
                except OSError:
                    pass
                if description:
                    break

        # Detect project type by looking for common config files
        project_type = "folder"
        if (entry / "package.json").exists():
            project_type = "node"
        elif (entry / "requirements.txt").exists() or (entry / "pyproject.toml").exists():
            project_type = "python"
        elif (entry / "Cargo.toml").exists():
            project_type = "rust"
        elif (entry / "go.mod").exists():
            project_type = "go"

        projects.append({
            "name": name,
            "path": str(entry),
            "has_git": has_git,
            "file_count": file_count,
            "last_modified": last_modified,
            "description": description,
            "project_type": project_type,
            # Theme this project belongs to, or null when untagged.
            "pillar": project_pillars.get(name),
        })

    return {"projects": projects}


class ActiveRepoRequest(BaseModel):
    path: Optional[str] = None


class OstkInitRequest(BaseModel):
    path: Optional[str] = None
    import_existing: bool = False


class OpenFolderRequest(BaseModel):
    path: str


def _authorized_folder_roots() -> list[Path]:
    """Return resolved workspace and project roots authorized for opening in the OS file manager."""
    candidates: list[Path] = [
        TORIOS_DIR,
        Path.home() / "claude",
        Path.home() / "myos",
        Path.home() / "code",
        youros_home() / "projects",
        _projects_root(),
        get_active_repo_path(),
    ]
    saved_active = settings_store_mod.load_settings().get("active_repo_path")
    if isinstance(saved_active, str) and saved_active.strip():
        candidates.append(Path(saved_active.strip()).expanduser())

    roots: list[Path] = []
    seen: set[str] = set()
    for candidate in candidates:
        try:
            resolved = candidate.expanduser().resolve()
        except OSError:
            continue
        key = str(resolved)
        if key not in seen:
            seen.add(key)
            roots.append(resolved)
    return roots


def _resolve_authorized_folder(raw_path: str) -> Path:
    """Validate that raw_path resolves to an existing directory inside an authorized workspace root."""
    cleaned = (raw_path or "").strip()
    if not cleaned or "\x00" in cleaned:
        raise HTTPException(status_code=400, detail="A valid folder path is required.")
    try:
        resolved = Path(cleaned).expanduser().resolve()
    except (OSError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=f"Invalid folder path: {exc}")

    allowed_roots = _authorized_folder_roots()
    if not any(resolved.is_relative_to(root) for root in allowed_roots):
        raise HTTPException(
            status_code=403,
            detail="Folder is outside authorized workspace roots.",
        )

    if not resolved.exists():
        raise HTTPException(status_code=404, detail="Folder not found.")
    if not resolved.is_dir():
        raise HTTPException(status_code=400, detail="Path is not a directory.")

    return resolved


def _validate_git_repo_dir(raw_path: str) -> Path:
    """Resolve and validate that raw_path points to an existing git repository directory."""
    if "\x00" in raw_path:
        raise HTTPException(status_code=400, detail="Invalid repository path.")
    try:
        resolved = Path(raw_path).expanduser().resolve()
    except (OSError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=f"Invalid repository path: {exc}")

    if not resolved.exists():
        raise HTTPException(status_code=400, detail=f"Repository path does not exist: {resolved}")
    if not resolved.is_dir():
        raise HTTPException(status_code=400, detail=f"Repository path is not a directory: {resolved}")
    if not _is_git_repo(resolved):
        raise HTTPException(
            status_code=400,
            detail=f"Directory is not a git repository (missing .git): {resolved}",
        )
    return resolved


def _add_canonical_repo_fields(repos: list[dict]) -> None:
    """Tag each repo with its parent repository and that parent's default branch."""
    branches: dict[str, str] = {}
    for repo in repos:
        canonical = str(canonicalize_repo_path(repo["path"]))
        if canonical not in branches:
            branches[canonical] = detect_target_branch(canonical)
        repo["canonical_repo_path"] = canonical
        repo["target_branch"] = branches[canonical]


@router.get("/projects/repos")
async def list_git_repos():
    """Discover local git repositories across standard workspace roots."""
    active_path = get_active_repo_path()
    try:
        active_resolved = active_path.resolve()
    except OSError:
        active_resolved = active_path

    candidates: list[Path] = [TORIOS_DIR]
    scan_roots = [
        TORIOS_DIR,
        Path.home() / "claude",
        Path.home() / "myos",
        Path.home() / "code",
        youros_home() / "projects",
    ]
    for root in scan_roots:
        try:
            if not root.is_dir():
                continue
            for entry in sorted(root.iterdir(), key=lambda p: p.name.lower()):
                if entry.name.startswith(".") or entry.name in SKIP:
                    continue
                candidates.append(entry)
        except OSError:
            continue

    saved_active = settings_store_mod.load_settings().get("active_repo_path")
    if isinstance(saved_active, str) and saved_active.strip():
        candidates.append(Path(saved_active.strip()).expanduser())
    candidates.append(active_path)

    seen_paths: set[str] = set()
    repos: list[dict] = []
    torios_resolved_str = str(TORIOS_DIR.resolve())

    for candidate in candidates:
        try:
            resolved = candidate.resolve()
        except OSError:
            continue
        resolved_str = str(resolved)
        if resolved_str in seen_paths:
            continue
        if not _is_git_repo(resolved):
            continue
        if resolved != active_resolved and _is_linked_git_worktree(resolved):
            continue
        seen_paths.add(resolved_str)
        repos.append({
            "name": resolved.name,
            "path": resolved_str,
            "is_active": resolved == active_resolved,
            "branch": _read_git_branch(resolved),
            **_ostk_repo_status(resolved),
        })

    # May run git, so keep it off the event loop.
    await asyncio.to_thread(_add_canonical_repo_fields, repos)
    repos.sort(
        key=lambda r: (0 if r["path"] == torios_resolved_str else 1, r["name"].lower())
    )
    return {
        "repos": repos,
        "active_repo_path": str(active_path),
    }


@router.get("/projects/active-repo")
async def get_active_repo():
    """Return metadata and ostk readiness status for the currently active git repository."""
    effective = get_active_repo_path()
    try:
        resolved = effective.resolve()
    except OSError:
        resolved = effective
    return {
        "active_repo_path": str(effective),
        "name": resolved.name,
        "branch": _read_git_branch(resolved),
        **_ostk_repo_status(resolved),
    }


@router.post("/projects/active-repo")
async def set_active_repo(body: ActiveRepoRequest):
    """Select an active git repository or reset back to PROJECT_ROOT when path is empty/null."""
    from routers import sessions as sessions_router
    from services.ostk import invalidate_ttl_cache

    raw_path = (body.path or "").strip() if body.path is not None else ""
    if not raw_path:
        settings_store_mod.save_settings({"active_repo_path": None})
        invalidate_ttl_cache()
        sessions_router.reset_session_caches()
        effective = get_active_repo_path()
        try:
            effective_resolved = effective.resolve()
        except OSError:
            effective_resolved = effective
        try:
            from services.decisions_store import ensure_decisions_mirror
            await asyncio.to_thread(ensure_decisions_mirror, effective_resolved)
        except Exception:
            pass
        return {
            "active_repo_path": str(effective),
            "name": effective.name,
            **_ostk_repo_status(effective_resolved),
        }

    resolved = _validate_git_repo_dir(raw_path)

    settings_store_mod.save_settings({"active_repo_path": str(resolved)})
    invalidate_ttl_cache()
    sessions_router.reset_session_caches()
    effective = get_active_repo_path()
    try:
        effective_resolved = effective.resolve()
    except OSError:
        effective_resolved = effective
    try:
        from services.decisions_store import ensure_decisions_mirror
        await asyncio.to_thread(ensure_decisions_mirror, effective_resolved)
    except Exception:
        pass
    return {
        "active_repo_path": str(effective),
        "name": resolved.name,
        **_ostk_repo_status(effective_resolved),
    }


@router.post("/projects/open-folder")
async def open_project_folder(body: OpenFolderRequest):
    """Open an authorized project folder in the native OS file manager."""
    resolved = _resolve_authorized_folder(body.path)

    if sys.platform == "darwin":
        cmd = ["open", str(resolved)]
    elif sys.platform == "win32":
        cmd = ["explorer", str(resolved)]
    else:
        cmd = ["xdg-open", str(resolved)]

    try:
        subprocess.Popen(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except (OSError, FileNotFoundError) as exc:
        raise HTTPException(
            status_code=500,
            detail=f"Could not open folder in file manager: {exc}",
        )

    return {"opened": True, "path": str(resolved)}


@router.post("/projects/ostk-init")
async def init_ostk_repo(body: OstkInitRequest = Body(default_factory=OstkInitRequest)):
    """Initialize ostk inside a local git repository asynchronously via ostk init."""
    from routers import sessions as sessions_router
    from services.ostk import get_effective_root, invalidate_ttl_cache

    raw_path = (body.path or "").strip() if body.path is not None else ""
    if not raw_path:
        raw_path = str(get_effective_root())

    resolved = _validate_git_repo_dir(raw_path)
    ostk_dir = resolved / ".ostk"
    had_ostk_before = ostk_dir.exists() or ostk_dir.is_symlink()

    cmd = ["ostk", "init"]
    if body.import_existing:
        cmd.append("--import")
    timeout_seconds = (
        _OSTK_INIT_IMPORT_TIMEOUT_SECONDS
        if body.import_existing
        else _OSTK_INIT_TIMEOUT_SECONDS
    )

    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            cwd=str(resolved),
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
    except FileNotFoundError:
        raise HTTPException(
            status_code=503,
            detail="ostk binary is not installed or not found on PATH.",
        )

    try:
        stdout_bytes, stderr_bytes = await asyncio.wait_for(
            proc.communicate(),
            timeout=timeout_seconds,
        )
    except asyncio.TimeoutError:
        try:
            proc.kill()
            await proc.wait()
        except ProcessLookupError:
            pass
        _cleanup_incomplete_ostk_dir(ostk_dir, had_ostk_before)
        raise HTTPException(
            status_code=500,
            detail=f"ostk init timed out after {int(timeout_seconds)} seconds.",
        )

    stdout_text = (stdout_bytes or b"").decode("utf-8", errors="replace")
    stderr_text = (stderr_bytes or b"").decode("utf-8", errors="replace")

    if proc.returncode != 0:
        _cleanup_incomplete_ostk_dir(ostk_dir, had_ostk_before)
        summary = (stderr_text.strip() or stdout_text.strip() or "unknown error")[:400]
        raise HTTPException(
            status_code=500,
            detail=f"ostk init failed (exit {proc.returncode}): {summary}",
        )

    status = _ostk_repo_status(resolved)

    try:
        if resolved == get_effective_root().resolve():
            invalidate_ttl_cache()
            sessions_router.reset_session_caches()
    except OSError:
        pass

    try:
        from services.decisions_store import ensure_decisions_mirror
        await asyncio.to_thread(ensure_decisions_mirror, resolved)
    except Exception:
        pass

    return {
        "initialized": True,
        "path": str(resolved),
        "ostk_initialized": status["ostk_initialized"],
        "ostk_socket_live": status["ostk_socket_live"],
        "output": stdout_text.strip(),
    }


class ProjectPillarUpdate(BaseModel):
    # Theme name from the org pillars list. Null or blank clears the tag.
    pillar: Optional[str] = None


class BulkDeleteProjectsRequest(BaseModel):
    names: list[str]
    confirm: bool = False


@router.post("/projects/bulk-delete")
async def bulk_delete_projects(body: BulkDeleteProjectsRequest):
    """Safely move multiple workspace project folders into Trash."""
    if not body.confirm:
        raise HTTPException(
            status_code=400,
            detail="Confirmation required: set confirm=true to move folders to Trash.",
        )
    if not body.names:
        raise HTTPException(
            status_code=400,
            detail="Select at least one folder to move to Trash.",
        )

    seen: set[str] = set()
    unique_names: list[str] = []
    for raw_name in body.names:
        if raw_name in seen:
            continue
        seen.add(raw_name)
        unique_names.append(raw_name)
        if len(unique_names) >= 100:
            break

    deleted: list[dict] = []
    failed: list[dict] = []
    for folder_name in unique_names:
        try:
            deleted.append(_move_project_to_trash(folder_name))
        except HTTPException as exc:
            failed.append({"name": folder_name, "reason": exc.detail})

    return {
        "deleted": deleted,
        "failed": failed,
        "deleted_count": len(deleted),
        "failed_count": len(failed),
    }


@router.delete("/projects/{name}")
async def delete_project(
    name: str,
    confirm: bool = Query(False, description="Pass confirm=true to move this folder to Trash."),
):
    """Safely move a single workspace project folder into Trash."""
    if not confirm:
        raise HTTPException(
            status_code=400,
            detail="Confirmation required: pass confirm=true to move this folder to Trash.",
        )
    result = _move_project_to_trash(name)
    return {"deleted": True, **result}


@router.put("/projects/{name}/pillar")
async def set_project_pillar(name: str, body: ProjectPillarUpdate):
    """Tag a project with a theme, or clear the tag with null."""
    value = (body.pillar or "").strip() or None
    pillar_store.set("projects", name, value)
    return {"name": name, "pillar": value}


@router.get("/projects/browse")
async def browse_directory(path: str = Query("", description="Relative path within the workspace")):
    """List contents of a directory within the ToriOS workspace.

    Returns folders first (sorted), then files (sorted), each with metadata.
    """
    if not path:
        raise HTTPException(status_code=400, detail="Path parameter is required.")

    workspace_root = _projects_root().resolve()
    resolved = _resolve_safe_path(path)

    if not resolved.is_dir():
        raise HTTPException(status_code=400, detail="Path is not a directory.")

    folders = []
    files = []

    for entry in sorted(resolved.iterdir(), key=lambda e: e.name.lower()):
        name = entry.name

        # Skip hidden entries and known clutter
        if name.startswith(".") or name in SKIP:
            continue

        try:
            stat = entry.stat()
            mtime = datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).isoformat()
        except OSError:
            mtime = None

        if entry.is_dir():
            # Count visible items inside the folder
            try:
                item_count = sum(
                    1 for f in entry.iterdir()
                    if not f.name.startswith(".") and f.name not in SKIP
                )
            except OSError:
                item_count = 0

            folders.append({
                "name": name,
                "kind": "folder",
                "path": str(entry.relative_to(workspace_root)),
                "item_count": item_count,
                "size": None,
                "size_display": f"{item_count} items",
                "last_modified": mtime,
            })
        elif entry.is_file():
            try:
                size = stat.st_size
            except OSError:
                size = 0

            files.append({
                "name": name,
                "kind": "file",
                "path": str(entry.relative_to(workspace_root)),
                "item_count": None,
                "size": size,
                "size_display": _format_size(size),
                "last_modified": mtime,
            })

    # Build breadcrumb parts from the relative path
    rel = resolved.relative_to(workspace_root)
    breadcrumbs = []
    accumulated = Path()
    for part in rel.parts:
        accumulated = accumulated / part
        breadcrumbs.append({
            "name": part,
            "path": str(accumulated),
        })

    # Parent path (one level up), or empty string if at workspace root
    parent_path = str(rel.parent) if str(rel.parent) != "." else ""

    return {
        "current_path": str(rel),
        "parent_path": parent_path,
        "breadcrumbs": breadcrumbs,
        "entries": folders + files,
    }


class OpenFileRequest(BaseModel):
    path: str


@router.post("/projects/open-file")
async def open_file(request: OpenFileRequest):
    """Open a file using the system's default application.

    On macOS this uses the `open` command.
    """
    resolved = _resolve_safe_path(request.path)

    if not resolved.is_file():
        raise HTTPException(status_code=400, detail="Path is not a file.")

    if not platform_helpers.open_path(resolved):
        raise HTTPException(status_code=500, detail="Could not open file on this platform.")

    return {"status": "ok", "path": str(resolved)}


# File extensions recognized as text (viewable in the preview panel).
_TEXT_EXTENSIONS = {
    ".ts", ".tsx", ".js", ".jsx", ".py", ".md", ".json", ".html", ".css",
    ".toml", ".yaml", ".yml", ".txt", ".sh", ".zsh", ".bash", ".rs", ".go",
    ".cfg", ".ini", ".sql", ".xml", ".csv", ".lock", ".gitignore",
    ".dockerignore", ".editorconfig", ".prettierrc",
}

# File extensions recognized as images.
_IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".ico"}

# Maximum file size we will read as text (1 MB).
_MAX_TEXT_SIZE = 1_048_576


@router.get("/files/read")
async def read_file(path: str = Query(..., description="Relative path to the file")):
    """Read a file's content for in-app preview.

    Returns the file content (as text or base64-encoded data for images),
    its detected type, and its size in bytes.

    Accepts both workspace-relative paths and absolute paths under
    ``~/.youros/projects/``, matching every path that ``GET /docs/recent``
    returns. Any other location is rejected as out of scope.
    """
    resolved = _resolve_readable_path(path)

    if not resolved.is_file():
        raise HTTPException(status_code=400, detail="Path is not a file.")

    stat = resolved.stat()
    size = stat.st_size
    ext = resolved.suffix.lower()

    if ext in _TEXT_EXTENSIONS:
        if size > _MAX_TEXT_SIZE:
            return {
                "content": f"[File too large to preview: {_format_size(size)}]",
                "type": "text",
                "size": size,
            }
        try:
            content = resolved.read_text(errors="replace")
        except OSError as exc:
            raise HTTPException(status_code=500, detail=f"Could not read file: {exc}")
        return {"content": content, "type": "text", "size": size}

    if ext in _IMAGE_EXTENSIONS:
        if ext == ".svg":
            # SVG is text-based, return raw content
            try:
                content = resolved.read_text(errors="replace")
            except OSError as exc:
                raise HTTPException(status_code=500, detail=f"Could not read file: {exc}")
            return {"content": content, "type": "image", "size": size, "mime": "image/svg+xml"}
        else:
            # Binary image: return base64-encoded
            mime_map = {
                ".png": "image/png",
                ".jpg": "image/jpeg",
                ".jpeg": "image/jpeg",
                ".gif": "image/gif",
                ".webp": "image/webp",
                ".ico": "image/x-icon",
            }
            mime = mime_map.get(ext, "application/octet-stream")
            try:
                raw = resolved.read_bytes()
            except OSError as exc:
                raise HTTPException(status_code=500, detail=f"Could not read file: {exc}")
            encoded = base64.b64encode(raw).decode("ascii")
            return {
                "content": f"data:{mime};base64,{encoded}",
                "type": "image",
                "size": size,
                "mime": mime,
            }

    # Unknown / binary file type
    return {"content": None, "type": "binary", "size": size}


def _scan_recent_docs(limit: int) -> list[dict]:
    """Synchronously walk workspace and user doc roots for recent .md files."""
    workspace = TORIOS_DIR.resolve()
    md_files = []

    # Prune noisy trees early so the walk stays fast. Without .venv,
    # dist, build, and friends the workspace walk visited tens of
    # thousands of third-party files looking for .md files that were
    # never going to appear, stretching the /docs/recent response to
    # a couple of seconds on a fresh checkout. The Files widget polls
    # this endpoint, so every page landing paid the same cost.
    skip_dirs = {
        ".git", ".ostk", ".vite", ".claude", "node_modules", "__pycache__",
        ".DS_Store", "transcripts", "e2e-screenshots", "tools",
        ".venv", "venv", "dist", "build", ".next", ".turbo",
        ".pytest_cache", ".mypy_cache", ".ruff_cache", "coverage",
        "htmlcov", "releases", "adr", "agents",
    }

    def _collect(base: Path, path_builder) -> None:
        """Walk ``base`` and append .md file entries to ``md_files``.

        ``path_builder`` turns the absolute Path into the string the
        frontend will use for /files/read and preview links. For the
        workspace that is relative to TORIOS_DIR; for ~/.youros/files
        and ~/.youros/projects we emit the absolute path so the frontend
        is unambiguous.
        """
        if not base.exists() or not base.is_dir():
            return
        for root_str, dirs, files in os.walk(str(base)):
            dirs[:] = [d for d in dirs if d not in skip_dirs and not d.startswith(".")]
            for fname in files:
                if not fname.endswith(".md"):
                    continue
                fpath = Path(root_str) / fname
                try:
                    stat = fpath.stat()
                    mtime = stat.st_mtime
                    size = stat.st_size
                except OSError:
                    continue
                snippet = ""
                try:
                    text = fpath.read_text(errors="replace")
                    lines = []
                    raw_lines = text.splitlines()
                    # Skip YAML front matter so agent-output files don't
                    # surface "source: foo / template: bar" in previews.
                    # A front matter block opens with a literal "---" on
                    # its own line and closes with another "---".
                    start = 0
                    if raw_lines and raw_lines[0].strip() == "---":
                        for i in range(1, len(raw_lines)):
                            if raw_lines[i].strip() == "---":
                                start = i + 1
                                break
                    in_code_fence = False
                    for line in raw_lines[start:]:
                        stripped = line.strip()
                        if not stripped:
                            continue
                        # Skip fenced code blocks entirely.
                        if stripped.startswith("```"):
                            in_code_fence = not in_code_fence
                            continue
                        if in_code_fence:
                            continue
                        # Skip markdown headings and HR markers.
                        if stripped.startswith("#") or stripped.startswith("---"):
                            continue
                        # Skip structured-data lines. A Roadmap-style
                        # artifact may land roadmap.md as a JSON array of
                        # quarters, so Recent Docs was showing things
                        # like `"quarter": "Q3 2026", "theme": "..."`
                        # as the summary. Skip:
                        #  - braces / brackets (open and close)
                        #  - JSON property-ish lines: first char is `"`
                        #    AND the line contains `":` (a quoted key
                        #    followed by colon).
                        #  - comma-only lines.
                        if stripped[0] in "[]{}":
                            continue
                        if stripped.startswith('"') and '":' in stripped:
                            continue
                        if stripped in (",", "},", "],"):
                            continue
                        lines.append(stripped)
                        if len(lines) >= 3:
                            break
                    snippet = " ".join(lines)[:200]
                except OSError:
                    pass
                md_files.append({
                    "name": fname,
                    "path": path_builder(fpath),
                    "size": size,
                    "size_display": _format_size(size),
                    "last_modified": datetime.fromtimestamp(mtime, tz=timezone.utc).isoformat(),
                    "mtime": mtime,
                    "snippet": snippet,
                })

    # Primary source: workspace repo. Paths are relative so the Files
    # page can render them with its existing tree navigation.
    _collect(workspace, lambda p: str(p.relative_to(workspace)))

    # Secondary sources: ~/.youros/files (agent outputs + Roadmap's
    # roadmap.md, written by the /complete hook) and the legacy
    # ~/.youros/projects. Both live outside the repo so a `git pull` can
    # never clobber them. Paths are absolute so the frontend knows to
    # read them via the raw endpoint.
    from services.settings_store import settings_store as _ss
    _projects_dir_cfg = _ss.get("projects_dir")
    _projects_secondary = (
        Path(str(_projects_dir_cfg)).expanduser().resolve()
        if _projects_dir_cfg
        else (youros_home() / "projects").resolve()
    )
    seen_secondary: set = set()
    for secondary in (
        (youros_home() / "files").resolve(),
        _projects_secondary,
    ):
        if secondary in seen_secondary:
            continue
        seen_secondary.add(secondary)
        if secondary.exists() and secondary != workspace:
            _collect(secondary, lambda p: str(p))

    md_files.sort(key=lambda f: f["mtime"], reverse=True)
    result = md_files[:limit]
    for f in result:
        del f["mtime"]
    return result


@router.get("/docs/recent")
async def recent_docs(limit: int = Query(10, ge=1, le=50, description="Max files to return")):
    """Return the most recently modified .md files across the workspace.

    Walks the workspace recursively, skipping hidden dirs and known clutter.
    Also includes .md files living under ``~/.youros/files/`` (agent-output
    artifacts and the Roadmap template's roadmap.md) and the legacy
    ``~/.youros/projects/`` location so template and agent outputs appear
    alongside repo docs. Returns files sorted
    newest-first with a short preview snippet.
    """
    files = await asyncio.to_thread(_scan_recent_docs, limit)
    return {"files": files}


@router.delete("/docs/recent")
async def delete_recent_doc(path: str = Query(..., description="Path of the .md file to delete")):
    """Delete a single .md file from Recent Documents.

    Only .md files living inside the workspace (``TORIOS_DIR``),
    ``~/.youros/files/``, or the legacy ``~/.youros/projects/`` are deletable.
    Any other path, or any attempt to traverse out of those roots via
    ``..``, is rejected with 400. Paths for workspace files are expected
    relative to ``TORIOS_DIR``. Paths for ``~/.youros/files`` and
    ``~/.youros/projects`` files are expected as absolute paths, matching
    how ``GET /docs/recent`` emits them.
    """
    if not path:
        raise HTTPException(status_code=400, detail="Path is required.")

    workspace_root = TORIOS_DIR.resolve()
    myos_files_root = (youros_home() / "files").resolve()
    myos_projects_root = (youros_home() / "projects").resolve()
    myos_root = (Path.home() / "myos").resolve()

    incoming = Path(path)
    # Accept either an absolute path (~/.youros/files/... or
    # ~/.youros/projects/...) or a path
    # relative to the workspace. Anchor relative paths to the workspace
    # before resolving so "../" tricks still land outside the root and
    # trip the safety check below.
    if incoming.is_absolute():
        resolved = incoming.resolve()
    else:
        resolved = (TORIOS_DIR / incoming).resolve()

    # Path must live under one of the allowed roots. Using
    # Path.is_relative_to keeps the check symlink-aware via the
    # earlier resolve() call.
    allowed_roots = [workspace_root, myos_files_root, myos_projects_root, myos_root]
    in_allowed_root = any(
        resolved == root or str(resolved).startswith(str(root) + os.sep)
        for root in allowed_roots
    )
    if not in_allowed_root:
        raise HTTPException(
            status_code=400,
            detail="Path must live inside the workspace or ~/myos.",
        )

    # Only .md files are deletable through this endpoint. This keeps
    # the surface area small and matches what /docs/recent returns.
    if resolved.suffix.lower() != ".md":
        raise HTTPException(
            status_code=400,
            detail="Only .md files can be deleted through this endpoint.",
        )

    if not resolved.exists():
        raise HTTPException(status_code=404, detail="File not found.")
    if not resolved.is_file():
        raise HTTPException(status_code=400, detail="Path is not a file.")

    try:
        resolved.unlink()
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"Could not delete file: {exc}")

    # Tombstone the deleted doc so any agent or automation that tries to
    # re-write the same file in the next five minutes gets blocked at the
    # tasks layer. Matches the pattern used by every other DELETE endpoint
    # (files, tasks, workflows, drive, shares, etc). Without this record,
    # a fleet that just finished can immediately recreate the artifact the
    # user just deleted, causing "ghost row" resurrection on Recent Docs.
    recent_deletes.record_id(f"doc:{resolved}")

    return {"ok": True, "path": str(resolved)}
