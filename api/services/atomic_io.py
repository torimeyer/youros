"""Atomic file write helpers for myOS data stores.

Every JSON store under ``api/services/*_store.py`` persists user state
(tasks, settings, labels, threads, templates, chat history, etc.).
Before this helper they all called ``path.write_text(json.dumps(...))``
which is a non-atomic write: the old file is truncated first, then new
bytes are written. A SIGKILL, power loss, disk-full error, or OS crash
between those two steps leaves an empty or partial file and Tori loses
state. Replacing the direct writes with ``atomic_write_text`` writes to
a sibling ``.tmp`` file and ``os.replace``'s it into place. On POSIX
``os.replace`` is an atomic rename so the final path either points at
the old content or the new content, never a half-written file.
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
from pathlib import Path
from typing import Any, Optional, Union

# Owner read/write only. Pass as ``mode=`` for files that hold secrets
# (OAuth tokens, personal access tokens, client credentials).
SECRET_FILE_MODE = 0o600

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
        os.replace(tmp, p)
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
