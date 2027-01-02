"""Unit tests for canonical Project Decisions storage, resolution, and formatting."""
from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path

import pytest

from services import decisions_store
from services.ostk_handoff import _collect_pinned_decisions


def _init_git_repo(path: Path, *, gitignore_ostk: bool = False) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q"], cwd=str(path), check=True)
    if gitignore_ostk:
        (path / ".gitignore").write_text(".ostk/\n", encoding="utf-8")
    return path


def test_non_ostk_fallback_storage_and_unique_slugs_for_same_folder_name(tmp_path, monkeypatch):
    youros_dir = tmp_path / "youros_home"
    monkeypatch.setenv("YOUROS_HOME", str(youros_dir))

    repo_a = tmp_path / "team_a" / "app"
    repo_b = tmp_path / "team_b" / "app"
    repo_a.mkdir(parents=True)
    repo_b.mkdir(parents=True)

    assert decisions_store.repo_slug(repo_a) != decisions_store.repo_slug(repo_b)

    res_a = decisions_store.record_decision("Database", "Postgres", "ACID", repo_root=repo_a)
    res_b = decisions_store.record_decision("Database", "SQLite", "Local", repo_root=repo_b)

    assert Path(res_a["decisions_path"]).is_file()
    assert Path(res_b["decisions_path"]).is_file()
    assert res_a["decisions_path"] != res_b["decisions_path"]
    assert ".ostk" not in res_a["decisions_path"]

    resolved_a = decisions_store.resolve_decisions(repo_a)
    resolved_b = decisions_store.resolve_decisions(repo_b)
    assert [d["value"] for d in resolved_a["active"]] == ["Postgres"]
    assert [d["value"] for d in resolved_b["active"]] == ["SQLite"]


def test_merges_all_three_sources_and_deduplicates_legacy_dual_writes(tmp_path, monkeypatch):
    youros_dir = tmp_path / "youros_home"
    monkeypatch.setenv("YOUROS_HOME", str(youros_dir))

    repo = _init_git_repo(tmp_path / "proj", gitignore_ostk=True)

    # 1. Earlier decision in fallback folder before .ostk existed
    decisions_store.record_decision("Theme", "Light", "Initial", repo_root=repo)

    # 2. Now initialize .ostk/ and write a newer decision + dual-written legacy pin
    ostk_dir = repo / ".ostk"
    ostk_dir.mkdir(parents=True, exist_ok=True)
    ts = "2026-12-01T12:00:00+00:00"
    (ostk_dir / "decisions.jsonl").write_text(
        json.dumps({"key": "Auth flow", "value": "Cookie session", "ts": ts}) + "\n",
        encoding="utf-8",
    )

    legacy_path = youros_dir / "memory" / "decisions.jsonl"
    legacy_path.parent.mkdir(parents=True, exist_ok=True)
    legacy_entries = [
        # Dual-write within 5s of ostk entry -> should deduplicate and preserve pinned=True
        {
            "key": "Auth flow",
            "value": "Cookie session",
            "reason": "Pinned in receipt",
            "timestamp": "2026-12-01T12:00:03+00:00",
            "repo_root": str(repo.resolve()),
        },
        # Legacy-only entry for this repo -> defaults to pinned=True
        {
            "key": "Deploy target",
            "value": "Fly.io",
            "reason": "Low latency",
            "timestamp": "2026-11-15T10:00:00+00:00",
            "repo_root": str(repo.resolve()),
        },
        # Different repo -> must be excluded
        {
            "key": "Other repo",
            "value": "Ignored",
            "timestamp": "2026-11-15T10:00:00+00:00",
            "repo_root": str((tmp_path / "other").resolve()),
        },
    ]
    legacy_path.write_text(
        "\n".join(json.dumps(e) for e in legacy_entries) + "\n",
        encoding="utf-8",
    )

    resolved = decisions_store.resolve_decisions(repo)
    by_key = {d["normalized_key"]: d for d in resolved["active"]}

    assert set(by_key.keys()) == {"theme", "auth-flow", "deploy-target"}
    assert by_key["auth-flow"]["pinned"] is True
    assert by_key["deploy-target"]["pinned"] is True
    assert by_key["theme"]["pinned"] is False
    # Dual-write was deduplicated, not counted as superseded history
    assert resolved["superseded_count"] == 0

    # Retiring a legacy entry removes it from active
    decisions_store.retire_decision("Deploy target", repo_root=repo)
    after_retire = decisions_store.resolve_decisions(repo)
    assert "deploy-target" not in {d["normalized_key"] for d in after_retire["active"]}
    assert "deploy-target" in {d["normalized_key"] for d in after_retire["retired"]}


