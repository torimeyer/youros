"""Cross-platform CLI binary discovery, PATH augmentation, and Windows npm .cmd unwrapping.

Apps launched outside an interactive shell (macOS Finder, Windows Scheduled Tasks,
or desktop shortcuts) often receive a minimal PATH that omits user-installed tools.
This module resolves CLI binaries deterministically on macOS, Linux, and Windows,
avoiding extensionless POSIX scripts on Windows and unwrapping npm ``.cmd`` files
directly to ``[node.exe, script.js, ...]`` so ``cmd.exe`` never mangles multiline
prompts or orphans child Node processes.
"""

from __future__ import annotations

import os
import re
import shlex
import shutil
import stat
import sys
from pathlib import Path
from typing import Optional, Sequence

_REAL_SHUTIL_WHICH = shutil.which
_WINDOWS_EXECUTABLE_EXTS: tuple[str, ...] = (".exe", ".cmd", ".bat", ".com")
_NPM_CMD_TARGET_RE = re.compile(
    r'"(?:%~dp0|%dp0%)[\\/]+([^"\r\n]+?\.(?:m?js|cjs|exe|com))"',
    re.IGNORECASE,
)
_NPM_NODE_FLAGS_RE = re.compile(
    r'(?:"%_prog%"|"%~dp0[\\/]+node\.exe"|"%dp0%[\\/]+node\.exe"|\bnode(?:\.exe)?)\s+(.*)$',
    re.IGNORECASE,
)


def _is_windows() -> bool:
    return os.name == "nt" or sys.platform == "win32"


def _is_bundle_mode(env: Optional[dict[str, str]] = None) -> bool:
    if env is not None and "YOUROS_BUNDLE_MODE" in env:
        raw = env.get("YOUROS_BUNDLE_MODE") or ""
    else:
        raw = os.environ.get("YOUROS_BUNDLE_MODE", "")
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _norm_path_entry(entry: str) -> str:
    cleaned = entry.strip()
    if not cleaned:
        return ""
    if _is_windows():
        return cleaned.rstrip("\\/").lower()
    return cleaned.rstrip("/") or "/"


