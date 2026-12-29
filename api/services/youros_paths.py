"""Single source of truth for yourOS on-disk paths.

Every backend module and script resolves user-data locations through this module
instead of hardcoding ``~/.youros``. Setting ``YOUROS_HOME`` redirects the ENTIRE
profile (settings, tasks, chats, agent state, caches) to one directory, which is
what makes a throwaway test profile possible:

    YOUROS_HOME=/tmp/youros-test ./start.sh

Resolution is lazy: ``youros_home()`` reads the environment on every call, so a
test can set ``YOUROS_HOME`` and immediately see the change (no import-time
caching here). Modules that bind a derived path to a module-level constant at
import time still pick up ``YOUROS_HOME`` as long as it is set before the process
starts (the normal case for start.sh) or the module is reloaded (the test case).

Back-compat: the older per-area overrides still win for their specific area when
set, so existing setups keep working:
  - ``MYOS_DIR``               -> whole data root (legacy alias for YOUROS_HOME)
  - ``MYOS_USER_SPECS_DIR`` / ``YOUROS_USER_SPECS_DIR``   -> specs dir
  - ``MYOS_USER_DRAFTS_DIR`` / ``YOUROS_USER_DRAFTS_DIR`` -> drafts dir
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Optional, Union

_DEFAULT_DIRNAME = ".youros"
_WIN_DRIVE_RE = re.compile(r"^([A-Za-z]):(?:[\\/]|$)")
_WIN_ENCODED_DRIVE_RE = re.compile(r"^([A-Za-z])--(.+)$")


def agent_desk() -> Path:
    """An empty folder for agents that have no business with a project.

    An AI describes the folder it starts in, and a day plan should not be about
    unsaved code.
    """
    desk = youros_home() / "agent-desk"
    desk.mkdir(parents=True, exist_ok=True)
    return desk


def youros_home() -> Path:
    """Return the yourOS data root.

    Precedence: ``YOUROS_HOME`` -> ``MYOS_DIR`` (legacy) -> ``~/.youros``.
    """
    env = os.environ.get("YOUROS_HOME") or os.environ.get("MYOS_DIR")
    if env:
        return Path(env).expanduser()
    return Path.home() / _DEFAULT_DIRNAME


def data_path(*parts: str) -> Path:
    """Return a path under the data root, e.g. ``data_path("tasks.json")``."""
    return youros_home().joinpath(*parts)


def specs_dir() -> Path:
    """User specs directory. Honors YOUROS_USER_SPECS_DIR / MYOS_USER_SPECS_DIR."""
    env = os.environ.get("YOUROS_USER_SPECS_DIR") or os.environ.get("MYOS_USER_SPECS_DIR")
    return Path(env).expanduser() if env else youros_home() / "specs"


def drafts_dir() -> Path:
    """User drafts directory. Honors YOUROS_USER_DRAFTS_DIR / MYOS_USER_DRAFTS_DIR."""
    env = os.environ.get("YOUROS_USER_DRAFTS_DIR") or os.environ.get("MYOS_USER_DRAFTS_DIR")
    return Path(env).expanduser() if env else youros_home() / "drafts"


def files_dir() -> Path:
    """User files directory (uploads, imports, project files)."""
    return youros_home() / "files"


def logs_dir() -> Path:
    """Log directory under the data root."""
    return youros_home() / "logs"


def is_os_absolute_path(raw: Optional[str]) -> bool:
    """Return True if ``raw`` is an absolute or home-anchored path on POSIX or Windows."""
    if not raw or not isinstance(raw, str):
        return False
    s = raw.strip()
    if not s:
        return False
    if s.startswith(("/", "~/", "~\\")) or s == "~":
        return True
    if s.startswith("\\\\"):
        return True
    if _WIN_DRIVE_RE.match(s):
        return True
    return Path(s).is_absolute()


def encode_claude_project_slug(cwd: Union[str, Path]) -> str:
    """Encode a project folder path into Claude Code's ``~/.claude/projects/<slug>`` name.

    Claude Code replaces every non-alphanumeric, non-hyphen character with ``-``:
      - ``/Users/alice/my-app``  -> ``-Users-alice-my-app``
      - ``C:\\Users\\alice\\my-app`` -> ``C--Users-alice-my-app``
    """
    raw = str(cwd).rstrip("/\\")
    if not raw:
        return "-"
    return re.sub(r"[^a-zA-Z0-9-]", "-", raw)


def decode_claude_project_slug(encoded_name: str) -> Optional[Path]:
    """Decode a Claude encoded project directory name back to an existing Path on disk.

    Handles POSIX leading-hyphen names (``-Users-alice-my-app``) and Windows
    drive-prefixed names (``C--Users-alice-my-app``), including directory names
    containing spaces, underscores, dots, or hyphens (such as Windows user
    folders like ``C:\\Users\\Alex Smith\\my_app``).
    """
    if not encoded_name:
        return None

    win_match = _WIN_ENCODED_DRIVE_RE.match(encoded_name)
    if win_match:
        drive_letter = win_match.group(1)
        remainder = win_match.group(2)
        root = Path(f"{drive_letter}:\\")
    elif encoded_name.startswith("-"):
        root = Path("/")
        remainder = encoded_name[1:]
    else:
        return None

    if not remainder:
        return None

    tokens = [tok for tok in remainder.split("-") if tok]
    if tokens:
        direct = root.joinpath(*tokens)
        try:
            if direct.is_dir():
                return direct.resolve()
        except OSError:
            pass

    visited_failures: set[tuple[str, str]] = set()
    dir_scans = 0
    max_dir_scans = 64

    def _match_from(cur: Path, rem: str) -> Optional[Path]:
        nonlocal dir_scans
        if not rem:
            return cur
        state = (str(cur), rem)
        if state in visited_failures or dir_scans >= max_dir_scans:
            return None

        # Fast exact-segment probe for hyphen-free tokens before listing cur
        first_part, sep, after_first = rem.partition("-")
        if first_part:
            fast_child = cur / first_part
            try:
                if fast_child.is_dir():
                    if not sep:
                        return fast_child
                    hit = _match_from(fast_child, after_first)
                    if hit is not None:
                        return hit
            except OSError:
                pass

        dir_scans += 1
        try:
            children = sorted(
                (c for c in cur.iterdir() if c.is_dir()),
                key=lambda p: len(p.name),
                reverse=True,
            )
        except OSError:
            visited_failures.add(state)
            return None

        rem_low = rem.lower()
        for child in children:
            enc_child = re.sub(r"[^a-zA-Z0-9-]", "-", child.name)
            if not enc_child:
                continue
            enc_low = enc_child.lower()
            if rem_low == enc_low:
                return child
            prefix = enc_low + "-"
            if rem_low.startswith(prefix):
                hit = _match_from(child, rem[len(prefix) :])
                if hit is not None:
                    return hit

        visited_failures.add(state)
        return None

    resolved = _match_from(root, remainder)
    if resolved is None:
        return None
    try:
        return resolved.resolve()
    except OSError:
        return resolved