def test_filters_internal_entries_malformed_lines_and_synthesizes_ids(tmp_path, monkeypatch):
    youros_dir = tmp_path / "youros_home"
    monkeypatch.setenv("YOUROS_HOME", str(youros_dir))

    repo = _init_git_repo(tmp_path / "proj", gitignore_ostk=True)
    ostk_dir = repo / ".ostk"
    ostk_dir.mkdir(parents=True, exist_ok=True)

    raw_lines = [
        "{not valid json",
        json.dumps({"key": "pattern:tier:build", "value": "tier2", "ts": "2026-12-01T10:00:00Z"}),
        json.dumps({"key": "skip-hook-lint", "value": "true", "ts": "2026-12-01T10:01:00Z"}),
        json.dumps({"key": "drop-stash-1", "value": "ok", "ts": "2026-12-01T10:02:00Z"}),
        json.dumps({"key": "retire-branch-old", "value": "ok", "ts": "2026-12-01T10:03:00Z"}),
        json.dumps({"key": "internal_thing", "value": "x", "kind": "internal", "ts": "2026-12-01T10:04:00Z"}),
        # Equal whole-second timestamps: later line must win
        json.dumps({"key": "API Style", "value": "REST", "ts": "2026-12-01T10:05:00Z"}),
        json.dumps({"key": "API Style", "value": "GraphQL", "ts": "2026-12-01T10:05:00Z"}),
    ]
    (ostk_dir / "decisions.jsonl").write_text("\n".join(raw_lines) + "\n", encoding="utf-8")

    r1 = decisions_store.resolve_decisions(repo)
    r2 = decisions_store.resolve_decisions(repo)

    assert r1["active_count"] == 1
    assert r1["active"][0]["value"] == "GraphQL"
    assert r1["active"][0]["id"] == r2["active"][0]["id"]
    assert len(r1["active"][0]["id"]) == 16
    assert r1["superseded_count"] == 1
    assert r1["superseded"][0]["value"] == "REST"
    assert r1["superseded"][0]["superseded_by"] == r1["active"][0]["id"]


def test_leading_dash_and_multiline_keys_and_values(tmp_path, monkeypatch):
    youros_dir = tmp_path / "youros_home"
    monkeypatch.setenv("YOUROS_HOME", str(youros_dir))
    repo = _init_git_repo(tmp_path / "proj", gitignore_ostk=True)
    (repo / ".ostk").mkdir()

    saved = decisions_store.record_decision(
        "CLI\nflags\tstyle",
        "- always use double dash\n- never positional",
        "Line 1\nLine 2",
        repo_root=repo,
    )
    assert saved["decision"]["key"] == "CLI flags style"
    assert saved["decision"]["normalized_key"] == "cli-flags-style"
    assert saved["decision"]["value"].startswith("- always use double dash")

    resolved = decisions_store.resolve_decisions(repo)
    assert resolved["active_count"] == 1
    block = decisions_store.format_active_decisions_block(resolved["active"])
    assert "\n- always" not in block
    assert "CLI flags style" in block


