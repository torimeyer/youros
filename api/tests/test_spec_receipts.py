"""Unit tests for spec receipts store, delivery state, and completion policy."""

from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import pytest

from services import settings_store, spec_receipts


SAMPLE_SHA = "a" * 40


def test_spec_id_validation_accepts_valid_and_rejects_unsafe(tmp_path):
    stored, created = spec_receipts.record_receipt(
        "s42",
        {
            "delivery_event": "progress",
            "evidence_source": "agent_reported",
            "summary": "Started work",
        },
        receipts_dir=tmp_path,
    )
    assert created is True
    assert stored["spec_id"] == "S42"
    assert (tmp_path / "S42.json").exists()

    for bad_id in ["", "   ", "../S1", "S1/../../etc", "SPEC-1", "S123456", "S", "42"]:
        with pytest.raises(ValueError):
            spec_receipts.record_receipt(
                bad_id,
                {"delivery_event": "progress"},
                receipts_dir=tmp_path,
            )
        with pytest.raises(ValueError):
            spec_receipts.list_receipts(bad_id, receipts_dir=tmp_path)


def test_record_and_list_receipts_preserves_structured_fields(tmp_path):
    payload = {
        "receipt_id": "rcpt-001",
        "project_id": "proj-1",
        "repo_path": "/tmp/demo-repo",
        "branch": "feat/spec-sync",
        "commit_sha": SAMPLE_SHA,
        "source": "claude",
        "session_id": "sess-1",
        "role": "implement",
        "reported_at": "2026-06-01T12:00:00Z",
        "summary": "Implemented token store and receipts",
        "test_results": {"passed": 12, "failed": 0},
        "evidence_source": "agent_reported",
        "spec_revision": "rev-3",
        "criteria_reported": [{"id": "AC1", "status": "passed"}],
        "delivery_event": "implementation_reported",
    }

    stored, created = spec_receipts.record_receipt("S15", payload, receipts_dir=tmp_path)
    assert created is True
    for key, value in payload.items():
        assert stored[key] == value
    assert stored["spec_id"] == "S15"

    listed = spec_receipts.list_receipts("s15", receipts_dir=tmp_path)
    assert len(listed) == 1
    assert listed[0] == stored


def test_list_receipts_empty_when_missing(tmp_path):
    assert spec_receipts.list_receipts("S999", receipts_dir=tmp_path) == []


def test_record_receipt_idempotent_on_receipt_id(tmp_path):
    first, created1 = spec_receipts.record_receipt(
        "S18",
        {
            "receipt_id": "rcpt-fixed",
            "delivery_event": "progress",
            "evidence_source": "agent_reported",
            "summary": "First report",
        },
        receipts_dir=tmp_path,
    )
    second, created2 = spec_receipts.record_receipt(
        "S18",
        {
            "receipt_id": "rcpt-fixed",
            "delivery_event": "progress",
            "evidence_source": "agent_reported",
            "summary": "Duplicate report with updated summary",
        },
        receipts_dir=tmp_path,
    )

    assert created1 is True
    assert created2 is False
    assert second == first
    assert len(spec_receipts.list_receipts("S18", receipts_dir=tmp_path)) == 1


def test_record_receipt_deduplicates_same_commit_and_role_but_allows_distinct_sessions_or_roles(
    tmp_path,
):
    claude_impl, created1 = spec_receipts.record_receipt(
        "S22",
        {
            "receipt_id": "rcpt-claude-1",
            "commit_sha": SAMPLE_SHA,
            "source": "claude",
            "session_id": "sess-claude",
            "role": "implement",
            "evidence_source": "agent_reported",
            "delivery_event": "implementation_reported",
            "summary": "Claude implemented feature",
        },
        receipts_dir=tmp_path,
    )
    assert created1 is True

    # Same (evidence_source, commit_sha, session_id, role, delivery_event) with new receipt_id -> deduplicated.
    dup, created_dup = spec_receipts.record_receipt(
        "S22",
        {
            "receipt_id": "rcpt-claude-2",
            "commit_sha": SAMPLE_SHA.upper(),
            "source": "claude",
            "session_id": "sess-claude",
            "role": "implement",
            "evidence_source": "agent_reported",
            "delivery_event": "implementation_reported",
            "summary": "Retry of same report",
        },
        receipts_dir=tmp_path,
    )
    assert created_dup is False
    assert dup["receipt_id"] == claude_impl["receipt_id"]

    # Distinct session + role (e.g. Antigravity review) on the SAME commit_sha -> ALLOWED.
    review_rcpt, created_review = spec_receipts.record_receipt(
        "S22",
        {
            "receipt_id": "rcpt-ag-review",
            "commit_sha": SAMPLE_SHA,
            "source": "antigravity",
            "session_id": "sess-antigravity",
            "role": "review",
            "evidence_source": "agent_reported",
            "delivery_event": "review",
            "summary": "Reviewed and approved",
        },
        receipts_dir=tmp_path,
    )
    assert created_review is True
    assert review_rcpt["role"] == "review"

    # Git-detected merged receipt on the SAME commit_sha -> ALLOWED.
    git_rcpt, created_git = spec_receipts.record_receipt(
        "S22",
        {
            "receipt_id": "rcpt-git-merge",
            "commit_sha": SAMPLE_SHA,
            "source": "git_scanner",
            "session_id": None,
            "role": None,
            "evidence_source": "git_detected",
            "delivery_event": "merged",
            "summary": "Merged to main",
        },
        receipts_dir=tmp_path,
    )
    assert created_git is True
    assert git_rcpt["evidence_source"] == "git_detected"

    all_receipts = spec_receipts.list_receipts("S22", receipts_dir=tmp_path)
    assert len(all_receipts) == 3


