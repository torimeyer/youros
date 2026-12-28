"""Keep secret files under the yourOS data root owner-only (→3190).

Older versions saved the GitHub token, the Google token, the Google
client credentials, settings.json (Gemini OAuth tokens), the Slack token
and the extension token (→3198) with the default 0644 mode, readable by every local
account. Writers now save them 0600 (see ``atomic_io.SECRET_FILE_MODE``);
this module tightens files left behind by those older versions. The
backend calls it once at startup.
"""

from __future__ import annotations

import logging
import os
import stat
from pathlib import Path
from typing import Optional

from services.atomic_io import SECRET_FILE_MODE
from services.youros_paths import youros_home

logger = logging.getLogger(__name__)

SECRET_DIR_MODE = 0o700

SECRET_FILE_NAMES: tuple[str, ...] = (
    "github_token.json",
    "google_token.json",
    "google_credentials.json",
    "settings.json",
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