def test_retire_reactivation_and_visibility_inheritance(tmp_path, monkeypatch):
    youros_dir = tmp_path / "youros_home"
    monkeypatch.setenv("YOUROS_HOME", str(youros_dir))
    repo = _init_git_repo(tmp_path / "proj", gitignore_ostk=True)
    (repo / ".ostk").mkdir()

    # Create private decision
    r1 = decisions_store.record_decision("Secrets", "Vault", visibility="private", repo_root=repo)
    assert r1["decision"]["visibility"] == "private"

    # Update without specifying visibility -> inherits private
    r2 = decisions_store.record_decision("Secrets", "1Password", repo_root=repo)
    assert r2["decision"]["visibility"] == "private"
    assert r2["superseded_previous"] is True
    assert r2["previous_value"] == "Vault"

    # Pin toggle without specifying visibility -> inherits private
    decisions_store.toggle_pin_decision("Secrets", True, repo_root=repo)
    after_pin = decisions_store.resolve_decisions(repo)
    assert after_pin["active"][0]["pinned"] is True
    assert after_pin["active"][0]["visibility"] == "private"

    # Terminal ostk decide append with NO visibility -> read-time inheritance keeps it private
    from datetime import datetime, timezone

    time.sleep(0.002)
    with open(repo / ".ostk" / "decisions.jsonl", "a", encoding="utf-8") as fh:
        fh.write(
            json.dumps({
                "key": "Secrets",
                "value": "Keychain",
                "ts": datetime.now(timezone.utc).isoformat(),
            }) + "\n"
        )
    after_terminal = decisions_store.resolve_decisions(repo)
    assert after_terminal["active"][0]["value"] == "Keychain"
    assert after_terminal["active"][0]["visibility"] == "private"

    # Retire -> inherits private
    time.sleep(0.002)
    decisions_store.retire_decision("Secrets", repo_root=repo)
    after_retire = decisions_store.resolve_decisions(repo)
    assert after_retire["active_count"] == 0
    assert after_retire["retired_count"] == 1
    assert after_retire["retired"][0]["visibility"] == "private"

    # Reactivate without visibility -> inherits private from retired entry
    r_reactivate = decisions_store.record_decision("Secrets", "KMS", repo_root=repo)
    assert r_reactivate["decision"]["visibility"] == "private"
    after_reactivate = decisions_store.resolve_decisions(repo)
    assert after_reactivate["active_count"] == 1
    assert after_reactivate["active"][0]["value"] == "KMS"
    assert after_reactivate["active"][0]["visibility"] == "private"


def test_format_active_decisions_block_respects_pinned_budget_and_char_cap():
    active = []
    # 16 pinned entries with long values
    for i in range(16):
        active.append({
            "key": f"Pinned {i}",
            "normalized_key": f"pinned-{i}",
            "value": f"Value {i} " + ("x" * 300),
            "reason": "Important\nreason",
            "pinned": True,
            "status": "active",
            "timestamp": f"2026-12-{10 + (i % 15):02d}T00:00:00Z",
        })
    # 15 unpinned entries
    for i in range(15):
        active.append({
            "key": f"Unpinned {i}",
            "normalized_key": f"unpinned-{i}",
            "value": f"Normal value {i}",
            "reason": "",
            "pinned": False,
            "status": "active",
            "timestamp": f"2026-12-{10 + (i % 15):02d}T00:00:00Z",
        })

    block = decisions_store.format_active_decisions_block(active, max_items=25, max_chars=4000)
    assert len(block) <= 4000
    assert "Pinned 0" in block
    assert "Pinned 14" in block
    assert "(+" in block and "more active decisions in Project Decisions)" in block
    # Newlines inside reason were collapsed
    assert "Important\nreason" not in block