def test_record_receipt_allows_multiple_empty_commit_progress_receipts(tmp_path):
    _, c1 = spec_receipts.record_receipt(
        "S25",
        {
            "receipt_id": "rcpt-p1",
            "commit_sha": "",
            "session_id": "sess-1",
            "role": "implement",
            "evidence_source": "agent_reported",
            "delivery_event": "progress",
            "summary": "Step 1 done",
        },
        receipts_dir=tmp_path,
    )
    _, c2 = spec_receipts.record_receipt(
        "S25",
        {
            "receipt_id": "rcpt-p2",
            "commit_sha": "",
            "session_id": "sess-1",
            "role": "implement",
            "evidence_source": "agent_reported",
            "delivery_event": "progress",
            "summary": "Step 2 done",
        },
        receipts_dir=tmp_path,
    )
    assert c1 is True
    assert c2 is True
    assert len(spec_receipts.list_receipts("S25", receipts_dir=tmp_path)) == 2


def test_record_receipt_validates_evidence_source_and_delivery_event(tmp_path):
    with pytest.raises(ValueError):
        spec_receipts.record_receipt(
            "S30",
            {"evidence_source": "magic", "delivery_event": "progress"},
            receipts_dir=tmp_path,
        )
    with pytest.raises(ValueError):
        spec_receipts.record_receipt(
            "S30",
            {"evidence_source": "agent_reported", "delivery_event": "deployed_to_mars"},
            receipts_dir=tmp_path,
        )


def test_default_receipts_dir_uses_youros_home(tmp_path, monkeypatch):
    monkeypatch.setenv("YOUROS_HOME", str(tmp_path))
    _, created = spec_receipts.record_receipt(
        "S77",
        {"delivery_event": "progress", "evidence_source": "agent_reported"},
    )
    assert created is True
    assert (tmp_path / "spec_receipts" / "S77.json").exists()


def test_concurrent_receipt_writes_preserve_all_entries(tmp_path):
    def _write(idx: int):
        return spec_receipts.record_receipt(
            "S88",
            {
                "receipt_id": f"rcpt-{idx}",
                "session_id": f"sess-{idx}",
                "role": "implement",
                "commit_sha": f"{idx:040x}",
                "evidence_source": "agent_reported",
                "delivery_event": "progress",
                "summary": f"Update {idx}",
            },
            receipts_dir=tmp_path,
        )

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(_write, range(16)))

    assert all(created for _, created in results)
    assert len(spec_receipts.list_receipts("S88", receipts_dir=tmp_path)) == 16


def test_compute_delivery_state_precedence():
    # Complete spec status always wins.
    assert spec_receipts.compute_delivery_state("complete", []) == "complete"
    assert (
        spec_receipts.compute_delivery_state(
            "complete",
            [{"delivery_event": "progress"}],
        )
        == "complete"
    )

    # Merged beats implementation_reported and review.
    assert (
        spec_receipts.compute_delivery_state(
            "in_progress",
            [
                {"delivery_event": "progress"},
                {"delivery_event": "implementation_reported"},
                {"delivery_event": "review"},
                {"delivery_event": "merged"},
            ],
        )
        == "merged"
    )

    # Implementation reported + review => ready_for_review.
    assert (
        spec_receipts.compute_delivery_state(
            "in_progress",
            [
                {"delivery_event": "implementation_reported"},
                {"delivery_event": "review"},
            ],
        )
        == "ready_for_review"
    )

    # Complete event while spec_status is not yet complete => ready_for_review.
    assert (
        spec_receipts.compute_delivery_state(
            "in_progress",
            [{"delivery_event": "complete"}],
        )
        == "ready_for_review"
    )

    # Implementation reported alone => ready_for_review, so Confirm Complete is offered.
    assert (
        spec_receipts.compute_delivery_state(
            "in_progress",
            [
                {"delivery_event": "progress"},
                {"delivery_event": "implementation_reported"},
            ],
        )
        == "ready_for_review"
    )

    # Progress or standalone review or active claims => in_progress.
    assert (
        spec_receipts.compute_delivery_state(
            "ready",
            [{"delivery_event": "progress"}],
        )
        == "in_progress"
    )
    assert (
        spec_receipts.compute_delivery_state(
            "ready",
            [{"delivery_event": "review"}],
        )
        == "in_progress"
    )
    assert (
        spec_receipts.compute_delivery_state(
            "ready",
            [],
            active_claims=[{"session_id": "sess-1"}],
        )
        == "in_progress"
    )

    # No receipts and no active claims (or only orphan receipt) => unstarted.
    assert spec_receipts.compute_delivery_state("ready", []) == "unstarted"
    assert (
        spec_receipts.compute_delivery_state(
            "ready",
            [{"delivery_event": "orphan"}],
            active_claims=[],
        )
        == "unstarted"
    )


