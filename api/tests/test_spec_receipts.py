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


# ---------------------------------------------------------------------------
# Section 1B: Deterministic 11-row compute_next_step and verification matching
# ---------------------------------------------------------------------------

OTHER_SHA = "b" * 40
THIRD_SHA = "c" * 40

EXPECTED_NEXT_STEP_KEYS = {
    "row",
    "kind",
    "status_label",
    "summary",
    "actions",
    "active_owner",
    "first_unchecked",
    "stale_items",
}


def _make_criterion(cid: str, text: str, *, checked: bool = False) -> dict:
    from services.spec_mutations import _criterion_text_hash, normalize_criterion_text

    norm = normalize_criterion_text(text)
    return {
        "criterion_id": cid,
        "text": text,
        "normalized_text": norm,
        "text_hash": _criterion_text_hash(norm),
        "checked": checked,
    }


def test_next_step_row_1_records_missing_or_damaged():
    step = spec_receipts.compute_next_step(
        "building",
        records_damaged=True,
        active_owner="claude-builder-1",
        criteria=[_make_criterion("ac_1", "Ship feature", checked=False)],
    )
    assert set(step.keys()) == EXPECTED_NEXT_STEP_KEYS
    assert "resume" not in step
    assert step["row"] == 1
    assert step["kind"] == "records_missing_or_damaged"
    assert "Refresh or repair before assigning work" in step["summary"]


def test_next_step_row_2_unclear_outcome():
    step = spec_receipts.compute_next_step(
        "building",
        unclear_outcome=True,
        active_owner="claude-builder-1",
        criteria=[_make_criterion("ac_1", "Ship feature", checked=False)],
    )
    assert set(step.keys()) == EXPECTED_NEXT_STEP_KEYS
    assert step["row"] == 2
    assert step["kind"] == "unclear_outcome"
    assert "Check what happened before starting anything" in step["summary"]


def test_next_step_row_3_active_owner():
    step = spec_receipts.compute_next_step(
        "building",
        active_owner="Claude",
        waiting_on_person={"decision": "Approve migration"},
        criteria=[_make_criterion("ac_1", "Ship feature", checked=False)],
    )
    assert set(step.keys()) == EXPECTED_NEXT_STEP_KEYS
    assert step["row"] == 3
    assert step["kind"] == "active_owner"
    assert step["active_owner"] == "Claude"
    assert step["summary"] == "Open Claude's work. Do not start another."


def test_next_step_row_4_waiting_on_person():
    step = spec_receipts.compute_next_step(
        "building",
        waiting_on_person={"summary": "Approve raising the file limit"},
        review_state={"status": "finding", "findings_count": 1},
    )
    assert set(step.keys()) == EXPECTED_NEXT_STEP_KEYS
    assert step["row"] == 4
    assert step["kind"] == "waiting_on_person"
    assert "Make the pending decision" in step["summary"]
    assert "Approve raising the file limit" in step["summary"]


def test_next_step_row_5_review_problem_or_pending():
    finding_step = spec_receipts.compute_next_step(
        "ready_for_review",
        review_state={"status": "changes_requested", "findings_count": 1},
        interrupted_work={"agent": "claude-1"},
    )
    assert set(finding_step.keys()) == EXPECTED_NEXT_STEP_KEYS
    assert finding_step["row"] == 5
    assert finding_step["kind"] == "review_problem_or_pending"
    assert "Look at the review" in finding_step["summary"]
    assert "finding" in finding_step["summary"].lower()

    pending_step = spec_receipts.compute_next_step(
        "ready_for_review",
        review_state={"pending": True},
    )
    assert pending_step["row"] == 5
    assert pending_step["kind"] == "review_problem_or_pending"
    assert "Look at the review" in pending_step["summary"]
    assert "pending" in pending_step["summary"].lower()


def test_next_step_row_6_interrupted_safe_to_continue():
    step = spec_receipts.compute_next_step(
        "building",
        interrupted_work={"agent": "claude-builder-1", "branch": "feat/resume"},
        outside_work={"uncommitted_count": 2},
    )
    assert set(step.keys()) == EXPECTED_NEXT_STEP_KEYS
    assert step["row"] == 6
    assert step["kind"] == "interrupted_safe_to_continue"
    assert "Resume work in the same folder" in step["summary"]


def test_next_step_row_7_unlinked_or_unchecked_outside_work():
    for outside_kwargs in (
        {"outside_work": {"uncommitted_files": ["api/main.py"]}},
        {"outside_work": {"unlinked_commits": [{"commit_sha": SAMPLE_SHA}]}},
        {
            "reported_test_notes": [
                {
                    "note": "I ran pytest in Terminal",
                    "verification_status": "reported_not_verified",
                    "reported_at": "2026-12-31T12:00:00Z",
                }
            ]
        },
        {
            "human_commit_links": [
                {
                    "commit_sha": SAMPLE_SHA,
                    "linked": True,
                    "verification_status": "not_verified",
                }
            ]
        },
    ):
        step = spec_receipts.compute_next_step(
            "building",
            criteria=[_make_criterion("ac_1", "Run checks", checked=False)],
            **outside_kwargs,
        )
        assert step["row"] == 7
        assert step["kind"] == "unlinked_or_unchecked_outside_work"
        assert "Look at the outside changes, then link or check them" in step["summary"]