def test_mirror_path_gitignore_check_and_lazy_mtime_refresh(tmp_path, monkeypatch):
    youros_dir = tmp_path / "youros_home"
    monkeypatch.setenv("YOUROS_HOME", str(youros_dir))

    # Repo with .ostk/ NOT gitignored -> mirror goes to ~/.youros/projects/<slug>/DECISIONS.md
    repo_not_ignored = _init_git_repo(tmp_path / "not_ignored", gitignore_ostk=False)
    (repo_not_ignored / ".ostk").mkdir()
    decisions_store.record_decision("Cache", "Redis", repo_root=repo_not_ignored)
    mirror_fallback = decisions_store.get_mirror_path(repo_not_ignored)
    assert not (repo_not_ignored / ".ostk" / "DECISIONS.md").exists()
    assert mirror_fallback.is_file()
    assert "Redis" in mirror_fallback.read_text(encoding="utf-8")

    # Repo with .ostk/ gitignored -> mirror goes to <repo>/.ostk/DECISIONS.md
    repo_ignored = _init_git_repo(tmp_path / "ignored", gitignore_ostk=True)
    (repo_ignored / ".ostk").mkdir()
    decisions_store.record_decision("Cache", "Memcached", repo_root=repo_ignored)
    mirror_ostk = repo_ignored / ".ostk" / "DECISIONS.md"
    assert mirror_ostk.is_file()
    assert "Memcached" in mirror_ostk.read_text(encoding="utf-8")

    # Simulate direct terminal append to .ostk/decisions.jsonl with newer mtime
    from datetime import datetime, timedelta, timezone

    jsonl_path = repo_ignored / ".ostk" / "decisions.jsonl"
    future = time.time() + 5
    newer_ts = (datetime.now(timezone.utc) + timedelta(seconds=60)).isoformat()
    with open(jsonl_path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"key": "Cache", "value": "Valkey", "ts": newer_ts}) + "\n")
    os.utime(jsonl_path, (future, future))

    decisions_store.resolve_decisions(repo_ignored)
    mirror_text = mirror_ostk.read_text(encoding="utf-8")
    assert "Valkey" in mirror_text
    assert "Memcached" not in mirror_text


def test_unicode_line_separators_missing_newline_validation_and_terminal_pin_inheritance(tmp_path, monkeypatch):
    from datetime import datetime, timedelta, timezone

    youros_dir = tmp_path / "youros_home"
    monkeypatch.setenv("YOUROS_HOME", str(youros_dir))
    repo = _init_git_repo(tmp_path / "edge_proj", gitignore_ostk=True)
    (repo / ".ostk").mkdir()

    # 1. Strict visibility validation & normalization
    with pytest.raises(ValueError):
        decisions_store.record_decision("Auth", "JWT", visibility="team", repo_root=repo)
    saved_priv = decisions_store.record_decision("Auth", "JWT", visibility=" Private ", repo_root=repo)
    assert saved_priv["decision"]["visibility"] == "private"

    # 2. Reserved internal prefixes rejected at write time
    for bad_key in ("pattern:tier:build", "skip-hook-lint", "drop-stash-1", "retire-branch-old"):
        with pytest.raises(ValueError):
            decisions_store.record_decision(bad_key, "yes", repo_root=repo)

    # 3. Unicode \u2028 / \u2029 and missing trailing newline in JSONL
    jsonl_path = repo / ".ostk" / "decisions.jsonl"
    # Strip trailing newline to simulate a hand-edited or truncated file
    raw_content = jsonl_path.read_text(encoding="utf-8").rstrip("\n")
    jsonl_path.write_text(raw_content, encoding="utf-8")

    decisions_store.record_decision(
        "Copy Style",
        "Line A\u2028Line B\u2029Line C",
        "Unicode separator safety",
        pinned=True,
        repo_root=repo,
    )
    resolved = decisions_store.resolve_decisions(repo)
    by_key = {d["normalized_key"]: d for d in resolved["active"]}
    assert "copy-style" in by_key
    assert "\u2028" in by_key["copy-style"]["value"]
    assert by_key["copy-style"]["pinned"] is True

    # 4. Terminal ostk decide update (no pinned field) preserves pinned=True
    newer_ts = (datetime.now(timezone.utc) + timedelta(seconds=60)).isoformat()
    with open(jsonl_path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"key": "Copy Style", "value": "Updated via CLI", "ts": newer_ts}) + "\n")
    after_cli = decisions_store.resolve_decisions(repo)
    by_key_after = {d["normalized_key"]: d for d in after_cli["active"]}
    assert by_key_after["copy-style"]["value"] == "Updated via CLI"
    assert by_key_after["copy-style"]["pinned"] is True

    # 5. Reserved internal prefixes are also rejected on retire_decision
    with pytest.raises(ValueError):
        decisions_store.retire_decision("pattern:tier:build", repo_root=repo)


