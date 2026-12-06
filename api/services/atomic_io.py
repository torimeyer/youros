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
from pathlib import Path
from typing import Any, Optional, Union

# Owner read/write only. Pass as ``mode=`` for files that hold secrets
# (OAuth tokens, personal access tokens, client credentials).
SECRET_FILE_MODE = 0o600


def atomic_write_bytes(
    path: Union[str, Path], content: bytes, *, mode: Optional[int] = None
) -> None:
    """Write ``content`` to ``path`` atomically.

    Creates parent dirs if missing, writes to ``<path>.tmp``, flushes +
    fsyncs the temp file, then ``os.replace``s it onto the target path.
    If any step fails the temp file is removed and the original path is
    untouched.

    When ``mode`` is given, the temp file gets exactly that mode before
    any byte is written, so the final file never exists with looser
    permissions, not even for an instant (→3190).
    """
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + ".tmp")
    try:
        # Open, write, flush, fsync. fsync forces the bytes to disk
        # before the rename so a crash right after os.replace cannot
        # resurrect the old content with a half-flushed buffer.
        flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
        fd = os.open(tmp, flags, 0o666 if mode is None else mode)
        if mode is not None:
            # O_CREAT's mode is filtered by the umask and ignored when a
            # leftover temp file already exists, so set it explicitly.
            os.fchmod(fd, mode)
        with os.fdopen(fd, "wb") as f:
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
