"""Central configuration for the yourOS API.

In a git checkout, PROJECT_ROOT resolves to the repository root while
bundle-aware helpers in ``services.app_paths`` separate read-only bundled
assets, mutable engine state, and the user's active workspace folder when
running inside a signed macOS ``.app`` bundle.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Optional

from services.app_paths import (
    get_agents_bundle_dir,
    get_engine_ostk_dir,
    is_bundled_app,
    is_inside_app_bundle,
)
from services.youros_paths import youros_home

PROJECT_ROOT = Path(__file__).resolve().parent.parent
OSTK_DIR = get_engine_ostk_dir(PROJECT_ROOT)
AGENTS_DIR = get_agents_bundle_dir()

FRONTEND_URL_DEFAULT = "https://localhost:8000"
DEFAULT_LOCAL_API_PORT = 8000


def _has_git_marker(path: Path) -> bool:
    """Return True when path contains a .git directory or a worktree .git file."""
    git_entry = path / ".git"
    return git_entry.is_dir() or git_entry.is_file()


def _is_writable_workspace_dir(path: Path) -> bool:
    """Return True when path is an existing writable directory outside any .app bundle."""
    if is_inside_app_bundle(path):
        return False
    try:
        if not path.is_dir():
            return False
        st = path.stat()
        if (st.st_mode & 0o222) == 0:
            return False
        return os.access(path, os.W_OK)
    except OSError:
        return False


def _load_raw_settings_for_workspace() -> dict[str, Any]:
    """Load saved settings dict, honoring dynamic YOUROS_HOME overrides."""
    data: dict[str, Any] = {}
    try:
        from services import settings_store as _settings_store

        current_home = youros_home()
        dynamic_settings = current_home / "settings.json"
        if (
            current_home != _settings_store._YOUROS_HOME
            and _settings_store.SETTINGS_PATH == (_settings_store._YOUROS_HOME / "settings.json")
            and dynamic_settings.is_file()
        ):
            parsed = json.loads(dynamic_settings.read_text(encoding="utf-8"))
            if isinstance(parsed, dict):
                return parsed

        loaded = _settings_store.load_settings()
        if isinstance(loaded, dict):
            data.update(loaded)
        # load_settings() normalizes via Pydantic Settings schema, which may omit
        # extra keys like workspace_root written by workspace_bootstrap. Merge raw
        # JSON keys from SETTINGS_PATH (or dynamic_settings) so workspace_root works.
        raw_file = (
            Path(_settings_store.SETTINGS_PATH)
            if Path(_settings_store.SETTINGS_PATH).is_file()
            else dynamic_settings
        )
        if raw_file.is_file():
            raw_json = json.loads(raw_file.read_text(encoding="utf-8"))
            if isinstance(raw_json, dict):
                for key in ("active_repo_path", "workspace_root"):
                    if key in raw_json and not data.get(key):
                        data[key] = raw_json[key]
    except Exception:
        try:
            fallback_file = youros_home() / "settings.json"
            if fallback_file.is_file():
                parsed = json.loads(fallback_file.read_text(encoding="utf-8"))
                if isinstance(parsed, dict):
                    return parsed
        except Exception:
            pass
    return data


def get_active_repo_path() -> Path:
    """Return the active workspace or repository path for repo-scoped operations.

    Priority:
      1. OSTK_PROJECT_ROOT or OSTK_ROOT env var when set, existing, and (when
         bundled) not inside a .app bundle.
      2. active_repo_path from settings when valid git dir (outside .app when
         bundled), or workspace_root from settings when valid existing writable
         dir outside .app.
      3. When bundled (or PROJECT_ROOT is inside .app), youros_home() / 'workspace'
         (created lazily when parent is writable, never inside .app). Otherwise
         PROJECT_ROOT.
    """
    bundled = is_bundled_app() or is_inside_app_bundle(PROJECT_ROOT)

    env_root = os.environ.get("OSTK_PROJECT_ROOT") or os.environ.get("OSTK_ROOT")
    if env_root:
        env_path = Path(env_root).expanduser()
        if env_path.exists() and (not bundled or not is_inside_app_bundle(env_path)):
            return env_path

    settings_data = _load_raw_settings_for_workspace()

    configured_repo = settings_data.get("active_repo_path")
    if isinstance(configured_repo, str) and configured_repo.strip():
        try:
            candidate = Path(configured_repo.strip()).expanduser().resolve()
            if (
                candidate.is_dir()
                and _has_git_marker(candidate)
                and (not bundled or not is_inside_app_bundle(candidate))
            ):
                return candidate
        except OSError:
            pass

    configured_ws = settings_data.get("workspace_root")
    if isinstance(configured_ws, str) and configured_ws.strip():
        try:
            ws_candidate = Path(configured_ws.strip()).expanduser().resolve()
            if _is_writable_workspace_dir(ws_candidate):
                return ws_candidate
        except OSError:
            pass

    if bundled:
        fallback_ws = youros_home() / "workspace"
        try:
            fallback_ws.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        return fallback_ws

    return Path(PROJECT_ROOT)


def get_local_api_protocol() -> str:
    """Return the active loopback API scheme ('http' or 'https').

    Precedence:
      1. YOUROS_PROTOCOL ('http' or 'https')
      2. YOUROS_TLS_ENABLED ('1'/'true'/'yes'/'on' -> 'https'; '0'/'false'/'no'/'off' -> 'http')
      3. 'https' when youros_home()/localhost.crt and localhost.key both exist
      4. 'http'
    """
    env_proto = os.environ.get("YOUROS_PROTOCOL", "").strip().lower()
    if env_proto in ("http", "https"):
        return env_proto

    tls_flag = os.environ.get("YOUROS_TLS_ENABLED", "").strip().lower()
    if tls_flag in ("1", "true", "yes", "on"):
        return "https"
    if tls_flag in ("0", "false", "no", "off"):
        return "http"

    home = youros_home()
    if (home / "localhost.crt").is_file() and (home / "localhost.key").is_file():
        return "https"
    return "http"


def get_local_api_port() -> int:
    """Return the active loopback API port (YOUROS_PORT -> PORT -> UVICORN_PORT -> 8000)."""
    for var in ("YOUROS_PORT", "PORT", "UVICORN_PORT"):
        raw = os.environ.get(var, "").strip()
        if raw:
            try:
                port = int(raw)
                if 1 <= port <= 65535:
                    return port
            except ValueError:
                pass
    return DEFAULT_LOCAL_API_PORT


_STATIC_LOCAL_ORIGINS: tuple[str, ...] = (
    "https://localhost:3010",
    "https://127.0.0.1:3010",
    "http://localhost:3010",
    "http://127.0.0.1:3010",
    "http://localhost:3000",
    "http://127.0.0.1:3000",
    "https://localhost:8000",
    "https://127.0.0.1:8000",
    "http://localhost:8000",
    "http://127.0.0.1:8000",
)


def build_local_allowed_origins() -> list[str]:
    """Return the browser origins allowed to call this backend.

    Always includes the dev frontend and default backend origins, plus the
    origins of the port this backend actually listens on (so the web app it
    serves itself, for example the Mac app's isolated dev profile on 18765,
    is not refused as foreign), plus any ``CORS_ALLOWED_ORIGINS`` extras.
    """
    origins: list[str] = list(_STATIC_LOCAL_ORIGINS)
    port = get_local_api_port()
    for scheme in ("https", "http"):
        for host in ("localhost", "127.0.0.1"):
            origin = f"{scheme}://{host}:{port}"
            if origin not in origins:
                origins.append(origin)
    for extra in os.environ.get("CORS_ALLOWED_ORIGINS", "").split(","):
        extra = extra.strip()
        if extra and extra not in origins:
            origins.append(extra)
    return origins


def get_local_api_base_url(
    host: str = "127.0.0.1",
    *,
    default_protocol: Optional[str] = None,
) -> str:
    """Return ``<proto>://<host>:<port>`` for self-loopback calls and prompts."""
    port = get_local_api_port()
    explicit_proto = (
        os.environ.get("YOUROS_PROTOCOL", "").strip().lower() in ("http", "https")
        or os.environ.get("YOUROS_TLS_ENABLED", "").strip().lower()
        in ("1", "true", "yes", "on", "0", "false", "no", "off")
    )
    home = youros_home()
    has_certs = (home / "localhost.crt").is_file() and (home / "localhost.key").is_file()

    if (
        default_protocol in ("http", "https")
        and not explicit_proto
        and not has_certs
        and not is_bundled_app()
        and port == DEFAULT_LOCAL_API_PORT
    ):
        proto = default_protocol
    else:
        proto = get_local_api_protocol()

    clean_host = host.strip() or "127.0.0.1"
    if ":" in clean_host and not clean_host.startswith("["):
        clean_host = f"[{clean_host}]"
    return f"{proto}://{clean_host}:{port}"
