"""Selective pre-update backup, SHA-256 manifest verification, rollback, and pruning.

Creates compact, verifiable snapshots of core user state inside ``youros_home()``
before Mac app updates (both manual drag-install upgrades and Sparkle updates).
Uses SQLite's online ``.backup()`` API for databases, copies only allowlisted
core files/directories while excluding logs, caches, transcripts, and oversized
blobs (> 50 MB), writes ``0700`` directories and ``0600`` files, and verifies
every file's SHA-256 digest before restoring a single byte during rollback.
"""

from __future__ import annotations

import contextlib
import hashlib
import hmac
import json
import os
import re
import shutil
import sqlite3
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from services.atomic_io import atomic_write_bytes, atomic_write_json
from services.youros_paths import youros_home

MANIFEST_FILENAME = "manifest.json"
MANIFEST_SCHEMA_VERSION = 1

BACKUP_DIR_MODE = 0o700
BACKUP_FILE_MODE = 0o600
MAX_BACKUP_FILE_BYTES = 50 * 1024 * 1024  # 50 MB for non-DB files
MAX_BACKUP_DB_BYTES = 512 * 1024 * 1024  # 512 MB for SQLite databases (e.g. usage_ledger.db)
MAX_BACKUP_TOTAL_BYTES = 1024 * 1024 * 1024  # 1 GB total snapshot cap

ALLOWLISTED_FILES: tuple[str, ...] = (
    "settings.json",
    "rules.json",
    "notifications.json",
    "mac_preferences.json",
    "desktop_preferences.json",
    "engine_owner.json",
    "chat_history.json",
    "threads.json",
    "reminders.json",
    "recurring_tasks.json",
    "labels.json",
    "task_labels.json",
    "task_order.json",
    "task_source.json",
    "parked_tasks.json",
    "engine-state/.ostk/agent_state.json",
    "engine-state/.ostk/deleted_agents.json",
)

ALLOWLISTED_DIRS: tuple[str, ...] = (
    "needles",
    "engine-state/.ostk/needles",
    "notes",
    "users",
    "agentfiles",
    "specs",
    "drafts",
    "files",
)

EXCLUDED_DIR_NAMES: frozenset[str] = frozenset(
    {
        "logs",
        "caches",
        "backups",
        "codex-home",
        "certs-archive",
    }
)

EXCLUDED_EXACT_FILENAMES: frozenset[str] = frozenset({"audit.jsonl"})
EXCLUDED_FILE_SUFFIXES: tuple[str, ...] = (
    ".log",
    ".out",
    ".err",
    "-wal",
    "-shm",
    "-journal",
)


def _mkdir_0700(directory: Path) -> None:
    """Create ``directory`` (and parents) ensuring 0700 permissions on created dirs."""
    missing: list[Path] = []
    curr = directory
    while not curr.exists():
        missing.append(curr)
        if curr.parent == curr:
            break
        curr = curr.parent
    directory.mkdir(parents=True, exist_ok=True)
    for item in reversed(missing):
        try:
            os.chmod(item, BACKUP_DIR_MODE)
        except OSError:
            pass
    try:
        os.chmod(directory, BACKUP_DIR_MODE)
    except OSError:
        pass


def _is_excluded_rel_path(rel_path: Path) -> bool:
    """Return True if any path segment or filename matches strict exclusions."""
    parts = rel_path.parts
    if not parts:
        return True
    for part in parts[:-1]:
        if part in EXCLUDED_DIR_NAMES or part.endswith("_cache"):
            return True
    name = parts[-1]
    if name in EXCLUDED_EXACT_FILENAMES or name in EXCLUDED_DIR_NAMES or name.endswith("_cache"):
        return True
    if any(name.endswith(suffix) for suffix in EXCLUDED_FILE_SUFFIXES):
        return True
    return False


def _is_allowed_restore_rel_path(rel_posix: str) -> bool:
    """Validate that a manifest relative path is safe and within the backup allowlist."""
    if not rel_posix or rel_posix == MANIFEST_FILENAME:
        return False
    if rel_posix.startswith("/") or "\\" in rel_posix:
        return False
    rel_path = Path(rel_posix)
    if rel_path.is_absolute() or any(part in ("", ".", "..") for part in rel_path.parts):
        return False
    if _is_excluded_rel_path(rel_path):
        return False
    if len(rel_path.parts) == 1 and rel_path.name.endswith(".db"):
        return True
    if rel_posix in ALLOWLISTED_FILES:
        return True
    for allowed_dir in ALLOWLISTED_DIRS:
        dir_parts = Path(allowed_dir).parts
        if len(rel_path.parts) > len(dir_parts) and rel_path.parts[: len(dir_parts)] == dir_parts:
            return True
    return False


