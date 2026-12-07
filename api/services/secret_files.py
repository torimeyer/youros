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

SECRET_FILE_NAMES: tuple[str, ...] = (
    "github_token.json",
    "google_token.json",
    "google_credentials.json",
    "settings.json",
    "slack_token.json",
    "extension_token",
)


def tighten_secret_file_modes(home: Optional[Path] = None) -> list[str]:
    """Set every existing secret file under ``home`` to 0600.

    Returns the names that were changed. Missing files are skipped, and
    a file that cannot be changed is logged, never raised, so startup
    always continues.
    """
    root = home if home is not None else youros_home()
    changed: list[str] = []
    for name in SECRET_FILE_NAMES:
        path = root / name
        try:
            current = stat.S_IMODE(os.stat(path).st_mode)
        except FileNotFoundError:
            continue
        except OSError as exc:
            logger.warning("could not check permissions on %s: %s", path, exc)
            continue
        if current == SECRET_FILE_MODE:
            continue
        try:
            os.chmod(path, SECRET_FILE_MODE)
            changed.append(name)
        except OSError as exc:
            logger.warning("could not make %s owner-only: %s", path, exc)
    return changed