def test_next_step_row_8_plan_changed_after_proof():
    c1 = _make_criterion("ac_1", "Isolate practice mode saves", checked=True)
    receipts = [
        {
            "delivery_event": "implementation_reported",
            "spec_revision": "2",
            "commit_sha": SAMPLE_SHA,
            "criteria_reported": [
                {
                    "criterion_id": "ac_1",
                    "text_hash": c1["text_hash"],
                    "text": c1["text"],
                    "passed": True,
                    "evidence": "pytest passed",
                }
            ],
        }
    ]
    step = spec_receipts.compute_next_step(
        "ready_for_review",
        spec_revision=3,
        criteria=[c1],
        receipts=receipts,
    )
    assert set(step.keys()) == EXPECTED_NEXT_STEP_KEYS
    assert step["row"] == 8
    assert step["kind"] == "plan_changed_after_proof"
    assert step["summary"] == "The plan changed after checks ran. Check the affected parts again."


def test_next_step_row_9_unchecked_items_or_no_checklist():
    c1 = _make_criterion("ac_1", "Add project id to task requests", checked=True)
    c2 = _make_criterion("ac_2", "Refuse mismatched project close", checked=False)
    receipts = [
        {
            "delivery_event": "progress",
            "spec_revision": "2",
            "commit_sha": SAMPLE_SHA,
            "criteria_reported": [
                {
                    "criterion_id": "ac_1",
                    "text_hash": c1["text_hash"],
                    "passed": True,
                    "evidence": "unit test",
                }
            ],
        }
    ]
    step = spec_receipts.compute_next_step(
        "building",
        spec_revision=2,
        criteria=[c1, c2],
        receipts=receipts,
    )
    assert step["row"] == 9
    assert step["kind"] == "unchecked_items_or_no_checklist"
    assert "Complete the next open item, or decide how to verify this plan" in step["summary"]
    assert "ac_2" in step["summary"]
    assert "Refuse mismatched project close" in step["summary"]
    assert step["first_unchecked"] == {
        "criterion_id": "ac_2",
        "text": "Refuse mismatched project close",
        "text_hash": c2["text_hash"],
    }

    empty_step = spec_receipts.compute_next_step("ready", spec_revision=1, criteria=[])
    assert empty_step["row"] == 9
    assert empty_step["kind"] == "unchecked_items_or_no_checklist"
    assert "Complete the next open item, or decide how to verify this plan" in empty_step["summary"]
    assert empty_step["first_unchecked"] is None


def test_next_step_row_10_ready_for_acceptance():
    c1 = _make_criterion("ac_1", "Close build task on finish", checked=True)
    receipts = [
        {
            "delivery_event": "implementation_reported",
            "spec_revision": "2",
            "commit_sha": SAMPLE_SHA,
            "test_results": {"passed": 8, "failed": 0},
            "criteria_reported": [
                {
                    "criterion_id": "ac_1",
                    "text_hash": c1["text_hash"],
                    "text": c1["text"],
                    "passed": True,
                    "evidence": "8 passed",
                }
            ],
        }
    ]
    step = spec_receipts.compute_next_step(
        "ready_for_review",
        spec_revision=2,
        head_commit_sha=SAMPLE_SHA,
        criteria=[c1],
        receipts=receipts,
    )
    assert step["row"] == 10
    assert step["kind"] == "ready_for_acceptance"
    assert "Look over the evidence and accept" in step["summary"]


def test_next_step_row_11_none_for_draft_archived_or_clean_accepted():
    draft_step = spec_receipts.compute_next_step(
        "draft",
        spec_revision=1,
        criteria=[_make_criterion("ac_1", "Draft item", checked=False)],
    )
    assert draft_step["row"] == 11
    assert draft_step["kind"] == "none"
    assert draft_step["summary"] == ""
    assert draft_step["actions"] == []

    archived_step = spec_receipts.compute_next_step(
        "complete",
        archived=True,
        spec_revision=2,
        criteria=[_make_criterion("ac_1", "Archived item", checked=True)],
    )
    assert archived_step["row"] == 11
    assert archived_step["kind"] == "none"
    assert archived_step["summary"] == ""
    assert archived_step["actions"] == []

    c1 = _make_criterion("ac_1", "Accepted item", checked=True)
    accepted_step = spec_receipts.compute_next_step(
        "complete",
        spec_revision=2,
        head_commit_sha=SAMPLE_SHA,
        criteria=[c1],
        receipts=[
            {
                "delivery_event": "complete",
                "spec_revision": "2",
                "commit_sha": SAMPLE_SHA,
                "criteria_reported": [
                    {
                        "criterion_id": "ac_1",
                        "text_hash": c1["text_hash"],
                        "passed": True,
                        "evidence": "verified",
                    }
                ],
            }
        ],
    )
    assert accepted_step["row"] == 11
    assert accepted_step["kind"] == "none"
    assert accepted_step["summary"] == ""
    assert accepted_step["actions"] == []


