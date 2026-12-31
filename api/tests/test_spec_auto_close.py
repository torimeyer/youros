"""Tests for spec auto-close writeback (→1698).

When compute_spec_status returns "complete" (all tasks closed, no active
claims), list_docs must persist that status to the spec's YAML frontmatter
so the spec stays closed across restarts without needing a re-read.

RED: these tests fail until _write_status_to_frontmatter is called in
list_docs when the computed status transitions to "complete".
"""
from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest


# ---------------------------------------------------------------------------
# Unit tests: _write_status_to_frontmatter
# ---------------------------------------------------------------------------


class TestWriteStatusToFrontmatter:
    """The helper method must rewrite only the status: field."""

    def setup_method(self):
        from services.ostk import OstkService
        self.svc = OstkService.__new__(OstkService)
        self.svc.cwd = "/tmp"  # overridden per test

    def test_writes_status_to_simple_frontmatter(self, tmp_path):
        spec = tmp_path / "my-spec.md"
        spec.write_text(
            "---\ntitle: My Spec\nstatus: building\n---\n\nBody text.\n"
        )
        self.svc.cwd = str(tmp_path)
        self.svc._write_status_to_frontmatter(spec, "complete")
        result = spec.read_text()
        assert "status: complete" in result
        assert "status: building" not in result
        assert "title: My Spec" in result
        assert "Body text." in result

    def test_writes_status_when_no_existing_status_field(self, tmp_path):
        spec = tmp_path / "my-spec.md"
        spec.write_text("---\ntitle: No Status\n---\n\nBody.\n")
        self.svc.cwd = str(tmp_path)
        self.svc._write_status_to_frontmatter(spec, "complete")
        result = spec.read_text()
        assert "status: complete" in result

    def test_noop_on_missing_file(self, tmp_path):
        missing = tmp_path / "ghost.md"
        self.svc.cwd = str(tmp_path)
        before_entries = sorted(tmp_path.iterdir())
        # Must not raise or create a stray file on disk
        self.svc._write_status_to_frontmatter(missing, "complete")
        assert not missing.exists()
        assert sorted(tmp_path.iterdir()) == before_entries

    def test_noop_on_file_without_frontmatter(self, tmp_path):
        spec = tmp_path / "plain.md"
        spec.write_text("Just body, no frontmatter.\n")
        self.svc.cwd = str(tmp_path)
        self.svc._write_status_to_frontmatter(spec, "complete")
        # File unchanged (no frontmatter to update)
        assert spec.read_text() == "Just body, no frontmatter.\n"

    def test_preserves_other_frontmatter_fields(self, tmp_path):
        spec = tmp_path / "multi.md"
        spec.write_text(
            "---\ntitle: Multi\nstatus: building\ncreated_at: 2026-01-01\n"
            "tasks:\n  - \"123\"\n---\n\nBody.\n"
        )
        self.svc.cwd = str(tmp_path)
        self.svc._write_status_to_frontmatter(spec, "complete")
        result = spec.read_text()
        assert "status: complete" in result
        assert "title: Multi" in result
        assert "created_at: 2026-01-01" in result
        assert '"123"' in result


# ---------------------------------------------------------------------------
# Integration test: list_docs writes back "complete" to disk
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_list_docs_does_not_write_complete_status_to_frontmatter(
    tmp_path, monkeypatch
):
    """Item 22: list_docs is a read and must NOT rewrite spec frontmatter on disk.

    Scenario: a user-local spec has status=building in its frontmatter and one
    linked task that is now closed. compute_spec_status returns 'complete' for
    display, but list_docs leaves the file on disk untouched.
    """
    from services import ostk as ostk_module

    specs_dir = tmp_path / "user_specs"
    drafts_dir = tmp_path / "user_drafts"
    specs_dir.mkdir(parents=True, exist_ok=True)
    drafts_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(ostk_module.ostk, "cwd", str(tmp_path))
    monkeypatch.setattr(ostk_module, "USER_SPECS_DIR", specs_dir)
    monkeypatch.setattr(ostk_module, "USER_DRAFTS_DIR", drafts_dir)

    spec_file = specs_dir / "auto-close-test.md"
    spec_file.write_text(
        "---\ntitle: Auto Close Test\nstatus: building\ntasks:\n"
        '  - "42"\n---\n\n- [x] The thing is done\n'
    )

    # Stub list_tasks to report task 42 as closed
    async def fake_list_tasks():
        return [{"id": "42", "status": "closed", "title": "The thing"}]

    monkeypatch.setattr(ostk_module.ostk, "list_tasks", fake_list_tasks)

    docs = await ostk_module.ostk.list_docs()

    # The in-memory doc reflects computed complete status
    matching = [d for d in docs if "auto-close-test" in d.get("path", "")]
    assert matching, f"Spec not found in list_docs output; paths={[d.get('path') for d in docs]}"
    assert matching[0]["status"] == "complete", (
        f"In-memory status must be 'complete', got {matching[0]['status']!r}"
    )

    # Opening/listing specs must NEVER mutate the spec file on disk
    on_disk = spec_file.read_text()
    assert "status: building" in on_disk, (
        f"list_docs must not mutate frontmatter on disk, but got:\n{on_disk}"
    )
    assert "status: complete" not in on_disk, (
        f"list_docs must not auto-write complete status on load, got:\n{on_disk}"
    )


@pytest.mark.asyncio
async def test_list_docs_does_not_writeback_when_already_complete(
    tmp_path, monkeypatch
):
    """Writeback must be skipped when frontmatter already says complete.

    Avoids unnecessary file writes on every list call.
    """
    from services import ostk as ostk_module

    (tmp_path / "docs" / "spec").mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(ostk_module.ostk, "cwd", str(tmp_path))

    spec_file = tmp_path / "docs" / "spec" / "already-complete.md"
    spec_file.write_text(
        "---\ntitle: Already Complete\nstatus: complete\ntasks:\n"
        '  - "99"\n---\n\n- [x] Done\n'
    )
    original_mtime = spec_file.stat().st_mtime

    async def fake_list_tasks():
        return [{"id": "99", "status": "closed", "title": "Done"}]

    monkeypatch.setattr(ostk_module.ostk, "list_tasks", fake_list_tasks)

    import time
    time.sleep(0.05)  # ensure mtime would differ if written
    await ostk_module.ostk.list_docs()

    new_mtime = spec_file.stat().st_mtime
    assert new_mtime == original_mtime, (
        "list_docs must not rewrite the file when status is already complete"
    )


@pytest.mark.asyncio
async def test_list_docs_does_not_writeback_incomplete_spec(
    tmp_path, monkeypatch
):
    """Writeback must not happen when spec still has open tasks."""
    from services import ostk as ostk_module

    (tmp_path / "docs" / "spec").mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(ostk_module.ostk, "cwd", str(tmp_path))

    spec_file = tmp_path / "docs" / "spec" / "still-open.md"
    spec_file.write_text(
        "---\ntitle: Still Open\nstatus: building\ntasks:\n"
        '  - "77"\n---\n\n- [ ] Not done yet\n'
    )
    original_mtime = spec_file.stat().st_mtime

    async def fake_list_tasks():
        return [{"id": "77", "status": "open", "title": "Not done"}]

    monkeypatch.setattr(ostk_module.ostk, "list_tasks", fake_list_tasks)

    import time
    time.sleep(0.05)
    await ostk_module.ostk.list_docs()

    new_mtime = spec_file.stat().st_mtime
    assert new_mtime == original_mtime, (
        "list_docs must not write back when spec is still in-progress"
    )