def test_legacy_visibility_normalization_fails_closed_and_unignored_git_repo_uses_external_store(tmp_path, monkeypatch):
    youros_dir = tmp_path / "youros_home"
    monkeypatch.setenv("YOUROS_HOME", str(youros_dir))

    # Unignored git repo with .ostk/ but NO existing decisions.jsonl -> writes externally
    repo_unignored = _init_git_repo(tmp_path / "unignored_git", gitignore_ostk=False)
    (repo_unignored / ".ostk").mkdir()
    saved = decisions_store.record_decision("Privacy", "Keep external", visibility="private", repo_root=repo_unignored)
    assert not (repo_unignored / ".ostk" / "decisions.jsonl").exists()
    assert Path(saved["decisions_path"]).is_file()
    assert ".ostk" not in saved["decisions_path"]

    # Legacy on-disk entries with " Private " or invalid visibility fail closed to "private"
    repo_legacy = _init_git_repo(tmp_path / "legacy_vis", gitignore_ostk=True)
    ostk_dir = repo_legacy / ".ostk"
    ostk_dir.mkdir()
    (ostk_dir / "decisions.jsonl").write_text(
        "\n".join([
            json.dumps({"key": "Trimmed Private", "value": "v1", "visibility": " Private ", "ts": "2026-01-01T00:00:00Z"}),
            json.dumps({"key": "Typo Vis", "value": "v2", "visibility": "team-only", "ts": "2026-01-02T00:00:00Z"}),
            json.dumps({"key": "Trimmed Shared", "value": "v3", "visibility": " Shared ", "ts": "2026-01-03T00:00:00Z"}),
        ]) + "\n",
        encoding="utf-8",
    )
    resolved = decisions_store.resolve_decisions(repo_legacy)
    by_key = {d["normalized_key"]: d for d in resolved["active"]}
    assert by_key["trimmed-private"]["visibility"] == "private"
    assert by_key["typo-vis"]["visibility"] == "private"
    assert by_key["trimmed-shared"]["visibility"] == "shared"


def test_undo_optimistic_concurrency_and_if_missing_noop(tmp_path, monkeypatch):
    youros_dir = tmp_path / "youros_home"
    monkeypatch.setenv("YOUROS_HOME", str(youros_dir))
    repo = _init_git_repo(tmp_path / "undo_proj", gitignore_ostk=True)
    (repo / ".ostk").mkdir()

    # if_missing_noop=True does nothing when key is absent
    noop = decisions_store.retire_decision("Nonexistent", if_missing_noop=True, repo_root=repo)
    assert noop == {"ok": False, "noop": True, "retired_key": "nonexistent"}

    # Brand-new decision -> undo retires it
    r1 = decisions_store.record_decision("Queue", "Redis", "Fast", visibility="private", repo_root=repo)
    d1 = r1["decision"]
    u1 = decisions_store.undo_decision("Queue", expected_current_id=d1["id"], previous_entry=None, repo_root=repo)
    assert u1["ok"] is True
    assert u1["restored"] is False
    assert decisions_store.resolve_decisions(repo)["active_count"] == 0

    # Supersede -> undo restores exact previous entry (including pinned & visibility)
    r2 = decisions_store.record_decision("DB", "Postgres", "ACID", visibility="shared", pinned=True, repo_root=repo)
    d2 = r2["decision"]
    r3 = decisions_store.record_decision(
        "DB", "SQLite", "Local", expected_current_id=d2["id"], repo_root=repo
    )
    d3 = r3["decision"]
    assert r3["previous_entry"]["value"] == "Postgres"
    assert r3["previous_entry"]["pinned"] is True
    assert r3["previous_entry"]["visibility"] == "shared"

    # Stale expected_current_id raises DecisionConflictError
    with pytest.raises(decisions_store.DecisionConflictError):
        decisions_store.undo_decision("DB", expected_current_id=d2["id"], previous_entry=r3["previous_entry"], repo_root=repo)

    # expect_absent=True raises DecisionConflictError when an active decision already exists
    with pytest.raises(decisions_store.DecisionConflictError):
        decisions_store.record_decision("DB", "MySQL", expect_absent=True, repo_root=repo)

    # Valid undo restores Postgres with pinned=True and visibility="shared"
    u2 = decisions_store.undo_decision("DB", expected_current_id=d3["id"], previous_entry=r3["previous_entry"], repo_root=repo)
    assert u2["ok"] is True
    assert u2["restored"] is True
    after_undo = decisions_store.resolve_decisions(repo)["active"][0]
    assert after_undo["value"] == "Postgres"
    assert after_undo["pinned"] is True
    assert after_undo["visibility"] == "shared"