def test_older_merge_does_not_hide_newly_added_unchecked_item():
    c1 = _make_criterion("ac_1", "Original merged item", checked=True)
    c2 = _make_criterion("ac_2", "Newly added follow-up check", checked=False)
    receipts = [
        {
            "delivery_event": "merged",
            "spec_revision": "3",
            "commit_sha": SAMPLE_SHA,
            "criteria_reported": [
                {
                    "criterion_id": "ac_1",
                    "text_hash": c1["text_hash"],
                    "passed": True,
                    "evidence": "merged PR",
                }
            ],
        },
        {
            "delivery_event": "progress",
            "spec_revision": "4",
            "commit_sha": SAMPLE_SHA,
        },
    ]
    assert spec_receipts.compute_delivery_state("building", receipts) == "merged"

    step = spec_receipts.compute_next_step(
        "building",
        spec_revision=4,
        criteria=[c1, c2],
        receipts=receipts,
    )
    assert step["row"] == 9
    assert step["kind"] == "unchecked_items_or_no_checklist"
    assert step["first_unchecked"] == {
        "criterion_id": "ac_2",
        "text": "Newly added follow-up check",
        "text_hash": c2["text_hash"],
    }
    assert "ac_2" in step["summary"]


def test_completed_plan_with_changed_requirements_asks_for_another_check():
    c1_old = _make_criterion("ac_1", "Allow password sign-in", checked=True)
    c1_new = _make_criterion("ac_1", "Allow passkey sign-in with hardware key", checked=True)
    receipts = [
        {
            "delivery_event": "complete",
            "spec_revision": "3",
            "commit_sha": SAMPLE_SHA,
            "criteria_reported": [
                {
                    "criterion_id": "ac_1",
                    "text_hash": c1_old["text_hash"],
                    "text": c1_old["text"],
                    "passed": True,
                    "evidence": "auth tests passed",
                }
            ],
        }
    ]
    # Reworded requirement + bumped revision after completion triggers Row 8 instead of Row 11.
    step = spec_receipts.compute_next_step(
        "complete",
        spec_revision=4,
        criteria=[c1_new],
        receipts=receipts,
    )
    assert step["row"] == 8
    assert step["kind"] == "plan_changed_after_proof"
    assert step["summary"] == "The plan changed after checks ran. Check the affected parts again."
    assert "ac_1" in step["stale_items"]

    # Explicit plan_changed_since_proof on a complete plan also triggers Row 8.
    explicit_step = spec_receipts.compute_next_step(
        "complete",
        plan_changed_since_proof=True,
    )
    assert explicit_step["row"] == 8
    assert explicit_step["kind"] == "plan_changed_after_proof"

    # External edit adding an unchecked item to a completed plan without bumping spec_revision
    # also fires Row 8 rather than hiding it under Row 11.
    ext_added = _make_criterion("ac_2", "Handle offline retry queue", checked=False)
    external_edit_step = spec_receipts.compute_next_step(
        "complete",
        spec_revision=3,
        criteria=[c1_old, ext_added],
        receipts=receipts,
    )
    assert external_edit_step["row"] == 8
    assert external_edit_step["kind"] == "plan_changed_after_proof"
    assert external_edit_step["first_unchecked"]["criterion_id"] == "ac_2"


def test_interrupted_work_now_owned_by_another_agent_names_active_owner_not_resume():
    start_record = {
        "id": "start-1",
        "started_at": "2026-12-31T10:00:00Z",
        "owner": "other-instance",
        "owner_pid": 11111,
        "owner_began": "Thu Dec 31 10:00:00 2026",
        "phase": "started",
        "agents": {
            "l1": {
                "name": "claude-builder-1",
                "state": "launched",
                "at": "2026-12-31T10:00:01Z",
                "pid": 11111,
            },
            "l2": {
                "name": "gemini-builder-2",
                "state": "launched",
                "at": "2026-12-31T10:05:00Z",
                "pid": 22222,
            },
        },
    }
    step = spec_receipts.compute_next_step(
        "building",
        start_record=start_record,
        interrupted_work={"agent": "claude-builder-1"},
        pid_alive_fn=lambda pid: pid == 22222,
    )
    assert step["row"] == 3
    assert step["kind"] == "active_owner"
    assert step["active_owner"] == "gemini-builder-2"
    assert step["summary"] == "Open gemini-builder-2's work. Do not start another."


