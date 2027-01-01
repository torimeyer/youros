"""Tests for selective pre-update backup, SHA-256 manifest verification, rollback, and pruning."""

from __future__ import annotations

import json
import sqlite3
import stat
import sys
import time
from pathlib import Path

import pytest


def _create_sqlite_db(db_path: Path, rows: list[tuple[str, str]]) -> None:
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT NOT NULL)")
        conn.execute("DELETE FROM kv")
        conn.executemany("INSERT INTO kv (k, v) VALUES (?, ?)", rows)
        conn.commit()
    finally:
        conn.close()


def _read_sqlite_rows(db_path: Path) -> dict[str, str]:
    conn = sqlite3.connect(str(db_path))
    try:
        cur = conn.execute("SELECT k, v FROM kv ORDER BY k")
        return {str(k): str(v) for k, v in cur.fetchall()}
    finally:
        conn.close()


def _populate_sample_youros_home(home_dir: Path) -> None:
    home_dir.mkdir(parents=True, exist_ok=True)

    # SQLite databases (including WAL mode)
    _create_sqlite_db(home_dir / "primitives.db", [("task_1", "shipped"), ("task_2", "ready")])
    _create_sqlite_db(home_dir / "custom_state.db", [("alpha", "one")])

    # Allowlisted top-level JSON files
    allowlisted_jsons = {
        "settings.json": {"theme": "dark", "active_repo_path": "/tmp/demo"},
        "rules.json": [{"id": "r1", "text": "Plain language"}],
        "notifications.json": [{"id": "n1", "title": "Ready"}],
        "mac_preferences.json": {"sleepPolicy": "keep_awake_on_power"},
        "desktop_preferences.json": {"sleepPolicy": "keep_awake_on_power", "launchAtLogin": True},
        "engine_owner.json": {"service": "youros-engine", "port": 8000},
        "chat_history.json": [{"role": "user", "content": "hello"}],
        "threads.json": [{"id": "t1", "name": "Main"}],
        "reminders.json": [{"id": "rem1"}],
        "recurring_tasks.json": [{"id": "rec1"}],
        "labels.json": [{"id": "lbl-1", "name": "Work"}],
        "task_labels.json": {"task_labels": {"1": ["lbl-1"]}},
        "task_order.json": {"1": 0},
        "task_source.json": {"1": "chat"},
        "parked_tasks.json": [{"id": "park-1", "prompt": "check deploy"}],
    }
    for rel_name, payload in allowlisted_jsons.items():
        (home_dir / rel_name).write_text(json.dumps(payload), encoding="utf-8")

    # Allowlisted bundled engine-state files (plus excluded sibling audit.jsonl)
    ostk_state = home_dir / "engine-state" / ".ostk"
    ostk_state.mkdir(parents=True, exist_ok=True)
    (ostk_state / "agent_state.json").write_text(json.dumps({"a1": {"status": "completed"}}), encoding="utf-8")
    (ostk_state / "deleted_agents.json").write_text(json.dumps(["old-agent"]), encoding="utf-8")
    (ostk_state / "audit.jsonl").write_text('{"event":"excluded"}\n', encoding="utf-8")
    (ostk_state / "needles").mkdir(parents=True, exist_ok=True)
    (ostk_state / "needles" / "issues.jsonl").write_text('{"id":"1","title":"Engine task"}\n', encoding="utf-8")

    # Allowlisted directories
    for folder, rel_file, text in (
        ("users", "profile.json", '{"name":"Tori"}'),
        ("agentfiles", "reviewer.agent", "name: reviewer\n"),
        ("specs", "mac-shell.md", "# Mac Shell Spec\n"),
        ("drafts", "notes.md", "# Draft Notes\n"),
        ("needles", "issues.jsonl", '{"id":"2","title":"Top-level task"}\n'),
        ("notes", "meeting.md", "# Meeting Notes\n"),
        ("files", "plan.md", "# Saved File\n"),
    ):
        target = home_dir / folder / rel_file
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")

    # Strictly excluded directories and files (both top-level and nested)
    (home_dir / "logs").mkdir(exist_ok=True)
    (home_dir / "logs" / "backend.log").write_text("log data", encoding="utf-8")
    (home_dir / "provider_cache").mkdir(exist_ok=True)
    (home_dir / "provider_cache" / "models.json").write_text("{}", encoding="utf-8")
    (home_dir / "caches").mkdir(exist_ok=True)
    (home_dir / "caches" / "index.bin").write_bytes(b"1234")
    (home_dir / "codex-home").mkdir(exist_ok=True)
    (home_dir / "codex-home" / "auth.json").write_text("{}", encoding="utf-8")
    (home_dir / "certs-archive").mkdir(exist_ok=True)
    (home_dir / "certs-archive" / "old.crt").write_text("cert", encoding="utf-8")
    (home_dir / "audit.jsonl").write_text('{"event":"root_audit"}\n', encoding="utf-8")
    (home_dir / " stray.log".strip()).write_text("log", encoding="utf-8")
    (home_dir / "backend.out").write_text("stdout", encoding="utf-8")
    (home_dir / "backend.err").write_text("stderr", encoding="utf-8")
    (home_dir / "unlisted_random.json").write_text('{"secret":"skip"}', encoding="utf-8")

    # Excluded files nested inside an allowlisted directory
    (home_dir / "specs" / "debug.log").write_text("nested log", encoding="utf-8")
    (home_dir / "users" / "avatar_cache").mkdir(exist_ok=True)
    (home_dir / "users" / "avatar_cache" / "pic.png").write_bytes(b"png")


