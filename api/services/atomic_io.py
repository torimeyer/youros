"""Atomic file write helpers for myOS data stores.

Every JSON store under ``api/services/*_store.py`` persists user state
(tasks, settings, labels, threads, templates, chat history, etc.).
Before this helper they all called ``path.write_text(json.dumps(...))``
which is a non-atomic write: the old file is truncated first, then new
bytes are written. A SIGKILL, power loss, disk-full error, or OS crash
between those two steps leaves an empty or partial file and the user loses
state. Replacing the direct writes with ``atomic_write_text`` writes to
a sibling ``.tmp`` file and ``os.replace``'s it into place. On POSIX
``os.replace`` is an atomic rename so the final path either points at
the old content or the new content, never a half-written file.
"""

from __future__ import annotations

import contextlib
import copy
import json
import logging
import os
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable, Iterator, Optional, Union

try:
    import fcntl as _fcntl
except ImportError:  # pragma: no cover - Windows
    _fcntl = None  # type: ignore[assignment]

try:
    import msvcrt as _msvcrt
except ImportError:  # pragma: no cover - POSIX
    _msvcrt = None  # type: ignore[assignment]

logger = logging.getLogger(__name__)

# Owner read/write only. Pass as ``mode=`` for files that hold secrets
# (OAuth tokens, personal access tokens, client credentials).
SECRET_FILE_MODE = 0o600


def _is_windows() -> bool:
    return os.name == "nt" or sys.platform == "win32"


def _read_umask_once() -> int:
    """Read the process umask a single time, at import.

    ``os.umask`` can only be read by setting it, which changes the whole
    process for an instant. Doing that on every write races with other
    threads creating files. Read it once here, while only one thread is
    importing, and reuse the value.
    """
    val = os.umask(0o022)
    os.umask(val)
    return val


_UMASK = _read_umask_once()


def _current_umask() -> int:
    return _UMASK


def _replace_with_retry(src: Path, dst: Path) -> None:
    """Atomically replace ``dst`` with ``src``, retrying transient Windows sharing locks."""
    if not _is_windows():
        os.replace(src, dst)
        return

    max_attempts = 6
    for attempt in range(max_attempts):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if attempt + 1 >= max_attempts:
                raise
            time.sleep(0.015 * (attempt + 1))


def replace_file(src: Union[str, Path], dst: Union[str, Path]) -> None:
    """``os.replace`` that waits out another program briefly holding ``dst`` on Windows."""
    _replace_with_retry(Path(src), Path(dst))


def atomic_write_bytes(
    path: Union[str, Path], content: bytes, *, mode: Optional[int] = None
) -> None:
    """Write ``content`` to ``path`` atomically.

    Creates parent dirs if missing, writes to a unique sibling temp file
    via ``tempfile.mkstemp``, flushes and fsyncs it, then ``os.replace``s
    it onto the target path. Using a unique temp file per call ensures
    concurrent writers never truncate each other's in-flight temp file.
    If any step fails the temp file is removed and the original path is
    untouched.

    When ``mode`` is given, the temp file gets exactly that mode before
    any byte is written, so the final file never exists with looser
    permissions, not even for an instant (→3190).
    """
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_str = tempfile.mkstemp(
        dir=str(p.parent), prefix=f".{p.name}.", suffix=".tmp"
    )
    tmp = Path(tmp_str)
    try:
        # os.fchmod does not exist on Windows, where NTFS ACLs (secret_files.py)
        # do this job instead.
        if hasattr(os, "fchmod"):
            if mode is not None:
                # mkstemp creates files with 0o600; set the requested mode explicitly.
                os.fchmod(fd, mode)
            else:
                # Preserve standard umask-filtered permissions for non-secret files.
                os.fchmod(fd, 0o666 & ~_current_umask())
        # Write, flush, fsync. fsync forces the bytes to disk before the
        # rename so a crash right after os.replace cannot resurrect the old
        # content with a half-flushed buffer.
        with os.fdopen(fd, "wb") as f:
            fd = -1  # Ownership transferred to the file object.
            f.write(content)
            f.flush()
            try:
                os.fsync(f.fileno())
            except OSError:
                # fsync can fail on some filesystems (tmpfs under test
                # fixtures for example). The rename is still safer than
                # a direct write so do not abort the save.
                pass
        _replace_with_retry(tmp, p)
    except Exception:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
        raise


def atomic_write_text(
    path: Union[str, Path], content: str, *, mode: Optional[int] = None
) -> None:
    """Write ``content`` (UTF-8) to ``path`` atomically.

    See :func:`atomic_write_bytes` for the guarantees and ``mode``.
    """
    atomic_write_bytes(path, content.encode("utf-8"), mode=mode)


def atomic_write_json(
    path: Union[str, Path], data: Any, *, indent: int = 2, mode: Optional[int] = None
) -> None:
    """Serialize ``data`` and write it atomically. Convenience wrapper
    around :func:`atomic_write_text` so stores do not have to repeat
    the ``json.dumps(..., indent=2)`` incantation on every save.
    """
    atomic_write_text(
        path, json.dumps(data, indent=indent, ensure_ascii=False), mode=mode
    )