def test_agent_process_gone_with_no_result_saved_shows_as_interrupted():
    dead_start_record = {
        "id": "start-dead",
        "started_at": "2026-12-31T10:00:00Z",
        "owner": "prior-instance",
        "owner_pid": 44444,
        "owner_began": "Thu Dec 31 10:00:00 2026",
        "phase": "started",
        "agents": {
            "l1": {
                "name": "claude-builder-1",
                "state": "launched",
                "at": "2026-12-31T10:00:01Z",
                "pid": 44444,
            }
        },
    }
    interrupted_step = spec_receipts.compute_next_step(
        "building",
        start_record=dead_start_record,
        agent_records={"claude-builder-1": {"pid": 44444, "status": "running", "spawned_at": "2026-12-31T10:00:02Z"}},
        receipts=[],
        pid_alive_fn=lambda _pid: False,
    )
    assert interrupted_step["row"] == 6
    assert interrupted_step["kind"] == "interrupted_safe_to_continue"
    assert "Resume work in the same folder" in interrupted_step["summary"]

    # If the launch crashed while still "launching" with no agent metadata, it is unclear (Row 2).
    unclear_start_record = {
        "id": "start-unclear",
        "started_at": "2026-12-31T10:00:00Z",
        "owner": "prior-instance",
        "owner_pid": 55555,
        "owner_began": "Thu Dec 31 10:00:00 2026",
        "phase": "started",
        "agents": {
            "l1": {
                "name": "claude-builder-9",
                "state": "launching",
                "at": "2026-12-31T10:00:01Z",
            }
        },
    }
    unclear_step = spec_receipts.compute_next_step(
        "building",
        start_record=unclear_start_record,
        agent_records={},
        pid_alive_fn=lambda _pid: False,
    )
    assert unclear_step["row"] == 2
    assert unclear_step["kind"] == "unclear_outcome"

    # Once the agent ended cleanly with status == "completed", it is finished, not interrupted.
    finished_step = spec_receipts.compute_next_step(
        "building",
        start_record=dead_start_record,
        agent_records={
            "claude-builder-1": {
                "pid": 44444,
                "status": "completed",
                "spawned_at": "2026-12-31T10:00:02Z",
            }
        },
        criteria=[_make_criterion("ac_1", "Next check", checked=False)],
        pid_alive_fn=lambda _pid: False,
    )
    assert finished_step["row"] == 9


def test_rewording_item_or_changing_revision_or_commit_invalidates_verified_mark():
    c_orig = _make_criterion("ac_1", "Validate project path on create", checked=True)
    receipt = {
        "delivery_event": "implementation_reported",
        "spec_revision": "3",
        "commit_sha": SAMPLE_SHA,
        "criteria_reported": [
            {
                "criterion_id": "ac_1",
                "text_hash": c_orig["text_hash"],
                "text": c_orig["text"],
                "passed": True,
                "evidence": "test_create passed",
            }
        ],
    }

    exact = spec_receipts.evaluate_criteria_verification(
        [c_orig], [receipt], spec_revision=3, head_commit_sha=SAMPLE_SHA
    )
    assert exact[0]["verified"] is True
    assert exact[0]["verification_status"] == "verified"

    # Rewording invalidates verified mark even at same revision and commit.
    c_reworded = _make_criterion("ac_1", "Validate canonical repo identity on create", checked=True)
    reworded_eval = spec_receipts.evaluate_criteria_verification(
        [c_reworded], [receipt], spec_revision=3, head_commit_sha=SAMPLE_SHA
    )
    assert reworded_eval[0]["verified"] is False
    assert reworded_eval[0]["verification_status"] == "out_of_date"

    step_reworded = spec_receipts.compute_next_step(
        "ready_for_review",
        spec_revision=3,
        head_commit_sha=SAMPLE_SHA,
        criteria=[c_reworded],
        receipts=[receipt],
    )
    assert step_reworded["row"] == 8
    assert step_reworded["kind"] == "plan_changed_after_proof"
    assert step_reworded["stale_items"] == ["ac_1"]

    # Plan revision drift invalidates verified mark.
    rev_eval = spec_receipts.evaluate_criteria_verification(
        [c_orig], [receipt], spec_revision=4, head_commit_sha=SAMPLE_SHA
    )
    assert rev_eval[0]["verified"] is False
    assert rev_eval[0]["verification_status"] == "out_of_date"

    # Newer code commit invalidates old commit's verified mark.
    commit_eval = spec_receipts.evaluate_criteria_verification(
        [c_orig], [receipt], spec_revision=3, head_commit_sha=OTHER_SHA
    )
    assert commit_eval[0]["verified"] is False
    assert commit_eval[0]["verification_status"] == "out_of_date"


