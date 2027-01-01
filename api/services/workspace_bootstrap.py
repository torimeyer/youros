"""First-run workspace bootstrap and local 3-provider readiness checks.

Prevents a fresh Mac app launch (where ``OSTK_PROJECT_ROOT`` is unset) from
falling back into a read-only ``.app`` bundle or internal source directory.
"""

from __future__ import annotations

import json
import os
import stat
import subprocess
from pathlib import Path
from typing import Any, Optional

from services.app_paths import is_inside_app_bundle, is_inside_install_dir
from services.atomic_io import SECRET_FILE_MODE, atomic_write_json
from services.cli_paths import resolve_cli_binary
from services.youros_paths import youros_home


class WorkspaceValidationError(ValueError):
    """Plain-English error raised when a chosen workspace folder is invalid."""


_FORBIDDEN_SYSTEM_ROOTS = (
    Path("/System"),
    Path("/Applications"),
    Path("/usr"),
    Path("/etc"),
    Path("/private/etc"),
    Path("/bin"),
    Path("/sbin"),
)


def _is_forbidden_system_path(path: Path) -> bool:
    """Return True for ``/`` or protected OS directories such as ``/System``."""
    candidates = [Path(path).expanduser()]
    try:
        resolved = candidates[0].resolve(strict=False)
        if resolved != candidates[0]:
            candidates.append(resolved)
    except OSError:
        pass

    for candidate in candidates:
        if candidate == Path("/"):
            return True
        for forbidden in _FORBIDDEN_SYSTEM_ROOTS:
            if candidate == forbidden or forbidden in candidate.parents:
                return True
    return False


def _is_writable_dir(path: Path) -> bool:
    """Return True when ``path`` is an existing directory writable by this user."""
    try:
        if not path.is_dir():
            return False
        st = path.stat()
        if (st.st_mode & 0o222) == 0:
            return False
        return os.access(path, os.W_OK)
    except OSError:
        return False


def _settings_file_path(settings_dir: Optional[Path] = None) -> Path:
    """Resolve the active ``settings.json`` path cleanly for prod and tests.

    Prioritizes ``YOUROS_HOME`` (``youros_home()``) as the primary data directory,
    keeping ``YOUROS_DATA_DIR`` only as a legacy fallback when ``YOUROS_HOME``
    has not been explicitly pointed at a profile directory.
    """
    if settings_dir is not None:
        return Path(settings_dir).expanduser() / "settings.json"

    youros_home_env = os.environ.get("YOUROS_HOME", "").strip()
    data_dir_env = os.environ.get("YOUROS_DATA_DIR", "").strip()

    try:
        from services import settings_store as _settings_store

        if youros_home_env:
            expanded_home = Path(youros_home_env).expanduser()
            if expanded_home != _settings_store._YOUROS_HOME:
                return expanded_home / "settings.json"
            if not data_dir_env:
                return Path(_settings_store.SETTINGS_PATH)

        if data_dir_env:
            return Path(data_dir_env).expanduser() / "settings.json"

        return Path(_settings_store.SETTINGS_PATH)
    except Exception:
        if youros_home_env:
            return Path(youros_home_env).expanduser() / "settings.json"
        if data_dir_env:
            return Path(data_dir_env).expanduser() / "settings.json"
        return youros_home() / "settings.json"