def test_ostk_handoff_collect_pinned_decisions_reads_canonical_store(tmp_path, monkeypatch):
    youros_dir = tmp_path / "youros_home"
    monkeypatch.setenv("YOUROS_HOME", str(youros_dir))
    repo = _init_git_repo(tmp_path / "handoff_proj", gitignore_ostk=True)

    decisions_store.record_decision("DB", "SQLite", "Old", repo_root=repo)
    decisions_store.record_decision("DB", "Postgres", "Scaled up", pinned=True, repo_root=repo)
    decisions_store.record_decision("Temp", "Drop me", repo_root=repo)
    decisions_store.retire_decision("Temp", repo_root=repo)

    lines = _collect_pinned_decisions(repo)
    assert lines == ["- DB = Postgres (reason: Scaled up)"]


def test_fallback_storage_isolated_under_decisions_dir_and_reads_legacy_projects_fallback(tmp_path, monkeypatch):
    youros_dir = tmp_path / "youros_home"
    monkeypatch.setenv("YOUROS_HOME", str(youros_dir))

    repo = tmp_path / "plain_repo"
    repo.mkdir()

    # Fallback mirror and ledger live under ~/.youros/decisions/<slug>, never ~/.youros/projects/
    mirror = decisions_store.ensure_decisions_mirror(repo)
    assert mirror is not None
    assert mirror.is_file()
    assert str(youros_dir / "decisions") in str(mirror)
    assert not (youros_dir / "projects").exists()

    # Read-only backward compatibility for legacy ~/.youros/projects/<slug>/decisions.jsonl
    legacy_proj_file = youros_dir / "projects" / decisions_store.repo_slug(repo) / "decisions.jsonl"
    legacy_proj_file.parent.mkdir(parents=True, exist_ok=True)
    legacy_proj_file.write_text(
        json.dumps({
            "key": "Legacy Topic",
            "value": "Still readable",
            "timestamp": "2026-10-01T00:00:00+00:00",
        }) + "\n",
        encoding="utf-8",
    )

    resolved = decisions_store.resolve_decisions(repo)
    assert [d["value"] for d in resolved["active"]] == ["Still readable"]

    saved = decisions_store.record_decision("New Topic", "Stored in decisions dir", repo_root=repo)
    assert str(youros_dir / "decisions") in saved["decisions_path"]
    assert str(youros_dir / "projects") not in saved["decisions_path"]