def test_reading_receipts_and_computing_next_step_writes_zero_files_and_mutates_zero_timestamps(
    tmp_path,
):
    import copy as _copy
    import json as _json

    def _snapshot(root):
        snap = {}
        for p in sorted(root.rglob("*")):
            st = p.stat()
            snap[str(p.relative_to(root))] = (
                st.st_mtime_ns,
                st.st_size,
                p.read_bytes() if p.is_file() else None,
            )
        root_st = root.stat()
        snap["."] = (root_st.st_mtime_ns, root_st.st_size, None)
        return snap

    # 1. Empty directory: reading missing spec writes zero files/locks/dirs.
    empty_dir = tmp_path / "empty_store"
    empty_dir.mkdir()
    before_empty = _snapshot(empty_dir)
    assert spec_receipts.list_receipts("S42", receipts_dir=empty_dir) == []
    assert spec_receipts.list_human_commit_links("S42", receipts_dir=empty_dir) == []
    assert spec_receipts.list_reported_test_notes("S42", receipts_dir=empty_dir) == []
    assert spec_receipts.receipts_damaged("S42", receipts_dir=empty_dir) is False
    assert _snapshot(empty_dir) == before_empty

    # 2. Populated store without any sidecar .lock file: reading creates zero lock files and touches zero mtimes.
    pop_dir = tmp_path / "populated_store"
    pop_dir.mkdir()
    c1 = _make_criterion("ac_1", "Keep reads pure", checked=False)
    payload = {
        "version": 1,
        "spec_id": "S42",
        "receipts": [
            {
                "receipt_id": "rcpt-pure-1",
                "spec_id": "S42",
                "commit_sha": SAMPLE_SHA,
                "evidence_source": "agent_reported",
                "delivery_event": "progress",
                "spec_revision": "1",
                "summary": "Initial progress",
                "criteria_reported": [],
            }
        ],
        "human_commit_links": [
            {
                "link_id": "link-1",
                "spec_id": "S42",
                "commit_sha": OTHER_SHA,
                "linked": True,
                "verification_status": "not_verified",
                "verified": False,
                "actor": "person",
                "recorded_at": "2026-12-31T11:00:00Z",
            }
        ],
        "reported_test_notes": [
            {
                "note_id": "tnote-1",
                "spec_id": "S42",
                "note": "Ran pytest",
                "verification_status": "reported_not_verified",
                "verified": False,
                "actor": "person",
                "reported_at": "2026-12-31T11:05:00Z",
            }
        ],
    }
    spec_json = pop_dir / "S42.json"
    spec_json.write_text(_json.dumps(payload), encoding="utf-8")
    fixed_ns = 1_700_000_000_000_000_000
    os.utime(spec_json, ns=(fixed_ns, fixed_ns))
    os.utime(pop_dir, ns=(fixed_ns, fixed_ns))

    before_pop = _snapshot(pop_dir)
    receipts = spec_receipts.list_receipts("S42", receipts_dir=pop_dir)
    links = spec_receipts.list_human_commit_links("S42", receipts_dir=pop_dir)
    notes = spec_receipts.list_reported_test_notes("S42", receipts_dir=pop_dir)
    assert spec_receipts.receipts_damaged("S42", receipts_dir=pop_dir) is False

    criteria_in = [c1]
    receipts_copy = _copy.deepcopy(receipts)
    links_copy = _copy.deepcopy(links)
    notes_copy = _copy.deepcopy(notes)
    criteria_copy = _copy.deepcopy(criteria_in)

    step = spec_receipts.compute_next_step(
        "building",
        spec_revision=1,
        criteria=criteria_in,
        receipts=receipts,
        human_commit_links=links,
        reported_test_notes=notes,
    )
    assert step["row"] == 7
    assert _snapshot(pop_dir) == before_pop
    assert receipts == receipts_copy
    assert links == links_copy
    assert notes == notes_copy
    assert criteria_in == criteria_copy


# ---------------------------------------------------------------------------
# Section 1D: Human commit Link/Unlink, reported test notes, post-finding commits
# ---------------------------------------------------------------------------