def test_settings_store_spec_completion_policy_constants_and_helper(tmp_path):
    assert settings_store.VALID_SPEC_COMPLETION_POLICIES == (
        "complete_on_merge",
        "require_review",
        "complete_on_report",
    )
    assert settings_store.DEFAULT_SPEC_COMPLETION_POLICY == "complete_on_merge"

    assert settings_store.get_spec_completion_policy({}) == "complete_on_merge"
    assert (
        settings_store.get_spec_completion_policy(
            {"spec_completion_policy": "require_review"}
        )
        == "require_review"
    )
    assert (
        settings_store.get_spec_completion_policy(
            {"spec_completion_policy": "complete_on_report"}
        )
        == "complete_on_report"
    )
    assert (
        settings_store.get_spec_completion_policy(
            {"spec_completion_policy": "not_a_real_policy"}
        )
        == "complete_on_merge"
    )

    sf = tmp_path / "settings.json"
    with patch("services.settings_store.SETTINGS_PATH", sf):
        loaded = settings_store.settings_store.load()
        assert loaded["spec_completion_policy"] == "complete_on_merge"
        assert settings_store.get_spec_completion_policy() == "complete_on_merge"

        settings_store.settings_store.update({"spec_completion_policy": "require_review"})
        assert settings_store.get_spec_completion_policy() == "require_review"

        with pytest.raises(ValueError):
            settings_store.settings_store.update({"spec_completion_policy": "bogus"})


@pytest.fixture
def receipts_home(tmp_path, monkeypatch):
    monkeypatch.setenv("YOUROS_HOME", str(tmp_path))
    (tmp_path / "spec_receipts").mkdir()
    return tmp_path / "spec_receipts"


@pytest.mark.parametrize("raw", ['{"receipts": [{"receipt_id": "old"', '[{"receipt_id": "old"', "", "null"])
def test_damaged_receipts_are_kept_whole_and_flagged(receipts_home, raw):
    path = receipts_home / "S7.json"
    path.write_text(raw)
    assert spec_receipts.list_receipts("S7") == []
    assert spec_receipts.receipts_damaged("S7") is True

    stored, created = spec_receipts.record_receipt("S7", {"receipt_id": "new"})
    assert created and stored["receipt_id"] == "new"
    assert [r["receipt_id"] for r in spec_receipts.list_receipts("S7")] == ["new"]
    assert spec_receipts.receipts_damaged("S7") is True  # The old progress is still missing.
    kept = list(receipts_home.glob("S7.json.corrupt.*"))
    assert [k.read_text() for k in kept] == [raw]


@pytest.mark.parametrize("raw", ['[{"receipt_id": "old"}]', ' {"receipts": [{"receipt_id": "old"}]}'])
def test_both_older_receipt_shapes_still_load(receipts_home, raw):
    (receipts_home / "S7.json").write_text(raw)
    spec_receipts.record_receipt("S7", {"receipt_id": "new"})
    assert [r["receipt_id"] for r in spec_receipts.list_receipts("S7")] == ["old", "new"]
    assert spec_receipts.receipts_damaged("S7") is False
    assert spec_receipts.receipts_damaged("S8") is False


@pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() == 0, reason="needs file permissions")
def test_unreadable_receipts_are_never_overwritten(receipts_home):
    path = receipts_home / "S7.json"
    raw = '{"receipts": [{"receipt_id": "old"}]}'
    path.write_text(raw)
    path.chmod(0)
    try:
        assert spec_receipts.list_receipts("S7") == []
        assert spec_receipts.receipts_damaged("S7") is True
        with pytest.raises(OSError):
            spec_receipts.record_receipt("S7", {"receipt_id": "new"})
    finally:
        path.chmod(0o600)
    assert path.read_text() == raw


@pytest.mark.asyncio
async def test_receipts_response_says_when_progress_could_not_be_read(receipts_home, monkeypatch):
    from routers import specs

    spec = receipts_home.parent / "plan.md"
    spec.write_text("---\ntitle: Plan\nstatus: spec\nspec_id: S7\n---\n")
    monkeypatch.setattr(specs, "_resolve_active_spec_by_id", lambda _id: spec)
    assert (await specs.get_spec_receipts_by_id("S7"))["progress_unavailable"] is False
    (receipts_home / "S7.json").write_text("{bad")
    assert (await specs.get_spec_receipts_by_id("S7"))["progress_unavailable"] is True
    monkeypatch.setattr(specs, "_resolve_active_spec_by_id", lambda _id: None)
    monkeypatch.setattr(specs, "_find_archived_spec_by_id", lambda _id: spec)
    assert (await specs.get_spec_receipts_by_id("S7"))["progress_unavailable"] is True