def _read_settings_dict(settings_path: Path) -> dict[str, Any]:
    try:
        if settings_path.is_file():
            raw = json.loads(settings_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                return raw
    except (OSError, ValueError):
        pass
    return {}


def _is_usable_workspace_dir(raw_path: str) -> Optional[Path]:
    """Return resolved Path when ``raw_path`` is a valid, writable, non-bundle folder."""
    cleaned = raw_path.strip()
    if not cleaned or "\x00" in cleaned:
        return None
    expanded = Path(cleaned).expanduser()
    if not expanded.is_absolute():
        return None
    if is_inside_app_bundle(expanded) or is_inside_install_dir(expanded) or _is_forbidden_system_path(expanded):
        return None
    try:
        resolved = expanded.resolve()
    except OSError:
        return None
    if is_inside_app_bundle(resolved) or is_inside_install_dir(resolved) or _is_forbidden_system_path(resolved):
        return None
    if not _is_writable_dir(resolved):
        return None
    return resolved


def resolve_active_workspace(
    *,
    env_project_root: Optional[str] = None,
    settings_dir: Optional[Path] = None,
    default_home: Optional[Path] = None,
) -> dict[str, Any]:
    """Resolve the active project folder without ever falling back into ``.app``.

    Resolution order:
      1. Saved ``workspace_root`` in ``settings.json`` (if valid and writable).
      2. ``OSTK_PROJECT_ROOT`` env var (or explicit ``env_project_root``) if valid,
         writable, and outside any ``.app`` bundle.
      3. Unconfigured state requesting a first-run folder choice.
    """
    home = Path(default_home).expanduser() if default_home is not None else Path.home()
    suggested_default = str(home / "Projects")

    settings_path = _settings_file_path(settings_dir)
    saved_data = _read_settings_dict(settings_path)
    saved_root = saved_data.get("workspace_root")
    if isinstance(saved_root, str) and saved_root.strip():
        usable_saved = _is_usable_workspace_dir(saved_root)
        if usable_saved is not None:
            return {
                "configured": True,
                "needs_folder_choice": False,
                "workspace_root": str(usable_saved),
                "source": "settings",
                "suggested_default": suggested_default,
            }

    effective_env = (
        os.environ.get("OSTK_PROJECT_ROOT", "").strip()
        if env_project_root is None
        else env_project_root.strip()
    )
    if effective_env:
        usable_env = _is_usable_workspace_dir(effective_env)
        if usable_env is not None:
            return {
                "configured": True,
                "needs_folder_choice": False,
                "workspace_root": str(usable_env),
                "source": "env",
                "suggested_default": suggested_default,
            }

    return {
        "configured": False,
        "needs_folder_choice": True,
        "workspace_root": None,
        "source": "none",
        "suggested_default": suggested_default,
    }


def _nearest_existing_ancestor(path: Path) -> Optional[Path]:
    current = path
    while True:
        if current.exists():
            return current
        parent = current.parent
        if parent == current:
            return None
        current = parent


def validate_and_save_workspace(
    folder_path: str,
    *,
    create_if_missing: bool = False,
    settings_dir: Optional[Path] = None,
) -> dict[str, Any]:
    """Validate a user-chosen project folder and persist ``workspace_root`` atomically."""
    if not isinstance(folder_path, str) or not folder_path.strip():
        raise WorkspaceValidationError("Please enter a project folder path.")

    cleaned = folder_path.strip()
    if "\x00" in cleaned:
        raise WorkspaceValidationError("That folder path is not valid. Please enter a normal folder path.")

    expanded = Path(cleaned).expanduser()
    if not expanded.is_absolute():
        raise WorkspaceValidationError("Please enter a full folder path, such as ~/Projects.")

    if is_inside_app_bundle(expanded):
        raise WorkspaceValidationError(
            "Cannot use a folder inside an application bundle. Please choose a folder in your home directory, such as ~/Projects."
        )

    if is_inside_install_dir(expanded):
        raise WorkspaceValidationError(
            "Cannot use a folder inside the installed application directory. Please choose a folder in your home directory, such as ~/Projects."
        )

    if _is_forbidden_system_path(expanded):
        raise WorkspaceValidationError(
            "Cannot use a protected system folder. Please choose a folder in your home directory, such as ~/Projects."
        )

    created_now = False
    if expanded.exists():
        if not expanded.is_dir():
            raise WorkspaceValidationError("That path points to a file, not a folder. Please choose a folder.")
    else:
        if not create_if_missing:
            raise WorkspaceValidationError(
                "That folder does not exist yet. Choose an existing folder or allow yourOS to create it."
            )
        ancestor = _nearest_existing_ancestor(expanded)
        if (
            ancestor is None
            or is_inside_app_bundle(ancestor)
            or is_inside_install_dir(ancestor)
            or _is_forbidden_system_path(ancestor)
        ):
            raise WorkspaceValidationError(
                "Cannot create a folder inside a protected location. Please choose a folder in your home directory."
            )
        if not _is_writable_dir(ancestor):
            raise WorkspaceValidationError(
                "Cannot create that folder because the parent folder is read-only. Please choose a writable location."
            )
        try:
            expanded.mkdir(parents=True, exist_ok=True)
            created_now = True
        except OSError as exc:
            raise WorkspaceValidationError(
                f"Could not create that folder ({exc.strerror or 'permission denied'}). Please choose another folder."
            ) from exc

    try:
        resolved = expanded.resolve()
    except OSError as exc:
        raise WorkspaceValidationError("Could not access that folder path. Please try another folder.") from exc

    if is_inside_app_bundle(resolved):
        raise WorkspaceValidationError(
            "Cannot use a folder inside an application bundle. Please choose a folder in your home directory, such as ~/Projects."
        )

    if is_inside_install_dir(resolved):
        raise WorkspaceValidationError(
            "Cannot use a folder inside the installed application directory. Please choose a folder in your home directory, such as ~/Projects."
        )

    if _is_forbidden_system_path(resolved):
        raise WorkspaceValidationError(
            "Cannot use a protected system folder. Please choose a folder in your home directory, such as ~/Projects."
        )

    if not _is_writable_dir(resolved):
        raise WorkspaceValidationError(
            "That folder is read-only. Please choose a writable folder where you can save files."
        )

    settings_path = _settings_file_path(settings_dir)
    current = _read_settings_dict(settings_path)
    current["workspace_root"] = str(resolved)
    atomic_write_json(settings_path, current, mode=SECRET_FILE_MODE)

    return {
        "configured": True,
        "needs_folder_choice": False,
        "workspace_root": str(resolved),
        "created": created_now,
        "source": "settings",
    }


# Files that only a real ostk project has. ~/.ostk exists on every Mac that ran
# ostk once, but holds just keys, so the folder alone proves nothing.
_OSTK_PROJECT_MARKERS = ("HUMANFILE", ".primefile", "anchor.json", "needles")


def _has_task_storage(folder: Path) -> bool:
    home = Path.home()
    for candidate in (folder, *folder.parents):
        if candidate == home and candidate != folder:
            return False  # The home folder is not a project that holds this one.
        if any((candidate / ".ostk" / name).exists() for name in _OSTK_PROJECT_MARKERS):
            return True
    return False


def ensure_workspace_tasks_ready(folder: Path) -> bool:
    """Set up task storage (``.ostk``) in a newly chosen project folder.

    Without it every task call fails, so a first-time user could finish setup
    and still not be able to add a task. Returns True when it set something up.
    A folder that already has storage, or sits inside one that does, is kept.
    Without ostk installed there is nothing to set up; chat still works.
    """
    folder = Path(folder)
    if _has_task_storage(folder):
        return False
    try:
        result = subprocess.run(
            ["ostk", "init"],
            cwd=str(folder),
            capture_output=True,
            text=True,
            timeout=30,
            stdin=subprocess.DEVNULL,
        )
    except FileNotFoundError:
        return False
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise WorkspaceValidationError(f"Your folder is saved, but yourOS could not set up tasks in it: {exc}") from exc
    if result.returncode != 0:
        reason = (result.stderr.strip() or result.stdout.strip() or "unknown error")[:300]
        raise WorkspaceValidationError(f"Your folder is saved, but yourOS could not set up tasks in it: {reason}")
    return True


def _is_nonempty_json_dict(path: Path) -> bool:
    try:
        if not path.is_file():
            return False
        raw = path.read_text(encoding="utf-8").strip()
        if not raw:
            return False
        parsed = json.loads(raw)
        return isinstance(parsed, dict) and len(parsed) > 0
    except (OSError, ValueError):
        return False


def _cached_claude_ready() -> bool:
    try:
        from services import claude_code_provider

        return claude_code_provider._detection_cache.get("result") is True
    except Exception:
        return False


def _cached_antigravity_ready() -> bool:
    try:
        from services import antigravity_provider

        return antigravity_provider._status == "ready"
    except Exception:
        return False


def _chatgpt_plan_ready() -> bool:
    try:
        from services import chatgpt_sign_in

        return chatgpt_sign_in.status().get("state") == "ready"
    except Exception:
        return False


def _claude_local_signed_in(home: Path) -> bool:
    if _is_nonempty_json_dict(home / ".claude" / ".credentials.json"):
        return True
    claude_json = home / ".claude.json"
    try:
        if claude_json.is_file():
            parsed = json.loads(claude_json.read_text(encoding="utf-8"))
            if isinstance(parsed, dict) and parsed.get("oauthAccount"):
                return True
    except (OSError, ValueError):
        pass
    return False


def _gemini_local_signed_in(home: Path) -> bool:
    from services import cli_paths
    from services.platform_helpers import is_windows

    if _is_nonempty_json_dict(home / ".gemini" / "oauth_creds.json"):
        return True
    creds_env = os.environ.get("GOOGLE_APPLICATION_CREDENTIALS", "").strip()
    if creds_env and Path(creds_env).is_file():
        return True
    if is_windows() or cli_paths._is_windows():
        appdata = os.environ.get("APPDATA", "").strip() or str(home / "AppData" / "Roaming")
        if (Path(appdata) / "gcloud" / "application_default_credentials.json").is_file():
            return True
    if (home / ".config" / "gcloud" / "application_default_credentials.json").is_file():
        return True
    return False


def _codex_local_signed_in(home: Path) -> bool:
    if _chatgpt_plan_ready():
        return True
    if os.environ.get("OPENAI_API_KEY", "").strip():
        return True
    if _is_nonempty_json_dict(home / ".codex" / "auth.json"):
        return True
    return False


def _build_provider_entry(
    *,
    provider_id: str,
    name: str,
    detected_path: Optional[str],
    is_ready: bool,
) -> dict[str, Any]:
    if is_ready:
        status = "ready"
        plain_status = "Connected"
        action_label = "Manage"
    elif detected_path:
        status = "needs_sign_in"
        plain_status = "Installed, sign in to connect"
        action_label = "Sign in"
    else:
        status = "install_required"
        plain_status = "Install required"
        action_label = f"Install {name}"

    return {
        "id": provider_id,
        "name": name,
        "status": status,
        "detected_path": detected_path,
        "plain_status": plain_status,
        "action_label": action_label,
    }


def get_three_provider_status(
    *,
    home: Optional[Path] = None,
    settings_dir: Optional[Path] = None,
) -> list[dict[str, Any]]:
    """Return local readiness for Claude, Gemini, and Codex without network calls."""
    resolved_home = Path(home).expanduser() if home is not None else Path.home()
    saved_settings = _read_settings_dict(_settings_file_path(settings_dir))

    # 1. Claude (Claude Code CLI or Anthropic API key)
    claude_path = resolve_cli_binary("claude", env_override="CLAUDE_CLI_PATH")
    anthropic_key = bool(
        os.environ.get("ANTHROPIC_API_KEY", "").strip()
        or str(saved_settings.get("anthropic_api_key", "") or "").strip()
    )
    claude_ready = bool(
        anthropic_key
        or _cached_claude_ready()
        or (claude_path and _claude_local_signed_in(resolved_home))
    )

    # 2. Gemini (Antigravity CLI, Gemini CLI, Gemini API key, or Google ADC)
    gemini_path = (
        resolve_cli_binary("agy", env_override="ANTIGRAVITY_CLI_PATH")
        or resolve_cli_binary("gemini", env_override="GEMINI_CLI_PATH")
    )
    gemini_key = bool(
        os.environ.get("GEMINI_API_KEY", "").strip()
        or os.environ.get("GOOGLE_API_KEY", "").strip()
        or str(saved_settings.get("gemini_api_key", "") or "").strip()
    )
    gemini_ready = bool(
        gemini_key
        or _cached_antigravity_ready()
        or _gemini_local_signed_in(resolved_home)
    )

    # 3. Codex (Codex CLI + ChatGPT plan sign-in or local Codex auth)
    codex_path = resolve_cli_binary("codex", env_override="CODEX_CLI_PATH")
    codex_ready = bool(codex_path and _codex_local_signed_in(resolved_home))

    return [
        _build_provider_entry(
            provider_id="claude",
            name="Claude",
            detected_path=claude_path,
            is_ready=claude_ready,
        ),
        _build_provider_entry(
            provider_id="gemini",
            name="Gemini",
            detected_path=gemini_path,
            is_ready=gemini_ready,
        ),
        _build_provider_entry(
            provider_id="codex",
            name="Codex",
            detected_path=codex_path,
            is_ready=codex_ready,
        ),
    ]