def _is_critical_rel_path(rel_posix: str) -> bool:
    """Return True if ``rel_posix`` is core user state (top-level DB or allowlisted file)."""
    if rel_posix in ALLOWLISTED_FILES:
        return True
    rel_path = Path(rel_posix)
    return len(rel_path.parts) == 1 and rel_path.name.endswith(".db")


def _sha256_and_size(file_path: Path) -> tuple[str, int]:
    digest = hashlib.sha256()
    total = 0
    with open(file_path, "rb") as handle:
        while True:
            chunk = handle.read(65536)
            if not chunk:
                break
            digest.update(chunk)
            total += len(chunk)
    return digest.hexdigest(), total


def _copy_file_0600(src_path: Path, dest_path: Path) -> None:
    _mkdir_0700(dest_path.parent)
    open_flags = os.O_CREAT | os.O_WRONLY | os.O_TRUNC | getattr(os, "O_BINARY", 0)
    fd = os.open(str(dest_path), open_flags, BACKUP_FILE_MODE)
    try:
        if hasattr(os, "fchmod"):
            os.fchmod(fd, BACKUP_FILE_MODE)
        with os.fdopen(fd, "wb") as out_f:
            fd = -1
            with open(src_path, "rb") as in_f:
                shutil.copyfileobj(in_f, out_f, length=65536)
            out_f.flush()
            try:
                os.fsync(out_f.fileno())
            except OSError:
                pass
    finally:
        if fd >= 0:
            os.close(fd)


def _backup_sqlite_db_0600(src_db: Path, dest_db: Path) -> None:
    """Create a consistent SQLite snapshot using sqlite3's online .backup() API."""
    _mkdir_0700(dest_db.parent)
    # Pre-create destination file with strict 0600 mode before sqlite writes pages.
    open_flags = os.O_CREAT | os.O_WRONLY | os.O_TRUNC | getattr(os, "O_BINARY", 0)
    pre_fd = os.open(str(dest_db), open_flags, BACKUP_FILE_MODE)
    if hasattr(os, "fchmod"):
        os.fchmod(pre_fd, BACKUP_FILE_MODE)
    os.close(pre_fd)

    with contextlib.closing(sqlite3.connect(str(src_db))) as src_conn:
        with contextlib.closing(sqlite3.connect(str(dest_db))) as dst_conn:
            src_conn.backup(dst_conn)

    os.chmod(dest_db, BACKUP_FILE_MODE)


def _sanitize_version_slug(app_version: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]", "_", (app_version or "").strip())
    return cleaned or "unknown"


