"""Keep secret files under the yourOS data root owner-only (→3190).

Older versions saved tokens and credentials with the default 0644 mode,
readable by every local account. Writers now save them 0600 (see
``atomic_io.SECRET_FILE_MODE``); this module tightens files left behind by
those older versions. The backend calls it once at startup.

On POSIX, tightens ``~/.youros`` to ``0700`` and secret files to ``0600``.
On Windows, ``os.chmod`` only toggles the DOS read-only flag and never alters
multi-user NTFS permissions, so we apply an inherited owner-only NTFS ACL to
the yourOS data root once via ``icacls`` and record a marker file.
"""

from __future__ import annotations

import logging
import os
import re
import stat
import subprocess
import sys
from pathlib import Path
from typing import Optional

from services.atomic_io import SECRET_FILE_MODE
from services.youros_paths import youros_home

logger = logging.getLogger(__name__)

SECRET_DIR_MODE = 0o700
_WINDOWS_ACL_MARKER = ".ntfs_acl_v1"

SECRET_FILE_NAMES: tuple[str, ...] = (
    "github_token.json",
    "google_token.json",
    "google_credentials.json",
    "settings.json",
    "secrets.json",
    "slack_token.json",
    "extension_token",
    "chatgpt_sign_in.json",
    "session_secret",
    "enterprise.json",
    "vapid_keys.json",
    "push_subscriptions.json",
    "remote_devices.json",
    "webhooks.json",
    "secret_proxy_rules.json",
)


def _is_windows() -> bool:
    return os.name == "nt" or sys.platform == "win32"


def _resolve_windows_user_sid() -> Optional[str]:
    """Return the current Windows user SID (for localized-safe icacls grants)."""
    try:
        res = subprocess.run(
            ["whoami", "/user"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=5,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if res.returncode == 0:
            match = re.search(r"(S-1-5-21-[\d-]+)", res.stdout or "")
            if match:
                return match.group(1)
    except Exception:
        pass
    return None


def _tighten_windows_ntfs_acl(root: Path) -> list[str]:
    if not root.is_dir():
        return []
    marker = root / _WINDOWS_ACL_MARKER
    if marker.is_file():
        return []

    sid = _resolve_windows_user_sid()
    user_grant = f"*{sid}:(OI)(CI)F" if sid else f"{os.environ.get('USERNAME', '')}:(OI)(CI)F"
    if user_grant.startswith(":"):
        return []

    cmd = [
        "icacls",
        str(root),
        "/inheritance:r",
        "/grant:r",
        "*S-1-5-18:(OI)(CI)F",
        "*S-1-5-32-544:(OI)(CI)F",
        user_grant,
    ]
    try:
        res = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=10,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if res.returncode != 0:
            logger.warning("could not apply Windows NTFS ACL on %s: %s", root, res.stderr)
            return []
        marker.write_text("1\n", encoding="utf-8")
        present = [name for name in SECRET_FILE_NAMES if (root / name).is_file()]
        return present or [root.name]
    except Exception as exc:
        logger.warning("could not apply Windows NTFS ACL on %s: %s", root, exc)
        return []


def _tighten_mode(path: Path, target_mode: int) -> bool:
    """Tighten permissions on ``path`` to ``target_mode``. Returns True if changed."""
    try:
        current = stat.S_IMODE(os.stat(path).st_mode)
    except FileNotFoundError:
        return False
    except OSError as exc:
        logger.warning("could not check permissions on %s: %s", path, exc)
        return False
    if current == target_mode:
        return False
    try:
        os.chmod(path, target_mode)
        return True
    except OSError as exc:
        logger.warning("could not tighten permissions on %s: %s", path, exc)
        return False


def tighten_secret_file_modes(home: Optional[Path] = None) -> list[str]:
    """Tighten ``home`` (~/.youros) to 0700 and every existing secret file to 0600.

    Also tightens ``slack_workspaces/`` (0700) and every ``slack_workspaces/*.json``
    workspace token file (0600). Returns the secret file names that were changed.
    Missing paths are skipped, and paths that cannot be changed are logged, never
    raised, so startup always continues.
    """
    root = home if home is not None else youros_home()
    if _is_windows():
        return _tighten_windows_ntfs_acl(root)

    changed: list[str] = []

    if root.is_dir():
        _tighten_mode(root, SECRET_DIR_MODE)

    for name in SECRET_FILE_NAMES:
        if _tighten_mode(root / name, SECRET_FILE_MODE):
            changed.append(name)

    ws_dir = root / "slack_workspaces"
    if ws_dir.is_dir():
        _tighten_mode(ws_dir, SECRET_DIR_MODE)
        try:
            ws_files = sorted(ws_dir.glob("*.json"))
        except OSError as exc:
            logger.warning("could not list %s: %s", ws_dir, exc)
            ws_files = []
        for ws_file in ws_files:
            if ws_file.is_file() and not ws_file.is_symlink():
                if _tighten_mode(ws_file, SECRET_FILE_MODE):
                    changed.append(f"slack_workspaces/{ws_file.name}")

    orgs_dir = root / "orgs"
    if orgs_dir.is_dir() and not orgs_dir.is_symlink():
        _tighten_mode(orgs_dir, SECRET_DIR_MODE)
        try:
            org_subdirs = sorted(orgs_dir.iterdir())
        except OSError as exc:
            logger.warning("could not list %s: %s", orgs_dir, exc)
            org_subdirs = []
        for org_subdir in org_subdirs:
            if org_subdir.is_dir() and not org_subdir.is_symlink():
                _tighten_mode(org_subdir, SECRET_DIR_MODE)
                signing_key = org_subdir / "signing.key"
                if signing_key.is_file() and not signing_key.is_symlink():
                    if _tighten_mode(signing_key, SECRET_FILE_MODE):
                        changed.append(f"orgs/{org_subdir.name}/signing.key")

    return changed