def test_create_selective_backup_allowlist_exclusions_sqlite_and_permissions(
    tmp_path: Path,
) -> None:
    from services.selective_backup import MAX_BACKUP_FILE_BYTES, create_selective_backup

    data_dir = tmp_path / "youros_home"
    _populate_sample_youros_home(data_dir)

    # Create an oversized (> 50 MB) sparse/chunked file inside an allowlisted dir
    huge_file = data_dir / "specs" / "oversized_attachment.bin"
    with open(huge_file, "wb") as fh:
        fh.seek(MAX_BACKUP_FILE_BYTES + 1024)
        fh.write(b"x")

    backup_root = data_dir / "backups"
    result = create_selective_backup(
        data_dir,
        app_version="6.1.0",
        backup_root=backup_root,
    )

    snapshot_dir = Path(result["snapshot_dir"])
    manifest_path = Path(result["manifest_path"])
    assert snapshot_dir.is_dir()
    assert manifest_path.is_file()

    # Check 0700 dir permissions and 0600 file permissions on POSIX
    if sys.platform != "win32":
        assert stat.S_IMODE(backup_root.stat().st_mode) == 0o700
        assert stat.S_IMODE(snapshot_dir.stat().st_mode) == 0o700
        assert stat.S_IMODE(manifest_path.stat().st_mode) == 0o600

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["schema_version"] == 1
    assert manifest["app_version"] == "6.1.0"
    assert manifest["created_at"]
    assert manifest["total_bytes"] > 0

    files_map = manifest["files"]
    expected_included = {
        "primitives.db",
        "custom_state.db",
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
        "engine-state/.ostk/needles/issues.jsonl",
        "users/profile.json",
        "agentfiles/reviewer.agent",
        "specs/mac-shell.md",
        "drafts/notes.md",
        "needles/issues.jsonl",
        "notes/meeting.md",
        "files/plan.md",
    }
    assert set(files_map.keys()) == expected_included

    # Every backed-up file has 0600 mode and every subdirectory has 0700 mode on POSIX
    for rel_key, meta in files_map.items():
        backed_file = snapshot_dir / rel_key
        assert backed_file.is_file()
        if sys.platform != "win32":
            assert stat.S_IMODE(backed_file.stat().st_mode) == 0o600
        assert backed_file.stat().st_size == meta["size"]
        assert len(meta["sha256"]) == 64
        if sys.platform != "win32":
            parent = backed_file.parent
            while parent != snapshot_dir:
                assert stat.S_IMODE(parent.stat().st_mode) == 0o700
                parent = parent.parent

    # Verify SQLite online backup produced a self-contained readable database
    assert _read_sqlite_rows(snapshot_dir / "primitives.db") == {
        "task_1": "shipped",
        "task_2": "ready",
    }
    assert _read_sqlite_rows(snapshot_dir / "custom_state.db") == {"alpha": "one"}

    # Verify strict exclusions never appear
    for forbidden in (
        "logs/backend.log",
        "provider_cache/models.json",
        "caches/index.bin",
        "codex-home/auth.json",
        "certs-archive/old.crt",
        "audit.jsonl",
        "engine-state/.ostk/audit.jsonl",
        "stray.log",
        "backend.out",
        "backend.err",
        "unlisted_random.json",
        "specs/debug.log",
        "users/avatar_cache/pic.png",
        "specs/oversized_attachment.bin",
    ):
        assert forbidden not in files_map
        assert not (snapshot_dir / forbidden).exists()