def create_selective_backup(
    data_dir: Optional[Path] = None,
    *,
    app_version: str,
    backup_root: Optional[Path] = None,
    max_total_bytes: int = MAX_BACKUP_TOTAL_BYTES,
) -> dict[str, Any]:
    """Create a SHA-256-manifested selective backup of ``data_dir`` (default ``youros_home()``)."""
    resolved_data_dir = Path(data_dir).expanduser() if data_dir is not None else youros_home()
    resolved_backup_root = (
        Path(backup_root).expanduser()
        if backup_root is not None
        else (resolved_data_dir / "backups")
    )
    _mkdir_0700(resolved_backup_root)

    now_utc = datetime.now(timezone.utc)
    created_at = now_utc.isoformat()
    ts_slug = now_utc.strftime("%Y%m%dT%H%M%S_%fZ")
    ver_slug = _sanitize_version_slug(app_version)

    base_name = f"backup-{ts_slug}-{ver_slug}"
    final_snapshot_dir = resolved_backup_root / base_name
    suffix = 1
    while final_snapshot_dir.exists():
        final_snapshot_dir = resolved_backup_root / f"{base_name}-{suffix}"
        suffix += 1

    staging_dir = Path(
        tempfile.mkdtemp(
            dir=str(resolved_backup_root),
            prefix=f".tmp-{base_name}-",
        )
    )
    os.chmod(staging_dir, BACKUP_DIR_MODE)

    manifest_files: dict[str, dict[str, Any]] = {}
    skipped_oversized: list[str] = []
    skipped_budget: list[str] = []
    total_bytes = 0

    try:
        if resolved_data_dir.is_dir():
            # 1. Top-level SQLite databases (primitives.db and any top-level *.db)
            db_candidates: list[Path] = []
            primitives_path = resolved_data_dir / "primitives.db"
            if primitives_path.is_file() and not primitives_path.is_symlink():
                db_candidates.append(primitives_path)
            for candidate in sorted(resolved_data_dir.glob("*.db")):
                if (
                    candidate.is_file()
                    and not candidate.is_symlink()
                    and candidate not in db_candidates
                ):
                    db_candidates.append(candidate)

            for src_db in db_candidates:
                rel_path = Path(src_db.name)
                if _is_excluded_rel_path(rel_path):
                    continue
                src_size = src_db.stat().st_size
                if src_size > MAX_BACKUP_DB_BYTES:
                    skipped_oversized.append(rel_path.as_posix())
                    continue
                if total_bytes + src_size > max_total_bytes:
                    skipped_budget.append(rel_path.as_posix())
                    continue
                dest_db = staging_dir / rel_path
                _backup_sqlite_db_0600(src_db, dest_db)
                sha256_hex, byte_size = _sha256_and_size(dest_db)
                if byte_size > MAX_BACKUP_DB_BYTES:
                    dest_db.unlink(missing_ok=True)
                    skipped_oversized.append(rel_path.as_posix())
                    continue
                if total_bytes + byte_size > max_total_bytes:
                    dest_db.unlink(missing_ok=True)
                    skipped_budget.append(rel_path.as_posix())
                    continue
                manifest_files[rel_path.as_posix()] = {
                    "sha256": sha256_hex,
                    "size": byte_size,
                }
                total_bytes += byte_size

            # 2. Allowlisted individual files
            for rel_str in ALLOWLISTED_FILES:
                rel_path = Path(rel_str)
                if _is_excluded_rel_path(rel_path):
                    continue
                src_file = resolved_data_dir / rel_path
                if not src_file.is_file() or src_file.is_symlink():
                    continue
                src_size = src_file.stat().st_size
                if src_size > MAX_BACKUP_FILE_BYTES:
                    skipped_oversized.append(rel_path.as_posix())
                    continue
                if total_bytes + src_size > max_total_bytes:
                    skipped_budget.append(rel_path.as_posix())
                    continue
                dest_file = staging_dir / rel_path
                _copy_file_0600(src_file, dest_file)
                sha256_hex, byte_size = _sha256_and_size(dest_file)
                if total_bytes + byte_size > max_total_bytes:
                    dest_file.unlink(missing_ok=True)
                    skipped_budget.append(rel_path.as_posix())
                    continue
                manifest_files[rel_path.as_posix()] = {
                    "sha256": sha256_hex,
                    "size": byte_size,
                }
                total_bytes += byte_size

            # 3. Allowlisted directories (walked safely without following symlinks)
            for dir_name in ALLOWLISTED_DIRS:
                src_root = resolved_data_dir / dir_name
                if not src_root.is_dir() or src_root.is_symlink():
                    continue
                for root_str, dirnames, filenames in os.walk(src_root, followlinks=False):
                    curr_root = Path(root_str)
                    rel_root = curr_root.relative_to(resolved_data_dir)
                    # Prune excluded subdirectories and symlinked directories in-place
                    kept_dirs: list[str] = []
                    for dname in sorted(dirnames):
                        child_dir = curr_root / dname
                        if child_dir.is_symlink():
                            continue
                        if _is_excluded_rel_path(rel_root / dname / "probe"):
                            continue
                        kept_dirs.append(dname)
                    dirnames[:] = kept_dirs

                    for fname in sorted(filenames):
                        src_file = curr_root / fname
                        if src_file.is_symlink() or not src_file.is_file():
                            continue
                        rel_file = src_file.relative_to(resolved_data_dir)
                        if _is_excluded_rel_path(rel_file):
                            continue
                        src_size = src_file.stat().st_size
                        if src_size > MAX_BACKUP_FILE_BYTES:
                            skipped_oversized.append(rel_file.as_posix())
                            continue
                        if total_bytes + src_size > max_total_bytes:
                            skipped_budget.append(rel_file.as_posix())
                            continue
                        dest_file = staging_dir / rel_file
                        _copy_file_0600(src_file, dest_file)
                        sha256_hex, byte_size = _sha256_and_size(dest_file)
                        if total_bytes + byte_size > max_total_bytes:
                            dest_file.unlink(missing_ok=True)
                            skipped_budget.append(rel_file.as_posix())
                            continue
                        manifest_files[rel_file.as_posix()] = {
                            "sha256": sha256_hex,
                            "size": byte_size,
                        }
                        total_bytes += byte_size

        skipped_critical = [
            rel_posix
            for rel_posix in (*skipped_oversized, *skipped_budget)
            if _is_critical_rel_path(rel_posix)
        ]
        skipped_count = len(skipped_oversized) + len(skipped_budget)

        manifest_payload: dict[str, Any] = {
            "schema_version": MANIFEST_SCHEMA_VERSION,
            "app_version": str(app_version),
            "created_at": created_at,
            "total_bytes": total_bytes,
            "files": manifest_files,
            "skipped_oversized_count": len(skipped_oversized),
            "skipped_budget_count": len(skipped_budget),
            "skipped_count": skipped_count,
        }
        if skipped_oversized:
            manifest_payload["skipped_oversized"] = skipped_oversized
        if skipped_budget:
            manifest_payload["skipped_budget"] = skipped_budget
        if skipped_critical:
            manifest_payload["skipped_critical"] = skipped_critical

        atomic_write_json(
            staging_dir / MANIFEST_FILENAME,
            manifest_payload,
            mode=BACKUP_FILE_MODE,
        )
        os.replace(staging_dir, final_snapshot_dir)
        os.chmod(final_snapshot_dir, BACKUP_DIR_MODE)
    except Exception:
        shutil.rmtree(staging_dir, ignore_errors=True)
        raise

    return {
        "snapshot_dir": str(final_snapshot_dir),
        "manifest_path": str(final_snapshot_dir / MANIFEST_FILENAME),
        "schema_version": MANIFEST_SCHEMA_VERSION,
        "app_version": str(app_version),
        "created_at": created_at,
        "file_count": len(manifest_files),
        "total_bytes": total_bytes,
        "files": manifest_files,
        "skipped_oversized": skipped_oversized,
        "skipped_budget": skipped_budget,
        "skipped_oversized_count": len(skipped_oversized),
        "skipped_budget_count": len(skipped_budget),
        "skipped_count": skipped_count,
        "skipped_critical": skipped_critical,
    }


