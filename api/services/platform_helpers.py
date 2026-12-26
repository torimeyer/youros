"""Cross platform helpers for opening files, copying text, sending notifications, and linking directories.

yourOS runs on macOS, Linux, and Windows. Instead of sprinkling platform checks
throughout the code base, everything goes through this module. Each helper
detects the platform once and dispatches to the right underlying command.

None of these helpers raise on failure. They return a boolean so callers can
decide whether to fall back to something else (for example, showing a message
in the UI instead of opening a system notification).
"""

from __future__ import annotations

import os
import platform
import shutil
import stat
import subprocess
from datetime import date, datetime
from pathlib import Path
from typing import Union


def current_platform() -> str:
    """Return 'macos', 'linux', 'windows', or 'unknown'.

    Wraps platform.system so tests can mock one function instead of chasing
    every call site.
    """
    system = platform.system().lower()
    if system == "darwin":
        return "macos"
    if system == "linux":
        return "linux"
    if system == "windows":
        return "windows"
    return "unknown"


def is_linux() -> bool:
    return current_platform() == "linux"


def is_macos() -> bool:
    return current_platform() == "macos"


def is_windows() -> bool:
    return current_platform() == "windows"


def open_path(path: Union[str, Path]) -> bool:
    """Open a file, folder, or URL in the default application.

    On macOS this uses `open`. On Linux it uses `xdg-open`. Returns True if
    the command launched, False otherwise. It does not wait for the opened
    app to exit.
    """
    target = str(path)
    kind = current_platform()
    if kind == "macos":
        cmd = ["open", target]
    elif kind == "linux":
        if not shutil.which("xdg-open"):
            return False
        cmd = ["xdg-open", target]
    elif kind == "windows":
        try:
            os.startfile(target)  # type: ignore[attr-defined]
            return True
        except (OSError, AttributeError):
            return False
    else:
        return False

    try:
        subprocess.Popen(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return True
    except (OSError, FileNotFoundError):
        return False


def clipboard_copy(text: str) -> bool:
    """Copy text to the system clipboard.

    macOS uses `pbcopy`. Linux tries `wl-copy` (Wayland) first, then
    `xclip`, then `xsel`. Windows uses PowerShell `Set-Clipboard`.
    Returns True on success.
    """
    kind = current_platform()
    if kind == "macos":
        return _run_with_stdin(["pbcopy"], text)

    if kind == "linux":
        # Wayland first because new Linux desktops default to it.
        if shutil.which("wl-copy"):
            return _run_with_stdin(["wl-copy"], text)
        if shutil.which("xclip"):
            return _run_with_stdin(["xclip", "-selection", "clipboard"], text)
        if shutil.which("xsel"):
            return _run_with_stdin(["xsel", "--clipboard", "--input"], text)
        return False

    if kind == "windows":
        return _run_with_stdin(
            [
                "powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                "[Console]::InputEncoding = [System.Text.Encoding]::UTF8; $input | Set-Clipboard",
            ],
            text,
        )

    return False


def notify(title: str, message: str) -> bool:
    """Show a system notification.

    On macOS this uses `osascript`. On Linux it uses `notify-send` if
    available. On Windows it shows a toast. Returns True on success.
    """
    kind = current_platform()
    if kind == "macos":
        script = f'display notification "{_escape(message)}" with title "{_escape(title)}"'
        return _run(["osascript", "-e", script])

    if kind == "linux":
        if not shutil.which("notify-send"):
            return False
        return _run(["notify-send", title, message])

    if kind == "windows":
        safe_title = _escape_xml(title)
        safe_msg = _escape_xml(message)
        ps_script = (
            "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] > $null; "
            "[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] > $null; "
            f"$xml = '<toast><visual><binding template=\"ToastGeneric\"><text>{safe_title}</text><text>{safe_msg}</text></binding></visual></toast>'; "
            "$doc = New-Object Windows.Data.Xml.Dom.XmlDocument; "
            "$doc.LoadXml($xml); "
            "$toast = [Windows.UI.Notifications.ToastNotification]::new($doc); "
            "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('yourOS').Show($toast)"
        )
        return _run(
            [
                "powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                ps_script,
            ]
        )

    return False


def is_dir_link(path: Union[str, Path]) -> bool:
    """Return True if ``path`` is a symbolic link or Windows NTFS directory junction."""
    p = Path(path)
    try:
        if p.is_symlink():
            return True
    except OSError:
        pass
    # Path.is_junction only exists on Python 3.12+, so read the reparse tag.
    try:
        tag = getattr(os.lstat(p), "st_reparse_tag", 0)
    except (OSError, ValueError):
        return False
    return bool(tag) and tag == getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", None)


def remove_dir_link(link: Union[str, Path]) -> bool:
    """Remove a directory link itself, never anything inside its target.

    Returns False, touching nothing, when ``link`` is a real folder.
    """
    p = Path(link)
    if not is_dir_link(p):
        return False
    try:
        os.unlink(p)
        return True
    except OSError:
        pass
    try:
        # Refuses to remove a folder that has contents, so it stays safe.
        os.rmdir(p)
        return True
    except OSError:
        return False


def detach_dir_links(root: Union[str, Path]) -> bool:
    """On Windows, remove every directory link under ``root`` before it is deleted.

    Agent workspaces link to the real task store and ``node_modules``. Git for
    Windows can walk through an NTFS junction while deleting a workspace, which
    would erase the user's real files, so callers must run this first and must
    not delete ``root`` when it returns False. macOS and Linux tools never
    follow links while deleting, so there it does nothing.
    """
    if not is_windows():
        return True
    base = Path(root)
    if is_dir_link(base):
        return False
    pending = [base]
    while pending:
        folder = pending.pop()
        try:
            with os.scandir(folder) as entries:
                children = [Path(entry.path) for entry in entries]
        except FileNotFoundError:
            continue
        except OSError:
            return False
        for child in children:
            if is_dir_link(child):
                if child.is_dir() or not child.is_file():
                    if not remove_dir_link(child):
                        return False
            elif child.is_dir():
                pending.append(child)
    return True


def create_dir_link(target: Union[str, Path], link: Union[str, Path]) -> bool:
    """Create a directory link from ``link`` pointing to ``target``.

    On Windows, creates an NTFS directory junction via ``_winapi.CreateJunction``
    first (requiring zero Administrator or Developer Mode privileges), falling
    back to ``os.symlink(..., target_is_directory=True)``. On POSIX, uses
    ``os.symlink``. Returns True on success.
    """
    src = Path(target)
    dst = Path(link)
    dst.parent.mkdir(parents=True, exist_ok=True)

    if os.name == "nt":
        try:
            import _winapi  # type: ignore[import-not-found]

            _winapi.CreateJunction(str(src.resolve()), str(dst))
            return True
        except Exception:
            pass

    try:
        os.symlink(str(src), str(dst), target_is_directory=True)
        return True
    except OSError:
        return False


def _run_with_stdin(cmd: list[str], text: str) -> bool:
    try:
        kwargs: dict = {
            "stdin": subprocess.PIPE,
            "stdout": subprocess.DEVNULL,
            "stderr": subprocess.DEVNULL,
        }
        if os.name == "nt":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.Popen(cmd, **kwargs)
        proc.communicate(input=text.encode("utf-8"), timeout=5)
        return proc.returncode == 0
    except (OSError, FileNotFoundError, subprocess.TimeoutExpired):
        return False


def _run(cmd: list[str]) -> bool:
    try:
        kwargs: dict = {
            "stdout": subprocess.DEVNULL,
            "stderr": subprocess.DEVNULL,
            "timeout": 5,
        }
        if os.name == "nt":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        result = subprocess.run(cmd, **kwargs)
        return result.returncode == 0
    except (OSError, FileNotFoundError, subprocess.TimeoutExpired):
        return False


def _escape(text: str) -> str:
    """Escape a string for inclusion in an osascript string literal."""
    return text.replace("\\", "\\\\").replace('"', '\\"')


def _escape_xml(text: str) -> str:
    """Escape a string for XML toast content and single-quoted PowerShell literal."""
    escaped = (
        text.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )
    return escaped.replace("'", "''")


def strftime_portable(value: Union[date, datetime], fmt: str) -> str:
    """``strftime`` that accepts ``%-I`` style unpadded codes on every OS.

    Windows spells them ``%#I`` and raises ValueError on ``%-I``.
    """
    if os.name == "nt":
        fmt = fmt.replace("%-", "%#")
    return value.strftime(fmt)