def test_ensure_decisions_mirror_auto_creates_self_heals_and_skips_unchanged_writes(tmp_path, monkeypatch):
    youros_dir = tmp_path / "youros_home"
    monkeypatch.setenv("YOUROS_HOME", str(youros_dir))
    repo = _init_git_repo(tmp_path / "auto_mirror_repo", gitignore_ostk=True)
    (repo / ".ostk").mkdir()

    # Auto-creates starter DECISIONS.md even with 0 decisions
    mirror = decisions_store.ensure_decisions_mirror(repo)
    assert mirror == repo / ".ostk" / "DECISIONS.md"
    assert mirror.is_file()
    starter_text = mirror.read_text(encoding="utf-8")
    assert "No active project decisions yet" in starter_text

    # Unchanged content skips disk write
    writes: list[Path] = []
    real_atomic = decisions_store.atomic_write_text

    def tracking_write(path: Path, content: str, *args, **kwargs):
        writes.append(path)
        return real_atomic(path, content, *args, **kwargs)

    monkeypatch.setattr(decisions_store, "atomic_write_text", tracking_write)
    decisions_store.resolve_decisions(repo, refresh_mirror=True)
    assert writes == []

    # Deleting mirror self-heals on next ensure/resolve
    mirror.unlink()
    assert not mirror.exists()
    decisions_store.ensure_decisions_mirror(repo)
    assert mirror.is_file()
    assert len(writes) == 1

    # Deleting source JSONL clears stale decisions via content equality (even if mtime is 0)
    decisions_store.record_decision("StaleCheck", "OldValue", repo_root=repo)
    assert "OldValue" in mirror.read_text(encoding="utf-8")
    (repo / ".ostk" / "decisions.jsonl").unlink()
    decisions_store.resolve_decisions(repo, refresh_mirror=True)
    updated_text = mirror.read_text(encoding="utf-8")
    assert "OldValue" not in updated_text
    assert "No active project decisions yet" in updated_text


def test_ensure_decisions_mirror_skips_missing_dirs_and_temp_worktrees(tmp_path, monkeypatch):
    youros_dir = tmp_path / "youros_home"
    monkeypatch.setenv("YOUROS_HOME", str(youros_dir))

    # Missing directory
    missing = tmp_path / "does_not_exist"
    assert decisions_store.ensure_decisions_mirror(missing) is None
    assert not (youros_dir / "decisions").exists()

    # Path under .claude/worktrees/
    claude_wt = tmp_path / ".claude" / "worktrees" / "agent-1"
    claude_wt.mkdir(parents=True)
    assert decisions_store.ensure_decisions_mirror(claude_wt) is None
    assert not decisions_store.get_mirror_path(claude_wt).exists()

    # Temp git worktree (.git is a file and .ostk/ does not exist)
    git_wt = tmp_path / "wt_temp"
    git_wt.mkdir()
    (git_wt / ".git").write_text("gitdir: /tmp/fake-gitdir\n", encoding="utf-8")
    assert decisions_store.ensure_decisions_mirror(git_wt) is None
    assert not decisions_store.get_mirror_path(git_wt).exists()


def test_mirror_write_oserror_is_non_blocking(tmp_path, monkeypatch):
    youros_dir = tmp_path / "youros_home"
    monkeypatch.setenv("YOUROS_HOME", str(youros_dir))
    repo = _init_git_repo(tmp_path / "ro_repo", gitignore_ostk=True)
    (repo / ".ostk").mkdir()
    decisions_store.record_decision("Theme", "Dark", repo_root=repo)
    mirror = decisions_store.get_mirror_path(repo)
    mirror.unlink()

    def boom(*args, **kwargs):
        raise PermissionError("read-only filesystem")

    monkeypatch.setattr(decisions_store, "atomic_write_text", boom)
    assert decisions_store.ensure_decisions_mirror(repo) is None
    resolved = decisions_store.resolve_decisions(repo, refresh_mirror=True)
    assert [d["value"] for d in resolved["active"]] == ["Dark"]


def test_prompt_builders_do_not_write_mirror_or_locks(tmp_path, monkeypatch):
    from services.chat_providers import _active_decisions_block

    youros_dir = tmp_path / "youros_home"
    monkeypatch.setenv("YOUROS_HOME", str(youros_dir))
    repo = _init_git_repo(tmp_path / "prompt_pure_repo", gitignore_ostk=True)
    (repo / ".ostk").mkdir()

    decisions_store.record_decision("Framework", "FastAPI", "Typed", repo_root=repo)
    mirror = repo / ".ostk" / "DECISIONS.md"
    lock_file = repo / ".ostk" / "decisions.jsonl.lock"
    if mirror.exists():
        mirror.unlink()
    if lock_file.exists():
        lock_file.unlink()

    block = _active_decisions_block(repo)
    lines = _collect_pinned_decisions(repo)

    assert "FastAPI" in block
    assert lines == ["- Framework = FastAPI (reason: Typed)"]
    assert not mirror.exists()
    assert not lock_file.exists()