def restore_selective_backup(
    snapshot_dir: Path,
    *,
    target_data_dir: Optional[Path] = None,
) -> dict[str, Any]:
    """Verify every file's SHA-256 against manifest.json first, then restore atomically."""
    resolved_snapshot = Path(snapshot_dir).expanduser()
    if not resolved_snapshot.is_dir() or resolved_snapshot.is_symlink():
        raise ValueError(f"Backup snapshot directory does not exist: {resolved_snapshot}")

    manifest_path = resolved_snapshot / MANIFEST_FILENAME
    if not manifest_path.is_file() or manifest_path.is_symlink():
        raise ValueError(f"Corrupt backup snapshot: missing {MANIFEST_FILENAME}")

    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise ValueError(f"Corrupt backup manifest JSON: {exc}") from exc

    if not isinstance(manifest, dict):
        raise ValueError("Corrupt backup manifest: expected a JSON object.")
    if manifest.get("schema_version") != MANIFEST_SCHEMA_VERSION:
        raise ValueError(
            f"Unsupported backup manifest schema_version: {manifest.get('schema_version')!r}"
        )

    files_map = manifest.get("files")
    if not isinstance(files_map, dict):
        raise ValueError("Corrupt backup manifest: missing 'files' dictionary.")

    # Phase 1: Full integrity verification BEFORE touching target_data_dir.
    verified_entries: list[tuple[Path, Path]] = []
    computed_total_bytes = 0

    for rel_posix, meta in sorted(files_map.items()):
        if not isinstance(rel_posix, str) or not _is_allowed_restore_rel_path(rel_posix):
            raise ValueError(
                f"Tampered or disallowed path in backup manifest: {rel_posix!r}"
            )
        if not isinstance(meta, dict):
            raise ValueError(f"Corrupt manifest entry for {rel_posix!r}")
        rel_path = Path(rel_posix)
        max_entry_bytes = (
            MAX_BACKUP_DB_BYTES
            if len(rel_path.parts) == 1 and rel_path.name.endswith(".db")
            else MAX_BACKUP_FILE_BYTES
        )
        expected_sha = meta.get("sha256")
        expected_size = meta.get("size")
        if (
            not isinstance(expected_sha, str)
            or len(expected_sha) != 64
            or not isinstance(expected_size, int)
            or isinstance(expected_size, bool)
            or expected_size < 0
            or expected_size > max_entry_bytes
        ):
            raise ValueError(f"Invalid SHA-256 or size metadata for {rel_posix!r}")

        src_file = resolved_snapshot / rel_path
        if not src_file.is_file() or src_file.is_symlink():
            raise ValueError(f"Corrupt backup snapshot: missing file {rel_posix!r}")

        actual_sha, actual_size = _sha256_and_size(src_file)
        if actual_size != expected_size or not hmac.compare_digest(
            actual_sha.lower(), expected_sha.lower()
        ):
            raise ValueError(
                f"SHA-256 mismatch or size tamper detected for {rel_posix!r}"
            )
        computed_total_bytes += actual_size
        if computed_total_bytes > MAX_BACKUP_TOTAL_BYTES:
            raise ValueError(
                f"Backup snapshot exceeds maximum allowed total size ({computed_total_bytes} > {MAX_BACKUP_TOTAL_BYTES})"
            )
        verified_entries.append((rel_path, src_file))

    expected_total = manifest.get("total_bytes")
    if isinstance(expected_total, int) and not isinstance(expected_total, bool):
        if computed_total_bytes != expected_total:
            raise ValueError(
                f"Manifest total_bytes mismatch ({computed_total_bytes} != {expected_total})"
            )

    # Phase 2: Stage all temp files and atomically replace into target_data_dir.
    resolved_target = (
        Path(target_data_dir).expanduser()
        if target_data_dir is not None
        else youros_home()
    )
    resolved_target.mkdir(parents=True, exist_ok=True)

    staged_pairs: list[tuple[Path, Path]] = []
    try:
        for rel_path, src_file in verified_entries:
            dest_path = resolved_target / rel_path
            dest_path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp_str = tempfile.mkstemp(
                dir=str(dest_path.parent),
                prefix=f".restore.{dest_path.name}.",
                suffix=".tmp",
            )
            tmp_path = Path(tmp_str)
            try:
                if hasattr(os, "fchmod"):
                    os.fchmod(fd, BACKUP_FILE_MODE)
                with os.fdopen(fd, "wb") as handle:
                    fd = -1
                    with open(src_file, "rb") as in_f:
                        shutil.copyfileobj(in_f, handle, length=65536)
                    handle.flush()
                    try:
                        os.fsync(handle.fileno())
                    except OSError:
                        pass
            except Exception:
                if fd >= 0:
                    os.close(fd)
                tmp_path.unlink(missing_ok=True)
                raise
            staged_pairs.append((tmp_path, dest_path))

        for tmp_path, dest_path in staged_pairs:
            if dest_path.suffix == ".db":
                # Remove stale WAL/SHM sidecars from failed upgrade before replacing DB.
                for sidecar_suffix in ("-wal", "-shm", "-journal"):
                    sidecar = Path(f"{dest_path}{sidecar_suffix}")
                    sidecar.unlink(missing_ok=True)
            os.replace(tmp_path, dest_path)
    except Exception:
        for tmp_path, _ in staged_pairs:
            tmp_path.unlink(missing_ok=True)
        raise

    return {
        "restored": True,
        "snapshot_dir": str(resolved_snapshot),
        "target_data_dir": str(resolved_target),
        "app_version": str(manifest.get("app_version", "")),
        "restored_files": [rel.as_posix() for rel, _ in verified_entries],
        "file_count": len(verified_entries),
        "total_bytes": computed_total_bytes,
    }