@contextlib.contextmanager
def exclusive_file_lock(
    lock_path: Union[str, Path], *, timeout_seconds: Optional[float] = None
) -> Iterator[None]:
    """Acquire a cross-process exclusive lock on a dedicated sidecar ``.lock`` file.

    Uses ``fcntl.flock`` on POSIX and ``msvcrt.locking`` byte-range locking on
    Windows. Always pass a dedicated ``.lock`` path rather than the data file
    itself so Windows mandatory byte locks never block concurrent readers.

    When *timeout_seconds* is ``None``, blocks until acquired (POSIX) or up to
    10 seconds (Windows). When *timeout_seconds* is provided, polls with
    non-blocking locks and raises ``TimeoutError`` if the deadline expires.
    """
    lp = Path(lock_path)
    lp.parent.mkdir(parents=True, exist_ok=True)

    if _fcntl is not None and not _is_windows():
        with open(lp, "a+", encoding="utf-8") as fh:
            if timeout_seconds is None:
                _fcntl.flock(fh.fileno(), _fcntl.LOCK_EX)
            else:
                deadline = time.monotonic() + max(0.0, float(timeout_seconds))
                while True:
                    try:
                        _fcntl.flock(fh.fileno(), _fcntl.LOCK_EX | _fcntl.LOCK_NB)
                        break
                    except BlockingIOError as exc:
                        if time.monotonic() >= deadline:
                            raise TimeoutError(f"Timed out acquiring lock {lp}") from exc
                        time.sleep(0.02)
            try:
                yield
            finally:
                try:
                    _fcntl.flock(fh.fileno(), _fcntl.LOCK_UN)
                except OSError:
                    pass
        return

    if _msvcrt is not None:
        with open(lp, "a+b") as fh:
            fh.seek(0, os.SEEK_END)
            if fh.tell() == 0:
                fh.write(b"0")
                fh.flush()
            effective_timeout = 10.0 if timeout_seconds is None else max(0.0, float(timeout_seconds))
            deadline = time.monotonic() + effective_timeout
            while True:
                try:
                    fh.seek(0)
                    _msvcrt.locking(fh.fileno(), _msvcrt.LK_NBLCK, 1)
                    break
                except OSError as exc:
                    if time.monotonic() >= deadline:
                        raise TimeoutError(f"Timed out acquiring lock {lp}") from exc
                    time.sleep(0.02)
            try:
                yield
            finally:
                try:
                    fh.seek(0)
                    _msvcrt.locking(fh.fileno(), _msvcrt.LK_UNLCK, 1)
                except OSError:
                    pass
        return

    # Fallback if neither fcntl nor msvcrt exists
    yield


def quarantine_corrupt_file(path: Union[str, Path]) -> Optional[Path]:
    """Move a corrupt JSON file aside to ``<name>.corrupt.<ts_ms>`` safely.

    Returns the quarantine destination Path when moved, or None when the
    source does not exist. Raises ``OSError`` if the file exists but cannot
    be renamed aside so callers stop instead of overwriting damaged data.
    """
    p = Path(path)
    if not os.path.exists(str(p)):
        return None
    ts_ms = int(time.time() * 1000)
    dest = p.with_name(f"{p.name}.corrupt.{ts_ms}")
    seq = 1
    while seq < 1000 and os.path.exists(str(dest)):
        dest = p.with_name(f"{p.name}.corrupt.{ts_ms}.{seq}")
        seq += 1
    try:
        os.replace(p, dest)
        logger.warning("Quarantined corrupt JSON store %s to %s", p, dest)
        return dest
    except OSError:
        logger.error("Failed to quarantine corrupt JSON store %s to %s", p, dest)
        raise


def _build_default(default_factory: Union[Callable[[], Any], Any]) -> Any:
    if callable(default_factory):
        return default_factory()
    return copy.deepcopy(default_factory)


def locked_json_load(
    path: Union[str, Path],
    default_factory: Union[Callable[[], Any], Any],
    lock: Any = None,
    quarantine_corrupt: bool = True,
) -> Any:
    """Load JSON from ``path`` under an optional lock with corrupt-file quarantine.

    Quarantines ONLY on ``json.JSONDecodeError`` or when ``default_factory``
    produces a ``dict`` / ``list`` and the decoded root JSON value has a
    different type. Returns the default only when the file does not exist
    (``FileNotFoundError``) or after a corrupt file has been quarantined.
    Raises ``OSError`` / ``PermissionError`` if the file cannot be read or
    cannot be moved during quarantine so callers do not silently overwrite
    existing data with an empty default.
    """
    guard = lock if lock is not None else contextlib.nullcontext()
    p = Path(path)
    with guard:
        try:
            raw_text = p.read_text(encoding="utf-8")
        except FileNotFoundError:
            return _build_default(default_factory)

        try:
            data = json.loads(raw_text)
        except json.JSONDecodeError:
            if quarantine_corrupt:
                quarantine_corrupt_file(p)
            return _build_default(default_factory)

        default_val = _build_default(default_factory)
        if isinstance(default_val, dict) and not isinstance(data, dict):
            if quarantine_corrupt:
                quarantine_corrupt_file(p)
            return default_val
        if isinstance(default_val, list) and not isinstance(data, list):
            if quarantine_corrupt:
                quarantine_corrupt_file(p)
            return default_val
        return data