def test_managed_cli_links_portable_symlink_safe_and_preserves_prose(tmp_path, monkeypatch):
    youros_dir = tmp_path / "youros_home"
    monkeypatch.setenv("YOUROS_HOME", str(youros_dir))
    repo = _init_git_repo(tmp_path / "link_repo", gitignore_ostk=True)
    (repo / ".ostk").mkdir()

    # 1. Link missing CLAUDE.md creates managed block with portable path only
    res = decisions_store.update_cli_link("CLAUDE.md", "link", repo_root=repo)
    assert res["ok"] is True
    assert res["already_linked"] is False
    claude_text = (repo / "CLAUDE.md").read_text(encoding="utf-8")
    assert decisions_store.MANAGED_BLOCK_START in claude_text
    assert decisions_store.MANAGED_BLOCK_END in claude_text
    assert ".ostk/DECISIONS.md" in claude_text
    assert str(tmp_path) not in claude_text
    assert decisions_store.repo_slug(repo) not in claude_text

    # 2. Hand-written prose mentioning DECISIONS.md is detected as linked but not managed_linked
    (repo / "GEMINI.md").write_text("# Team Rules\nAlways check .ostk/DECISIONS.md first.\n", encoding="utf-8")
    status = decisions_store.get_cli_links_status(repo)
    by_file = {p["filename"]: p for p in status["providers"]}
    assert by_file["GEMINI.md"]["linked"] is True
    assert by_file["GEMINI.md"]["managed_linked"] is False

    # Link on hand-written file is an idempotent no-op
    res_dup = decisions_store.update_cli_link("GEMINI.md", "link", repo_root=repo)
    assert res_dup["already_linked"] is True
    assert decisions_store.MANAGED_BLOCK_START not in (repo / "GEMINI.md").read_text(encoding="utf-8")

    # Unlink on hand-written file preserves prose untouched
    res_unlink_prose = decisions_store.update_cli_link("GEMINI.md", "unlink", repo_root=repo)
    assert res_unlink_prose["removed"] is False
    assert "Always check .ostk/DECISIONS.md first." in (repo / "GEMINI.md").read_text(encoding="utf-8")

    # 3. Link + unlink on existing user file preserves user content
    (repo / "AGENTS.md").write_text("# Custom Agent Rules\nBe concise.\n", encoding="utf-8")
    decisions_store.update_cli_link("AGENTS.md", "link", repo_root=repo)
    linked_agents = (repo / "AGENTS.md").read_text(encoding="utf-8")
    assert "# Custom Agent Rules\nBe concise." in linked_agents
    assert decisions_store.MANAGED_BLOCK_START in linked_agents

    decisions_store.update_cli_link("AGENTS.md", "unlink", repo_root=repo)
    assert (repo / "AGENTS.md").read_text(encoding="utf-8") == "# Custom Agent Rules\nBe concise.\n"

    # 4. In-repo symlink CLAUDE.md -> AGENTS.md is preserved on write
    (repo / "CLAUDE.md").unlink()
    (repo / "CLAUDE.md").symlink_to("AGENTS.md")
    decisions_store.update_cli_link("CLAUDE.md", "link", repo_root=repo)
    assert (repo / "CLAUDE.md").is_symlink()
    assert decisions_store.MANAGED_BLOCK_START in (repo / "AGENTS.md").read_text(encoding="utf-8")

    # 5. Symlink escape outside repo is rejected
    outside = tmp_path / "outside_secret.txt"
    outside.write_text("do not touch\n", encoding="utf-8")
    (repo / "GEMINI.md").unlink()
    (repo / "GEMINI.md").symlink_to(outside)
    with pytest.raises(ValueError, match="outside project root"):
        decisions_store.update_cli_link("GEMINI.md", "link", repo_root=repo)
    assert outside.read_text(encoding="utf-8") == "do not touch\n"