def _snapshot_sort_key(snapshot_dir: Path) -> tuple[str, str]:
    manifest_path = snapshot_dir / MANIFEST_FILENAME
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
        created_at = str(data.get("created_at", "")) if isinstance(data, dict) else ""
    except Exception:
        created_at = ""
    return (created_at, snapshot_dir.name)


def prune_old_backups(backup_root: Path, keep_last: int = 3) -> list[Path]:
    """Delete oldest valid backup snapshots beyond ``keep_last``, returning removed paths."""
    if keep_last < 0:
        raise ValueError("keep_last must be >= 0")
    resolved_root = Path(backup_root).expanduser()
    if not resolved_root.is_dir():
        return []

    snapshots: list[Path] = []
    for entry in resolved_root.iterdir():
        if entry.name.startswith(".") or entry.is_symlink() or not entry.is_dir():
            continue
        if (entry / MANIFEST_FILENAME).is_file():
            snapshots.append(entry)

    snapshots.sort(key=_snapshot_sort_key)
    if keep_last == 0:
        to_remove = snapshots
    elif len(snapshots) <= keep_last:
        return []
    else:
        to_remove = snapshots[:-keep_last]

    removed: list[Path] = []
    for old_dir in to_remove:
        shutil.rmtree(old_dir)
        removed.append(old_dir)
    return removed