def test_record_human_commit_link_and_unlink_backwards_compatible_and_never_marks_verified(
    tmp_path,
):
    # Start from an older bare-list receipt file to verify full backwards compatibility.
    legacy_path = tmp_path / "S50.json"
    legacy_path.write_text('[{"receipt_id": "legacy-1", "delivery_event": "progress"}]', encoding="utf-8")

    linked_rec = spec_receipts.record_human_commit_link(
        "s50",
        SAMPLE_SHA.upper(),
        linked=True,
        actor="person",
        branch="feat/outside",
        message="Fix edge case in terminal",
        receipts_dir=tmp_path,
    )
    assert linked_rec["spec_id"] == "S50"
    assert linked_rec["commit_sha"] == SAMPLE_SHA
    assert linked_rec["linked"] is True
    assert linked_rec["actor"] == "person"
    assert linked_rec["verified"] is False
    assert linked_rec["verification_status"] == "not_verified"

    # Legacy receipt is preserved, and subsequent record_receipt preserves human links.
    spec_receipts.record_receipt(
        "S50",
        {"receipt_id": "rcpt-after-link", "delivery_event": "progress"},
        receipts_dir=tmp_path,
    )
    receipts = spec_receipts.list_receipts("S50", receipts_dir=tmp_path)
    assert [r["receipt_id"] for r in receipts] == ["legacy-1", "rcpt-after-link"]
    assert all(r.get("verification_status") != "verified" for r in receipts)

    # Linking never marks any criterion verified.
    c1 = _make_criterion("ac_1", "Handle outside commit", checked=False)
    eval_after_link = spec_receipts.evaluate_criteria_verification(
        [c1], receipts, spec_revision=1, head_commit_sha=SAMPLE_SHA
    )
    assert eval_after_link[0]["verified"] is False

    # Unlinking records person action and flips effective link state to False.
    unlinked_rec = spec_receipts.record_human_commit_link(
        "S50",
        SAMPLE_SHA,
        linked=False,
        actor="person",
        receipts_dir=tmp_path,
    )
    assert unlinked_rec["linked"] is False
    assert unlinked_rec["verified"] is False
    history = spec_receipts.list_human_commit_links("S50", receipts_dir=tmp_path)
    assert len(history) == 2
    assert [h["linked"] for h in history] == [True, False]


def test_record_reported_test_note_stores_reported_not_verified(tmp_path):
    note_rec = spec_receipts.record_reported_test_note(
        "s51",
        note="Ran focused pytest suite in Warp",
        command="pytest api/tests/test_spec_receipts.py -q",
        actor="person",
        receipts_dir=tmp_path,
    )
    assert note_rec["spec_id"] == "S51"
    assert note_rec["verification_status"] == "reported_not_verified"
    assert note_rec["verified"] is False
    assert note_rec["actor"] == "person"

    # Preserved when normal receipts are recorded afterward.
    spec_receipts.record_receipt(
        "S51",
        {"receipt_id": "rcpt-1", "delivery_event": "progress"},
        receipts_dir=tmp_path,
    )
    notes = spec_receipts.list_reported_test_notes("S51", receipts_dir=tmp_path)
    assert len(notes) == 1
    assert notes[0]["note"] == "Ran focused pytest suite in Warp"
    assert notes[0]["verification_status"] == "reported_not_verified"


def test_has_newer_commit_after_review_finding():
    receipts = [
        {
            "receipt_id": "r-impl-1",
            "delivery_event": "implementation_reported",
            "commit_sha": SAMPLE_SHA,
            "reported_at": "2026-12-31T09:00:00Z",
        },
        {
            "receipt_id": "r-rev-1",
            "delivery_event": "review",
            "role": "review",
            "commit_sha": SAMPLE_SHA,
            "reported_at": "2026-12-31T10:00:00Z",
        },
    ]

    # No newer commit yet (neither by timestamp nor by SHA).
    assert (
        spec_receipts.has_newer_commit_after_review_finding(
            receipts, [], "2026-12-31T10:00:00Z"
        )
        is False
    )
    assert (
        spec_receipts.has_newer_commit_after_review_finding(
            receipts, [], SAMPLE_SHA
        )
        is False
    )

    # Human links a newer hand-fix commit -> True.
    linked = [
        {
            "commit_sha": OTHER_SHA,
            "linked": True,
            "recorded_at": "2026-12-31T10:15:00Z",
        }
    ]
    assert (
        spec_receipts.has_newer_commit_after_review_finding(
            receipts, linked, "2026-12-31T10:00:00Z"
        )
        is True
    )
    assert (
        spec_receipts.has_newer_commit_after_review_finding(
            receipts, linked, SAMPLE_SHA
        )
        is True
    )

    # If the person subsequently unlinked OTHER_SHA, it no longer counts -> False.
    unlinked = [
        *linked,
        {
            "commit_sha": OTHER_SHA,
            "linked": False,
            "recorded_at": "2026-12-31T10:20:00Z",
        },
    ]
    assert (
        spec_receipts.has_newer_commit_after_review_finding(
            receipts, unlinked, "2026-12-31T10:00:00Z"
        )
        is False
    )

    # Newer git-detected or agent commit receipt after finding -> True.
    newer_receipts = [
        *receipts,
        {
            "receipt_id": "r-fix-2",
            "delivery_event": "progress",
            "commit_sha": THIRD_SHA,
            "reported_at": "2026-12-31T10:30:00Z",
        },
    ]
    assert (
        spec_receipts.has_newer_commit_after_review_finding(
            newer_receipts, [], SAMPLE_SHA
        )
        is True
    )