def test_restore_selective_backup_round_trip_and_tamper_rejection(
    tmp_path: Path,
) -> None:
    from services.selective_backup import (
        create_selective_backup,
        restore_selective_backup,
    )

    data_dir = tmp_path / "youros_home"
    _populate_sample_youros_home(data_dir)
    backup_root = tmp_path / "backups"

    backup_res = create_selective_backup(
        data_dir,
        app_version="6.1.0",
        backup_root=backup_root,
    )
    snapshot_dir = Path(backup_res["snapshot_dir"])

    # Simulate failed upgrade mutating settings.json, specs, and primitives.db
    (data_dir / "settings.json").write_text('{"theme":"corrupted_upgrade"}', encoding="utf-8")
    (data_dir / "specs" / "mac-shell.md").write_text("CORRUPTED", encoding="utf-8")
    _create_sqlite_db(data_dir / "primitives.db", [("task_1", "corrupted_by_bad_migration")])

    restore_res = restore_selective_backup(snapshot_dir, target_data_dir=data_dir)
    assert restore_res["restored"] is True
    assert json.loads((data_dir / "settings.json").read_text(encoding="utf-8")) == {
        "theme": "dark",
        "active_repo_path": "/tmp/demo",
    }
    assert (data_dir / "specs" / "mac-shell.md").read_text(encoding="utf-8") == "# Mac Shell Spec\n"
    assert _read_sqlite_rows(data_dir / "primitives.db") == {
        "task_1": "shipped",
        "task_2": "ready",
    }

    # Now tamper with a file inside the snapshot and confirm restore refuses BEFORE touching target
    sentinel_settings = '{"theme":"must_remain_untouched"}'
    (data_dir / "settings.json").write_text(sentinel_settings, encoding="utf-8")
    (snapshot_dir / "rules.json").write_text('[{"id":"tampered"}]', encoding="utf-8")

    with pytest.raises(ValueError, match="SHA-256|size|tamper|mismatch|corrupt"):
        restore_selective_backup(snapshot_dir, target_data_dir=data_dir)

    # Target data directory was completely untouched when verification failed
    assert (data_dir / "settings.json").read_text(encoding="utf-8") == sentinel_settings

    # Tampered manifest attempting path traversal is also rejected before touching target
    manifest_file = snapshot_dir / "manifest.json"
    bad_manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
    bad_manifest["files"]["../escape.json"] = {
        "sha256": "a" * 64,
        "size": 2,
    }
    manifest_file.write_text(json.dumps(bad_manifest), encoding="utf-8")
    with pytest.raises(ValueError, match="disallowed|Tampered"):
        restore_selective_backup(snapshot_dir, target_data_dir=data_dir)
    assert (data_dir / "settings.json").read_text(encoding="utf-8") == sentinel_settings


