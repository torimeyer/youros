"""Local text index of saved conversations, so searching them is instant.

Conversations are JSONL files that together run to gigabytes, but the words
people actually said are a tiny share of that. This keeps just those words in
one SQLite file under the yourOS data root (owner-only, never leaves the
machine) and reads only what was added since the last search.

All functions here block on disk. Call them through ``asyncio.to_thread``.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import threading
from contextlib import closing
from pathlib import Path
from typing import Iterable

from services.youros_paths import data_path

# Bump when the table layout or the text cleanup changes: the index is only a
# copy, so it is rebuilt from the conversations.
_SCHEMA_VERSION = 1
_SNIPPET_BEFORE = 50
_SNIPPET_LENGTH = 180
# The index matches three letters or more; shorter words use a plain scan.
_MIN_INDEXED_WORD = 3

_lock = threading.Lock()
# Blocks the tools add around what was said. Nobody searches for these.
_MACHINE_BLOCK_RE = re.compile(
    r"<(system-reminder|task-notification|local-command-caveat)>.*?</\1>", re.DOTALL
)

# Formatting marks that are noise in a one-line quote.
_MARKDOWN_RE = re.compile(r"\*\*|`|^\s*(?:#+|[-*>])\s+", re.MULTILINE)


def _db_path() -> Path:
    return data_path("cache", "conversations.db")


def _connect() -> sqlite3.Connection:
    path = _db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    # Create it owner-only before SQLite opens it; its side files copy the mode.
    os.close(os.open(path, os.O_CREAT | os.O_RDWR, 0o600))
    conn = sqlite3.connect(path)
    if conn.execute("PRAGMA user_version").fetchone()[0] != _SCHEMA_VERSION:
        conn.executescript(
            f"""
            DROP TABLE IF EXISTS files;
            DROP TABLE IF EXISTS messages;
            DROP TABLE IF EXISTS words;
            CREATE TABLE files (path TEXT PRIMARY KEY, offset INTEGER, mtime_ns INTEGER);
            CREATE TABLE messages (id INTEGER PRIMARY KEY, path TEXT, ts TEXT, text TEXT);
            CREATE INDEX messages_path ON messages (path);
            CREATE VIRTUAL TABLE words USING fts5(
                text, content='messages', content_rowid='id', tokenize='trigram'
            );
            PRAGMA user_version = {_SCHEMA_VERSION};
            """
        )
    return conn


def _message_text(entry: dict) -> str:
    """Return what was said in one conversation line, or an empty string."""
    if entry.get("type") not in ("user", "assistant") or entry.get("isMeta") is True:
        return ""
    message = entry.get("message")
    content = message.get("content", "") if isinstance(message, dict) else ""
    if isinstance(content, list):
        parts = [
            p if isinstance(p, str) else p.get("text", "")
            for p in content
            if isinstance(p, (str, dict))
        ]
        content = "\n".join(p for p in parts if isinstance(p, str))
    if not isinstance(content, str):
        return ""
    return _MACHINE_BLOCK_RE.sub("", content).strip()


def _forget(conn: sqlite3.Connection, path: str) -> None:
    conn.execute(
        "INSERT INTO words (words, rowid, text) "
        "SELECT 'delete', id, text FROM messages WHERE path = ?",
        (path,),
    )
    conn.execute("DELETE FROM messages WHERE path = ?", (path,))
    conn.execute("DELETE FROM files WHERE path = ?", (path,))


def _read_new_lines(conn: sqlite3.Connection, path: str, offset: int) -> int:
    """Index complete lines from ``offset`` on. Returns where to resume."""
    with open(path, "rb") as f:
        f.seek(offset)
        for raw in f:
            if not raw.endswith(b"\n"):
                # Still being written, unless it is already a whole entry.
                try:
                    json.loads(raw)
                except ValueError:
                    break
            offset += len(raw)
            if b'"user"' not in raw and b'"assistant"' not in raw:
                continue
            try:
                entry = json.loads(raw)
            except ValueError:
                continue
            text = _message_text(entry) if isinstance(entry, dict) else ""
            if text:
                row = conn.execute(
                    "INSERT INTO messages (path, ts, text) VALUES (?, ?, ?)",
                    (path, str(entry.get("timestamp") or ""), text),
                )
                conn.execute(
                    "INSERT INTO words (rowid, text) VALUES (?, ?)", (row.lastrowid, text)
                )
    return offset


def _sync(conn: sqlite3.Connection, files: Iterable[Path]) -> None:
    known = {
        path: (offset, mtime)
        for path, offset, mtime in conn.execute("SELECT path, offset, mtime_ns FROM files")
    }
    seen: set[str] = set()
    for file in files:
        path = str(file)
        try:
            stat = file.stat()
        except OSError:
            continue
        seen.add(path)
        offset, mtime = known.get(path, (0, None))
        if mtime == stat.st_mtime_ns:
            continue
        # Conversations only grow. Anything else means the file was replaced.
        if mtime is not None and stat.st_size <= offset:
            _forget(conn, path)
            offset = 0
        try:
            offset = _read_new_lines(conn, path, offset)
        except OSError:
            continue
        conn.execute(
            "INSERT OR REPLACE INTO files VALUES (?, ?, ?)", (path, offset, stat.st_mtime_ns)
        )
    for path in known.keys() - seen:
        _forget(conn, path)
    conn.commit()


def _snippet(text: str, words: list[str]) -> str:
    """One line of ``text`` around the first word that matched."""
    flat = " ".join(_MARKDOWN_RE.sub("", text).split())
    lowered = flat.lower()
    phrase_at = lowered.find(" ".join(words))
    at = phrase_at if phrase_at >= 0 else max(0, lowered.find(words[0]))
    start = max(0, at - _SNIPPET_BEFORE)
    if start:
        # Do not begin in the middle of a word.
        space = flat.find(" ", start, at)
        start = space + 1 if space >= 0 else start
    end = start + _SNIPPET_LENGTH
    return ("…" if start else "") + flat[start:end].strip() + ("…" if end < len(flat) else "")


def search_conversations(files: Iterable[Path], query: str) -> list[dict]:
    """Find conversations with one message containing every word in ``query``.

    Returns ``{"path", "snippet", "ts"}``, one per conversation. Messages with
    the exact phrase come first, then the most recent.
    """
    words = query.lower().split()
    if not words:
        return []
    clauses: list[str] = []
    params: list[str] = []
    indexed = [w for w in words if len(w) >= _MIN_INDEXED_WORD]
    if indexed:
        clauses.append("id IN (SELECT rowid FROM words WHERE words MATCH ?)")
        params.append(" AND ".join('"' + w.replace('"', '""') + '"' for w in indexed))
    for word in words:
        if len(word) < _MIN_INDEXED_WORD:
            clauses.append("instr(lower(text), ?) > 0")
            params.append(word)

    with _lock, closing(_connect()) as conn:
        _sync(conn, files)
        rows = conn.execute(
            "SELECT path, ts, text FROM messages WHERE "
            + " AND ".join(clauses)
            + " ORDER BY instr(lower(text), ?) > 0 DESC, ts DESC",
            [*params, " ".join(words)],
        )
        found: dict[str, dict] = {}
        for path, ts, text in rows:
            if path not in found:
                found[path] = {"path": path, "ts": ts, "snippet": _snippet(text, words)}
    return list(found.values())