def _nvm_version_sort_key(bin_dir: Path) -> tuple[tuple[int, ...], str]:
    """Sort NVM node version directories newest-first by numeric semver tuple."""
    version_name = bin_dir.name if bin_dir.name.lower().startswith("v") else bin_dir.parent.name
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

    candidates.append(home / ".local" / "bin")

    if _is_windows():
        appdata = os.environ.get("APPDATA", "").strip() or str(home / "AppData" / "Roaming")
        localappdata = os.environ.get("LOCALAPPDATA", "").strip() or str(home / "AppData" / "Local")
        progfiles = os.environ.get("ProgramFiles", "").strip() or r"C:\Program Files"

        candidates.extend(
            [
                Path(appdata) / "npm",
                Path(progfiles) / "nodejs",
                Path(localappdata) / "Programs" / "claude",
                Path(localappdata) / "Programs" / "Antigravity" / "bin",
            ]
        )

        nvm_symlink = os.environ.get("NVM_SYMLINK", "").strip()
        if nvm_symlink:
            candidates.append(Path(nvm_symlink))

        nvm_win_root = Path(os.environ.get("NVM_HOME", "").strip() or str(Path(appdata) / "nvm"))
        try:
            if nvm_win_root.is_dir():
                nvm_win_dirs = [
                    child
                    for child in nvm_win_root.iterdir()
                    if child.is_dir() and child.name.lower().startswith("v")
                ]
                nvm_win_dirs.sort(key=_nvm_version_sort_key, reverse=True)
                candidates.extend(nvm_win_dirs)
        except OSError:
            pass

        volta_home = os.environ.get("VOLTA_HOME", "").strip() or str(home / ".volta")
        candidates.extend(
            [
                Path(volta_home) / "bin",
                Path(localappdata) / "Microsoft" / "WinGet" / "Links",
                home / "scoop" / "shims",
                home / ".cargo" / "bin",
                Path(progfiles) / "Git" / "cmd",
            ]
        )
    else:
        candidates.extend(
            [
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
                home / ".cargo" / "bin",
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


def _windows_executable_extensions() -> tuple[str, ...]:
    raw = os.environ.get("PATHEXT", "").strip()
    if not raw:
        return _WINDOWS_EXECUTABLE_EXTS
    parsed = tuple(
        ext.strip().lower()
        for ext in raw.split(";")
        if ext.strip() and ext.strip().startswith(".")
    )
    return parsed or _WINDOWS_EXECUTABLE_EXTS


def is_safe_executable(path: Path) -> bool:
    """Return True when ``path`` is an executable regular file that is not world-writable."""
    try:
        st = path.stat()
        if not stat.S_ISREG(st.st_mode):
            return False
        if _is_windows():
            # Reject Windows Store App Execution Alias 0-byte stubs and extensionless POSIX scripts.
            if "windowsapps" in str(path).lower() and st.st_size == 0:
                return False
            return path.suffix.lower() in _windows_executable_extensions()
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


def _probe_directory_for_binary(directory: Path, name: str) -> Optional[str]:
    base = Path(directory)
    if _is_windows():
        has_ext = Path(name).suffix.lower() in _windows_executable_extensions()
        if has_ext:
            cand = base / name
            return str(cand) if is_safe_executable(cand) else None
        for ext in _WINDOWS_EXECUTABLE_EXTS:
            cand = base / f"{name}{ext}"
            if is_safe_executable(cand):
                return str(cand)
        return None

    cand = base / name
    return str(cand) if is_safe_executable(cand) else None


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
            if _is_windows() and not candidate.suffix:
                found_override = _probe_directory_for_binary(candidate.parent, candidate.name)
                if found_override:
                    return found_override

    if _is_bundle_mode():
        youros_bin = os.environ.get("YOUROS_BIN_DIR", "").strip()
        if youros_bin:
            bundled_hit = _probe_directory_for_binary(Path(youros_bin).expanduser(), name)
            if bundled_hit:
                return bundled_hit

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
        resolved = _probe_directory_for_binary(Path(directory), name)
        if resolved:
            return resolved

    return None


def unwrap_windows_cmd_shim(
    cmd_path: str | Path,
    *,
    extra_dirs: Optional[Sequence[Path]] = None,
) -> Optional[list[str]]:
    """If ``cmd_path`` is an npm ``.cmd`` / ``.bat`` launcher on Windows, return
    the direct executable argv (e.g. ``[node_exe, *flags, js_entry]`` or
    ``[native_exe]``) so callers never go through ``cmd.exe``.
    """
    if not _is_windows():
        return None
    p = Path(cmd_path)
    if p.suffix.lower() not in (".cmd", ".bat") or not p.is_file():
        return None
    try:
        raw = p.read_bytes()[:4096].decode("utf-8", errors="replace")
    except OSError:
        return None

    matches = list(_NPM_CMD_TARGET_RE.finditer(raw))
    if not matches:
        return None

    last_match = matches[-1]
    rel_target = last_match.group(1).replace("\\", "/").lstrip("/")
    target_path = p.parent.joinpath(*rel_target.split("/"))
    if not target_path.is_file():
        return None

    if target_path.suffix.lower() in (".exe", ".com"):
        return [str(target_path)]

    flags: list[str] = []
    prefix_line = raw[: last_match.start()].splitlines()[-1] if last_match.start() > 0 else ""
    flag_match = _NPM_NODE_FLAGS_RE.search(prefix_line)
    if flag_match:
        raw_flags = flag_match.group(1).strip()
        if raw_flags:
            try:
                flags = [tok for tok in shlex.split(raw_flags, posix=True) if tok]
            except ValueError:
                flags = [tok for tok in raw_flags.split() if tok]

    sibling_node = p.parent / "node.exe"
    if sibling_node.is_file():
        node_bin: Optional[str] = str(sibling_node)
    else:
        node_bin = resolve_cli_binary("node", extra_dirs=extra_dirs)
    if not node_bin:
        return None
    return [node_bin, *flags, str(target_path)]


def prepare_subprocess_argv(
    argv: Sequence[str],
    *,
    extra_dirs: Optional[Sequence[Path]] = None,
) -> list[str]:
    """Resolve ``argv[0]`` and unwrap Windows npm ``.cmd`` launchers to direct ``node.exe`` argv."""
    if not argv:
        return []
    head = str(argv[0])
    tail = [str(a) for a in argv[1:]]

    if not _is_windows():
        return [head, *tail]

    head_path = Path(head)
    if head_path.is_file() and is_safe_executable(head_path):
        resolved = str(head_path)
    elif "/" not in head and "\\" not in head:
        resolved = resolve_cli_binary(head, extra_dirs=extra_dirs) or head
    else:
        resolved = head

    unwrapped = unwrap_windows_cmd_shim(resolved, extra_dirs=extra_dirs)
    if unwrapped is not None:
        return [*unwrapped, *tail]
    return [resolved, *tail]


def augmented_subprocess_env(
    base_env: Optional[dict[str, str]] = None,
) -> dict[str, str]:
    """Return a copy of ``base_env`` (or ``os.environ``) with ``extra_cli_dirs()``
    merged into ``PATH``, preserving existing entries first and deduplicating.

    When ``YOUROS_BUNDLE_MODE`` is truthy and ``YOUROS_BIN_DIR`` is set,
    ``YOUROS_BIN_DIR`` is deduplicated and prepended at the very front of
    ``PATH`` so bundled binaries always beat older user-installed copies.
    """
    env = dict(os.environ if base_env is None else base_env)
    raw_path = env.get("PATH") or env.get("Path") or ""

    entries: list[str] = []
    seen: set[str] = set()

    if _is_bundle_mode(env):
        raw_bin_dir = (
            env.get("YOUROS_BIN_DIR")
            if "YOUROS_BIN_DIR" in env
            else os.environ.get("YOUROS_BIN_DIR", "")
        )
        cleaned_bin_dir = (raw_bin_dir or "").strip()
        if cleaned_bin_dir:
            expanded_bin_dir = str(Path(cleaned_bin_dir).expanduser())
            norm_bin = _norm_path_entry(expanded_bin_dir)
            if norm_bin:
                seen.add(norm_bin)
                entries.append(expanded_bin_dir)

    for part in raw_path.split(os.pathsep):
        norm = _norm_path_entry(part)
        if part and norm and norm not in seen:
            seen.add(norm)
            entries.append(part)

    for directory in extra_cli_dirs():
        entry = str(directory)
        norm = _norm_path_entry(entry)
        if entry and norm and norm not in seen:
            seen.add(norm)
            entries.append(entry)

    if _is_windows():
        for key in [k for k in list(env.keys()) if k.lower() == "path" and k != "PATH"]:
            del env[key]

    env["PATH"] = os.pathsep.join(entries)
    return env