def test_prune_old_backups_keeps_newest_snapshots(tmp_path: Path) -> None:
    from services.selective_backup import create_selective_backup, prune_old_backups

    data_dir = tmp_path / "youros_home"
    _populate_sample_youros_home(data_dir)
    backup_root = tmp_path / "backups"

    created_dirs: list[Path] = []
    for idx in range(5):
        res = create_selective_backup(
            data_dir,
            app_version=f"6.1.{idx}",
            backup_root=backup_root,
        )
        created_dirs.append(Path(res["snapshot_dir"]))
        time.sleep(0.005)

    removed = prune_old_backups(backup_root, keep_last=3)
    assert removed == created_dirs[:2]
    for old_dir in created_dirs[:2]:
        assert not old_dir.exists()
    for kept_dir in created_dirs[2:]:
        assert kept_dir.is_dir()


def test_large_sqlite_database_over_50mb_backs_up_and_restores_cleanly(
    tmp_path: Path,
) -> None:
    from services.selective_backup import (
        MAX_BACKUP_FILE_BYTES,
        create_selective_backup,
        restore_selective_backup,
    )

    data_dir = tmp_path / "youros_home"
    data_dir.mkdir(parents=True, exist_ok=True)
    db_path = data_dir / "usage_ledger.db"

    # Build a real SQLite database larger than the 50 MB non-DB file limit (~52 MB).
    chunk = b"U" * (1024 * 1024)  # 1 MB blob
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("CREATE TABLE usage_events (id INTEGER PRIMARY KEY, payload BLOB NOT NULL)")
        conn.executemany(
            "INSERT INTO usage_events (id, payload) VALUES (?, ?)",
            [(i, chunk) for i in range(52)],
        )
        conn.commit()
    finally:
        conn.close()

    assert db_path.stat().st_size > MAX_BACKUP_FILE_BYTES

    backup_root = tmp_path / "backups"
    backup_res = create_selective_backup(
        data_dir,
        app_version="6.2.0",
        backup_root=backup_root,
    )
    assert "usage_ledger.db" in backup_res["files"]
    assert "usage_ledger.db" not in backup_res["skipped_oversized"]
    assert backup_res["files"]["usage_ledger.db"]["size"] > MAX_BACKUP_FILE_BYTES

    # Corrupt live DB, then restore from snapshot and verify row count is intact.
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute("DELETE FROM usage_events")
        conn.commit()
    finally:
        conn.close()

    restore_res = restore_selective_backup(Path(backup_res["snapshot_dir"]), target_data_dir=data_dir)
    assert restore_res["restored"] is True
    assert "usage_ledger.db" in restore_res["restored_files"]

    conn = sqlite3.connect(str(db_path))
    try:
        count = conn.execute("SELECT COUNT(*) FROM usage_events").fetchone()[0]
        assert count == 52
    finally:
        conn.close()


def test_total_backup_size_cap_protects_core_state_and_skips_overflow_files(
    tmp_path: Path,
) -> None:
    from services.selective_backup import create_selective_backup

    data_dir = tmp_path / "youros_home"
    _populate_sample_youros_home(data_dir)

    # Add two 200 KB files in files/ while setting a tight total backup budget.
    (data_dir / "files" / "big_a.bin").write_bytes(b"A" * (200 * 1024))
    (data_dir / "files" / "big_b.bin").write_bytes(b"B" * (200 * 1024))

    max_total = 250 * 1024
    res = create_selective_backup(
        data_dir,
        app_version="6.2.0",
        backup_root=tmp_path / "backups",
        max_total_bytes=max_total,
    )
    assert res["total_bytes"] <= max_total
    # Core state (DBs, settings, labels, tasks, notes) fits before large user files.
    assert "primitives.db" in res["files"]
    assert "settings.json" in res["files"]
    assert "labels.json" in res["files"]
    assert "needles/issues.jsonl" in res["files"]
    assert "notes/meeting.md" in res["files"]
    # At least one of the 200 KB files was skipped because of the total cap.
    assert res.get("skipped_budget")
    assert "files/big_b.bin" in res["skipped_budget"]
    assert "files/big_b.bin" not in res["files"]
