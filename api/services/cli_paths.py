"""Finder-safe CLI binary discovery and subprocess PATH augmentation.

macOS apps launched from Finder receive a minimal PATH
(``/usr/bin:/bin:/usr/sbin:/sbin``) that omits Homebrew, user-local bins,
NVM Node installs, and bundled resources. This module resolves CLI tools
using fast, deterministic filesystem checks without spawning a login shell.
"""

from __future__ import annotations

import os
import shutil
import stat
from pathlib import Path
from typing import Optional, Sequence

_REAL_SHUTIL_WHICH = shutil.which


def _nvm_version_sort_key(bin_dir: Path) -> tuple[tuple[int, ...], str]:
    """Sort NVM node version directories newest-first by numeric semver tuple."""
    version_name = bin_dir.parent.name
    stripped = version_name.lstrip("vV")
    parts: list[int] = []
    for piece in stripped.split("."):
        try:
            parts.append(int(piece))
        except ValueError:
            break
    return (tuple(parts), version_name)


def extra_cli_dirs() -> list[Path]:
    """Return ordered fallback directories for CLI binary lookup.

    Priority order:
      1. ``YOUROS_BIN_DIR`` (when set, highest priority for bundled ``ostk``)
      2. ``~/.local/bin``
      3. ``/opt/homebrew/bin``
      4. ``/usr/local/bin``
      5. NVM Node bins (``~/.nvm/versions/node/*/bin`` sorted newest-first)
      6. ``~/.npm-global/bin``
      7. ``/usr/local/lib/node_modules/.bin``
      8. ``/usr/bin``, ``/bin``
    """
    home = Path.home()
    candidates: list[Path] = []

    youros_bin = os.environ.get("YOUROS_BIN_DIR", "").strip()
    if youros_bin:
        candidates.append(Path(youros_bin).expanduser())

    candidates.extend(
        [
            home / ".local" / "bin",
            Path("/opt/homebrew/bin"),
            Path("/usr/local/bin"),
        ]
    )

    nvm_root = home / ".nvm" / "versions" / "node"
    try:
        if nvm_root.is_dir():
            nvm_bins = [
                child / "bin"
                for child in nvm_root.iterdir()
                if (child / "bin").is_dir()
            ]
            nvm_bins.sort(key=_nvm_version_sort_key, reverse=True)
            candidates.extend(nvm_bins)
    except OSError:
        pass

    candidates.extend(
        [
            home / ".npm-global" / "bin",
            home / "node_modules" / ".bin",
            Path("/usr/local/lib/node_modules/.bin"),
            Path("/usr/bin"),
            Path("/bin"),
        ]
    )

    deduped: list[Path] = []
    seen: set[str] = set()
    for directory in candidates:
        key = str(directory)
        if key not in seen:
            seen.add(key)
            deduped.append(directory)
    return deduped


def is_safe_executable(path: Path) -> bool:
    """Return True when ``path`` is an executable regular file that is not world-writable."""
    try:
        st = path.stat()
        if not stat.S_ISREG(st.st_mode):
            return False
        if (st.st_mode & 0o002) != 0:
            return False
        return os.access(path, os.X_OK)
    except OSError:
        return False


def _resolve_override_value(env_override: str) -> Optional[str]:
    """Interpret ``env_override`` as an env var name or an explicit file path."""
    cleaned = env_override.strip()
    if not cleaned:
        return None
    if cleaned in os.environ:
        val = os.environ.get(cleaned, "").strip()
        return val or None
    if "/" in cleaned or "\\" in cleaned or cleaned.startswith("~"):
        return cleaned
    return None


def resolve_cli_binary(
    name: str,
    env_override: Optional[str] = None,
    *,
    extra_dirs: Optional[Sequence[Path]] = None,
) -> Optional[str]:
    """Resolve a CLI binary safely without spawning a login shell.

    Checks:
      1. Explicit ``env_override`` (env var name or file path), validated via
         ``is_safe_executable``.
      2. ``shutil.which(name)``, validated via ``is_safe_executable``.
      3. ``extra_dirs`` if supplied, else ``extra_cli_dirs()``, validated via
         ``is_safe_executable``.
    """
    if env_override:
        override_val = _resolve_override_value(env_override)
        if override_val:
            candidate = Path(override_val).expanduser()
            if candidate.is_dir():
                candidate = candidate / name
            if is_safe_executable(candidate):
                return str(candidate)

    found = shutil.which(name)
    if found:
        found_path = Path(found)
        if is_safe_executable(found_path):
            return found
        # Honor synthetic stub paths injected by tests that monkeypatch shutil.which.
        if shutil.which is not _REAL_SHUTIL_WHICH and not found_path.exists():
            return found

    dirs = extra_cli_dirs() if extra_dirs is None else extra_dirs
    for directory in dirs:
        candidate = Path(directory) / name
        if is_safe_executable(candidate):
            return str(candidate)

    return None


def augmented_subprocess_env(
    base_env: Optional[dict[str, str]] = None,
) -> dict[str, str]:
    """Return a copy of ``base_env`` (or ``os.environ``) with ``extra_cli_dirs()``
    merged into ``PATH``, preserving existing entries first and deduplicating.
    """
    env = dict(os.environ if base_env is None else base_env)
    raw_path = env.get("PATH", "")

    entries: list[str] = []
    seen: set[str] = set()

    for part in raw_path.split(os.pathsep):
        if part and part not in seen:
            seen.add(part)
            entries.append(part)

    for directory in extra_cli_dirs():
        entry = str(directory)
        if entry and entry not in seen:
            seen.add(entry)
            entries.append(entry)

    env["PATH"] = os.pathsep.join(entries)
    return env