# ---------------------------------------------------------------------------
# Section 1F: Allowlisted Private Delivery Report and Secret/Path Scrubbing
# ---------------------------------------------------------------------------


def test_private_delivery_report_labels_unverified_and_out_of_date_checks():
    c_verified = _make_criterion("ac_1", "Close build task automatically", checked=True)
    c_reworded = _make_criterion("ac_2", "Preserve uncommitted files across handoff", checked=True)
    c_reworded_old = _make_criterion("ac_2", "Reset folder before handoff", checked=True)
    c_unchecked = _make_criterion("ac_3", "Support paired phone view", checked=False)

    receipts = [
        {
            "receipt_id": "rcpt-v",
            "delivery_event": "implementation_reported",
            "spec_revision": "4",
            "commit_sha": SAMPLE_SHA,
            "source": "claude",
            "reported_at": "2026-12-31T11:00:00Z",
            "test_results": {"passed": 12, "failed": 0},
            "criteria_reported": [
                {
                    "criterion_id": "ac_1",
                    "text_hash": c_verified["text_hash"],
                    "text": c_verified["text"],
                    "passed": True,
                    "evidence": "12 unit tests passed",
                },
                {
                    "criterion_id": "ac_2",
                    "text_hash": c_reworded_old["text_hash"],
                    "text": c_reworded_old["text"],
                    "passed": True,
                    "evidence": "old handoff test",
                },
            ],
        }
    ]
    reported_notes = [
        {
            "note_id": "tnote-99",
            "note": "Ran vitest manually in Terminal",
            "verification_status": "reported_not_verified",
            "actor": "person",
            "reported_at": "2026-12-31T11:10:00Z",
        }
    ]
    findings = [
        {
            "finding_id": "find-1",
            "summary": "Phone button height was 38.5px instead of 44px",
            "status": "open",
            "reviewer": "codex",
            "commit_sha": SAMPLE_SHA,
            "reported_at": "2026-12-31T11:15:00Z",
        }
    ]

    report = spec_receipts.build_private_delivery_report(
        spec_id="S60",
        title="Resume Work Delivery",
        goal="Let someone close their Mac, come back, and see the one next step.",
        spec_status="ready_for_review",
        spec_revision=4,
        head_commit_sha=SAMPLE_SHA,
        criteria=[c_verified, c_reworded, c_unchecked],
        receipts=receipts,
        findings=findings,
        reported_test_notes=reported_notes,
    )

    by_id = {chk["check_id"]: chk for chk in report["checks"]}
    assert by_id["ac_1"]["status"] == "Verified"
    assert by_id["ac_2"]["status"] == "Out of date"
    assert by_id["ac_3"]["status"] == "Not verified"
    assert any(
        chk["status"] == "Not verified" and "vitest" in chk["label"].lower()
        for chk in report["checks"]
    )

    # Now simulate a post-repair commit OTHER_SHA after the checks ran on SAMPLE_SHA:
    # ac_1's check on SAMPLE_SHA becomes Out of date until checks rerun on OTHER_SHA.
    post_repair_report = spec_receipts.build_private_delivery_report(
        spec_id="S60",
        title="Resume Work Delivery",
        goal="Let someone close their Mac, come back, and see the one next step.",
        spec_status="ready_for_review",
        spec_revision=4,
        head_commit_sha=OTHER_SHA,
        criteria=[c_verified],
        receipts=receipts,
        findings=findings,
        repairs=[
            {
                "repair_id": "rep-1",
                "summary": "Bumped phone button height to 44px",
                "commit_sha": OTHER_SHA,
                "actor": "person",
                "recorded_at": "2026-12-31T11:25:00Z",
            }
        ],
    )
    post_by_id = {chk["check_id"]: chk for chk in post_repair_report["checks"]}
    assert post_by_id["ac_1"]["status"] == "Out of date"
    assert post_repair_report["repairs"][0]["verification_status"] == "Not verified"

    md = spec_receipts.format_private_delivery_report_markdown(post_repair_report)
    assert "Out of date" in md
    assert "Not verified" in md
    assert "\u2014" not in md


def test_private_delivery_report_scrubs_all_secrets_and_private_paths():
    import json as _json

    secret_handoff = "yos_spec_9f8e7d6c5b4a3210secret"
    secret_bearer = "Bearer eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ0b3JpIn0.sig1234567890"
    secret_sk = "sk-" + "ant-api03-SuperSecretAnthropicKey123456789"
    secret_aiza = "AI" + "zaSyD9876543210SecretGoogleApiKey"
    secret_ghp = "gh" + "p_1234567890abcdefSecretGitHubPat"
    private_repo = "/Users/torimeyer/claude/torios"
    private_wt = "/private/var/folders/xx/worktree-s61"
    private_win = r"C:\Users\torimeyer\repos\torios\app\src\App.tsx"

    c1 = _make_criterion("ac_1", "Protect private report exports", checked=True)
    poisoned_receipt = {
        "receipt_id": "rcpt-sec",
        "spec_id": "S61",
        "repo_path": private_repo,
        "worktree_path": private_wt,
        "token": secret_handoff,
        "handoff_token": secret_handoff,
        "commit_sha": SAMPLE_SHA,
        "spec_revision": "1",
        "delivery_event": "implementation_reported",
        "summary": (
            f"Verified {private_repo}/api/services/spec_receipts.py and "
            f"{private_wt}/app/src/pages/Specs.tsx using {secret_bearer} "
            f"and {secret_sk} and {secret_aiza} and {secret_ghp}"
        ),
        "criteria_reported": [
            {
                "criterion_id": "ac_1",
                "text_hash": c1["text_hash"],
                "passed": True,
                "token": secret_handoff,
                "evidence": (
                    f"Passed pytest {private_repo}/api/tests/test_spec_receipts.py "
                    f"with token={secret_handoff} on {private_win}"
                ),
            }
        ],
    }

    report = spec_receipts.build_private_delivery_report(
        spec_id="S61",
        title=f"Report for {private_repo}",
        goal=f"Keep {secret_handoff} and /Users/torimeyer/.youros/specs/s61.md out of saved files.",
        spec_status="ready_for_review",
        spec_revision=1,
        head_commit_sha=SAMPLE_SHA,
        project_name="yourOS",
        repo_path=private_repo,
        worktree_path=private_wt,
        criteria=[c1],
        receipts=[poisoned_receipt],
        reported_test_notes=[
            {
                "note_id": "n1",
                "note": f"Ran in /Users/torimeyer/claude/torios with {secret_ghp}",
                "handoff_token": secret_handoff,
                "verification_status": "reported_not_verified",
            }
        ],
        extra_context={
            "token": secret_handoff,
            "handoff_token": secret_handoff,
            "repo_path": private_repo,
            "worktree_path": private_wt,
        },
    )

    assert set(report.keys()) == {
        "title",
        "spec_id",
        "goal",
        "status_label",
        "generated_at",
        "checks",
        "findings",
        "repairs",
        "open_items",
        "notes",
    }

    serialized = _json.dumps(report)
    markdown = spec_receipts.format_private_delivery_report_markdown(report)

    for forbidden in (
        secret_handoff,
        "yos_spec_",
        "eyJhbGci",
        secret_sk,
        "sk-" + "ant-",
        secret_aiza,
        "AI" + "zaSy",
        secret_ghp,
        "gh" + "p_",
        "/Users/",
        "torimeyer",
        "/private/",
        "C:\\",
        "handoff_token",
        "worktree_path",
        "repo_path",
    ):
        assert forbidden not in serialized, f"Leaked {forbidden!r} in report dict"
        assert forbidden not in markdown, f"Leaked {forbidden!r} in report markdown"

    # Relative repo path is preserved cleanly.
    assert "api/tests/test_spec_receipts.py" in serialized
    assert "api/tests/test_spec_receipts.py" in markdown


def test_inspect_plan_start_state_is_pure_readonly_and_private_users_symlink_is_scrubbed(
    tmp_path,
):
    import json as _json

    sr_file = tmp_path / "start_records.json"
    sr_payload = {
        "active": {
            "plan:S70": {
                "id": "sr-70",
                "started_at": "2026-12-31T10:00:00Z",
                "owner": "inst",
                "owner_pid": 77777,
                "owner_began": "Thu Dec 31 10:00:00 2026",
                "phase": "started",
                "agents": {
                    "a1": {
                        "name": "claude-builder-70",
                        "state": "launched",
                        "at": "2026-12-31T10:00:01Z",
                        "pid": 77777,
                    }
                },
            }
        },
        "requests": {},
    }
    sr_file.write_text(_json.dumps(sr_payload), encoding="utf-8")
    fixed_ns = 1_700_000_000_000_000_000
    os.utime(sr_file, ns=(fixed_ns, fixed_ns))
    os.utime(tmp_path, ns=(fixed_ns, fixed_ns))

    state = spec_receipts.inspect_plan_start_state(
        "plan:S70",
        start_records_path=sr_file,
        pid_alive_fn=lambda _pid: False,
    )
    assert state["records_damaged"] is False
    assert state["interrupted_agents"] == ["claude-builder-70"]
    assert not (tmp_path / ".start_records.json.lock").exists()
    assert sr_file.stat().st_mtime_ns == fixed_ns

    # Also verify /private/Users/<username> never leaks <username> when repo_path is omitted.
    scrubbed = spec_receipts.scrub_private_report_text(
        "Checked /private/Users/torimeyer and /root/secret_dir/run.sh",
        project_name="yourOS",
    )
    assert "torimeyer" not in scrubbed
    assert "/private/" not in scrubbed
    assert "/root/" not in scrubbed


