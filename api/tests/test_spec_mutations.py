"""Unit and concurrency tests for services.spec_mutations."""

from __future__ import annotations

import fcntl
import hashlib
import threading
import time
from pathlib import Path

import pytest

from services.spec_mutations import (
    SpecRevisionConflictError,
    apply_criteria_updates,
    mutate_spec_locked,
    normalize_criterion_text,
    parse_acceptance_criteria,
    read_frontmatter_value,
    read_spec_revision,
    upsert_frontmatter_key,
)


class TestFrontmatterHelpers:
    def test_read_frontmatter_value_reads_plain_and_quoted_scalars(self) -> None:
        content = (
            "---\n"
            "title: \"Cross-Session Spec Sync\"\n"
            "repo_path: '/tmp/example-repo'\n"
            "status: ready\n"
            "repo_path_extra: /tmp/other\n"
            "---\n\n"
            "status: not-frontmatter\n"
        )
        assert read_frontmatter_value(content, "title") == "Cross-Session Spec Sync"
        assert read_frontmatter_value(content, "repo_path") == "/tmp/example-repo"
        assert read_frontmatter_value(content, "status") == "ready"
        assert read_frontmatter_value(content, "missing") == ""

    def test_read_frontmatter_value_returns_empty_without_valid_block(self) -> None:
        assert read_frontmatter_value("# No frontmatter\nstatus: ready\n", "status") == ""
        assert read_frontmatter_value("---\nstatus: unclosed\n", "status") == ""

    def test_upsert_frontmatter_key_overwrites_existing_repo_path_cleanly(self) -> None:
        content = (
            "---\n"
            "title: Demo Spec\n"
            "repo_path: /old/repo/path\n"
            "status: ready\n"
            "---\n\n"
            "# Demo Spec\n"
        )
        updated = upsert_frontmatter_key(content, "repo_path", "/new/repo/path")
        assert read_frontmatter_value(updated, "repo_path") == "/new/repo/path"
        assert "/old/repo/path" not in updated
        assert "title: Demo Spec" in updated
        assert "status: ready" in updated
        assert updated.endswith("# Demo Spec\n")
        assert updated.count("repo_path:") == 1

    def test_upsert_frontmatter_key_inserts_before_closing_delimiter(self) -> None:
        content = "---\ntitle: Demo\n---\n\n# Body\n"
        updated = upsert_frontmatter_key(content, "spec_revision", "2")
        assert updated == "---\ntitle: Demo\nspec_revision: 2\n---\n\n# Body\n"

    def test_upsert_frontmatter_key_prepends_frontmatter_when_absent(self) -> None:
        content = "# Body\n\n---\n\nParagraph after divider.\n"
        updated = upsert_frontmatter_key(content, "repo_path", "/tmp/work")
        assert updated == (
            "---\n"
            "repo_path: /tmp/work\n"
            "---\n\n"
            "# Body\n\n---\n\nParagraph after divider.\n"
        )

    def test_upsert_frontmatter_key_handles_empty_frontmatter(self) -> None:
        content = "---\n---\n\n# Empty FM\n"
        updated = upsert_frontmatter_key(content, "spec_revision", "3")
        assert updated == "---\nspec_revision: 3\n---\n\n# Empty FM\n"


class TestReadSpecRevision:
    def test_defaults_to_one_when_absent_or_invalid(self) -> None:
        assert read_spec_revision("# Plain spec\n") == 1
        assert read_spec_revision("---\ntitle: No Rev\n---\n") == 1
        assert read_spec_revision("---\nspec_revision: abc\n---\n") == 1
        assert read_spec_revision("---\nspec_revision: 2.5\n---\n") == 1
        assert read_spec_revision("---\nspec_revision: \n---\n") == 1

    def test_reads_integer_and_quoted_integer(self) -> None:
        assert read_spec_revision("---\nspec_revision: 4\n---\n") == 4
        assert read_spec_revision('---\nspec_revision: "7"\n---\n') == 7


class TestNormalizeAndParseCriteria:
    def test_normalize_criterion_text_collapses_spaces_and_trailing_punctuation(self) -> None:
        assert (
            normalize_criterion_text("  API   returns  200 OK.  ")
            == normalize_criterion_text("api returns 200 ok")
        )
        assert (
            normalize_criterion_text("Writes atomically;!")
            == normalize_criterion_text("Writes atomically")
        )
        assert normalize_criterion_text("API returns 200") != normalize_criterion_text(
            "API returns 200 OK"
        )

    def test_parse_prefers_acceptance_criteria_section(self) -> None:
        content = (
            "---\n"
            "title: Scoped Spec\n"
            "---\n\n"
            "## Goals\n\n"
            "- [ ] Goal checkbox should be ignored\n\n"
            "## Acceptance Criteria\n\n"
            "- [ ] First criterion.\n"
            "  - [x] Nested checked item\n"
            "- [X] Uppercase checked item\n"
            "```markdown\n"
            "- [ ] Checkbox inside fenced code block\n"
            "```\n\n"
            "## References\n\n"
            "- [ ] Reference checkbox should be ignored\n"
        )
        criteria = parse_acceptance_criteria(content)
        assert len(criteria) == 3

        assert criteria[0]["criterion_id"] == "ac_1"
        assert criteria[0]["text"] == "First criterion."
        assert criteria[0]["normalized_text"] == "first criterion"
        expected_hash = f"crit_{hashlib.sha1(b'first criterion').hexdigest()[:8]}"
        assert criteria[0]["text_hash"] == expected_hash
        assert criteria[0]["checked"] is False
        assert content.split("\n")[criteria[0]["line_index"]] == "- [ ] First criterion."

        assert criteria[1]["criterion_id"] == "ac_2"
        assert criteria[1]["text"] == "Nested checked item"
        assert criteria[1]["checked"] is True
        assert content.split("\n")[criteria[1]["line_index"]] == "  - [x] Nested checked item"

        assert criteria[2]["criterion_id"] == "ac_3"
        assert criteria[2]["text"] == "Uppercase checked item"
        assert criteria[2]["checked"] is True

    def test_parse_includes_subheadings_inside_acceptance_criteria(self) -> None:
        content = (
            "## Acceptance criteria\n\n"
            "### Backend\n"
            "- [ ] Writes lock file\n"
            "### Frontend\n"
            "- [ ] Shows revision badge\n\n"
            "## Non-goals\n"
            "- [ ] Out of scope item\n"
        )
        criteria = parse_acceptance_criteria(content)
        assert [c["text"] for c in criteria] == [
            "Writes lock file",
            "Shows revision badge",
        ]

    def test_parse_falls_back_to_all_checkboxes_without_ac_heading(self) -> None:
        content = (
            "# Quick Spec\n\n"
            "- [ ] Alpha item\n"
            "- [x] Beta item\n"
        )
        criteria = parse_acceptance_criteria(content)
        assert [c["criterion_id"] for c in criteria] == ["ac_1", "ac_2"]
        assert [c["text"] for c in criteria] == ["Alpha item", "Beta item"]
        assert [c["checked"] for c in criteria] == [False, True]


class TestApplyCriteriaUpdates:
    def test_updates_by_id_hash_and_exact_text_preserving_indentation(self) -> None:
        content = (
            "## Acceptance criteria\n\n"
            "- [ ] First check.\n"
            "  - [ ] Second indented check\n"
            "- [ ] Third check\n"
        )
        parsed = parse_acceptance_criteria(content)
        second_hash = parsed[1]["text_hash"]

        updated, applied, rejected = apply_criteria_updates(
            content,
            [
                {"criterion_id": "ac_1", "passed": True, "evidence": "test_a passed"},
                {"criterion_id": second_hash, "passed": True, "evidence": "test_b passed"},
                {
                    "exact_text": "  THIRD   CHECK! ",
                    "passed": True,
                    "evidence": "test_c passed",
                },
            ],
        )

        assert rejected == []
        assert len(applied) == 3
        assert all(item["already_checked"] is False for item in applied)
        lines = updated.split("\n")
        assert lines[2] == "- [x] First check."
        assert lines[3] == "  - [x] Second indented check"
        assert lines[4] == "- [x] Third check"

    def test_preserves_literal_brackets_inside_criterion_text(self) -> None:
        content = "## Acceptance criteria\n\n- [ ] Renders [ ] icon cleanly\n"
        updated, applied, rejected = apply_criteria_updates(
            content,
            [{"criterion_id": "ac_1", "passed": True, "evidence": "ui check ok"}],
        )
        assert rejected == []
        assert len(applied) == 1
        assert updated == "## Acceptance criteria\n\n- [x] Renders [ ] icon cleanly\n"

    def test_rejects_substring_matching(self) -> None:
        content = (
            "## Acceptance criteria\n\n"
            "- [ ] User can export report as CSV\n"
        )
        updated, applied, rejected = apply_criteria_updates(
            content,
            [
                {
                    "exact_text": "User can export report",
                    "passed": True,
                    "evidence": "ran export",
                },
                {
                    "exact_text": "User can export report as CSV and PDF",
                    "passed": True,
                    "evidence": "ran export",
                },
            ],
        )
        assert updated == content
        assert applied == []
        assert len(rejected) == 2
        assert all(r["reason"] == "criterion_not_found" for r in rejected)

    def test_rejects_ambiguous_duplicate_text_unless_disambiguated_by_id(self) -> None:
        content = (
            "## Acceptance criteria\n\n"
            "- [ ] Endpoint returns 200.\n"
            "- [ ] Endpoint returns 200\n"
        )
        updated, applied, rejected = apply_criteria_updates(
            content,
            [
                {
                    "exact_text": "Endpoint returns 200",
                    "passed": True,
                    "evidence": "curl 200",
                },
            ],
        )
        assert updated == content
        assert applied == []
        assert len(rejected) == 1
        assert rejected[0]["reason"] == "ambiguous_criterion"

        # Ambiguous shared text_hash is also rejected
        shared_hash = parse_acceptance_criteria(content)[0]["text_hash"]
        updated_hash, applied_hash, rejected_hash = apply_criteria_updates(
            content,
            [{"criterion_id": shared_hash, "passed": True, "evidence": "curl 200"}],
        )
        assert updated_hash == content
        assert applied_hash == []
        assert len(rejected_hash) == 1
        assert rejected_hash[0]["reason"] == "ambiguous_criterion"

        # Now disambiguate explicitly by criterion_id
        updated2, applied2, rejected2 = apply_criteria_updates(
            content,
            [
                {
                    "criterion_id": "ac_2",
                    "exact_text": "Endpoint returns 200",
                    "passed": True,
                    "evidence": "curl 200 on second route",
                },
            ],
        )
        assert rejected2 == []
        assert len(applied2) == 1
        assert applied2[0]["criterion_id"] == "ac_2"
        lines = updated2.split("\n")
        assert lines[2] == "- [ ] Endpoint returns 200."
        assert lines[3] == "- [x] Endpoint returns 200"

    def test_rejects_empty_evidence_false_passed_and_check_all(self) -> None:
        content = (
            "## Acceptance criteria\n\n"
            "- [ ] Item one\n"
            "- [ ] Item two\n"
        )
        updated, applied, rejected = apply_criteria_updates(
            content,
            [
                {"criterion_id": "ac_1", "passed": True, "evidence": "   "},
                {"criterion_id": "ac_1", "passed": True, "evidence": ""},
                {"criterion_id": "ac_2", "passed": False, "evidence": "failed"},
                {"criterion_id": "ac_2", "passed": "yes", "evidence": "non-bool"},
                {"check_all": True, "passed": True, "evidence": "bulk"},
            ],
        )
        assert updated == content
        assert applied == []
        reasons = [r["reason"] for r in rejected]
        assert reasons == [
            "missing_evidence",
            "missing_evidence",
            "not_passed",
            "not_passed",
            "check_all_not_supported",
        ]

    def test_already_checked_never_unchecks_and_reports_already_checked(self) -> None:
        content = (
            "## Acceptance criteria\n\n"
            "- [x] Already done\n"
        )
        # Passing False must never uncheck
        updated_fail, applied_fail, rejected_fail = apply_criteria_updates(
            content,
            [{"criterion_id": "ac_1", "passed": False, "evidence": "re-check"}],
        )
        assert updated_fail == content
        assert applied_fail == []
        assert len(rejected_fail) == 1

        # Passing True with evidence reports already_checked=True and keeps content unchanged
        updated_ok, applied_ok, rejected_ok = apply_criteria_updates(
            content,
            [{"criterion_id": "ac_1", "passed": True, "evidence": "confirmed"}],
        )
        assert updated_ok == content
        assert rejected_ok == []
        assert len(applied_ok) == 1
        assert applied_ok[0]["already_checked"] is True
        assert applied_ok[0]["criterion_id"] == "ac_1"


class TestMutateSpecLocked:
    def test_bumps_revision_and_writes_atomically(self, tmp_path: Path) -> None:
        spec = tmp_path / "demo.md"
        locks = tmp_path / "locks"
        spec.write_text(
            "---\n"
            "title: Demo\n"
            "---\n\n"
            "## Acceptance criteria\n\n"
            "- [ ] First item\n",
            encoding="utf-8",
        )

        def _mutator(text: str, rev: int) -> tuple[str, dict]:
            assert rev == 1
            new_text, applied, rejected = apply_criteria_updates(
                text,
                [{"criterion_id": "ac_1", "passed": True, "evidence": "pytest green"}],
            )
            return new_text, {"applied": applied, "rejected": rejected}

        new_text, new_rev, result = mutate_spec_locked(
            spec, _mutator, expected_revision=1, locks_dir=locks
        )
        assert new_rev == 2
        assert read_spec_revision(new_text) == 2
        assert "- [x] First item" in new_text
        assert spec.read_text(encoding="utf-8") == new_text
        assert len(result["applied"]) == 1
        expected_lock = locks / f"{hashlib.sha1(str(spec.resolve()).encode('utf-8')).hexdigest()}.lock"
        assert expected_lock.exists()

    def test_no_op_mutation_does_not_bump_revision(self, tmp_path: Path) -> None:
        spec = tmp_path / "noop.md"
        locks = tmp_path / "locks"
        initial = "---\ntitle: Noop\nspec_revision: 3\n---\n\n## Acceptance criteria\n\n- [x] Done\n"
        spec.write_text(initial, encoding="utf-8")

        new_text, new_rev, result = mutate_spec_locked(
            spec,
            lambda text, rev: (text, "unchanged"),
            expected_revision=3,
            locks_dir=locks,
        )
        assert new_rev == 3
        assert new_text == initial
        assert result == "unchanged"
        assert spec.read_text(encoding="utf-8") == initial

    def test_bump_revision_false_writes_without_incrementing(self, tmp_path: Path) -> None:
        spec = tmp_path / "nobump.md"
        locks = tmp_path / "locks"
        spec.write_text("---\ntitle: NoBump\nspec_revision: 5\n---\n\nBody\n", encoding="utf-8")

        new_text, new_rev, _ = mutate_spec_locked(
            spec,
            lambda text, rev: (upsert_frontmatter_key(text, "repo_path", "/tmp/a"), None),
            expected_revision=5,
            bump_revision=False,
            locks_dir=locks,
        )
        assert new_rev == 5
        assert read_spec_revision(new_text) == 5
        assert read_frontmatter_value(spec.read_text(encoding="utf-8"), "repo_path") == "/tmp/a"

    def test_raises_revision_conflict_error_on_stale_expected_revision(
        self, tmp_path: Path
    ) -> None:
        spec = tmp_path / "conflict.md"
        locks = tmp_path / "locks"
        spec.write_text(
            "---\n"
            "title: Conflict\n"
            "spec_revision: 4\n"
            "---\n\n"
            "## Acceptance criteria\n\n"
            "- [x] Step one\n"
            "- [ ] Step two\n",
            encoding="utf-8",
        )

        called = False

        def _should_not_run(text: str, rev: int) -> tuple[str, None]:
            nonlocal called
            called = True
            return text, None

        with pytest.raises(SpecRevisionConflictError) as exc_info:
            mutate_spec_locked(
                spec, _should_not_run, expected_revision=2, locks_dir=locks
            )

        err = exc_info.value
        assert isinstance(err, ValueError)
        assert not called
        assert err.spec_path == str(spec)
        assert err.expected_revision == 2
        assert err.current_revision == 4
        assert len(err.criteria) == 2
        assert err.criteria[0]["checked"] is True
        assert err.criteria[1]["checked"] is False

    def test_concurrent_threads_preserve_both_criteria_and_advance_revision(
        self, tmp_path: Path
    ) -> None:
        spec = tmp_path / "concurrent.md"
        locks = tmp_path / "locks"
        spec.write_text(
            "---\n"
            "title: Concurrent Spec\n"
            "spec_revision: 1\n"
            "---\n\n"
            "## Acceptance criteria\n\n"
            "- [ ] First criterion\n"
            "- [ ] Second criterion\n"
            "- [ ] Third criterion\n"
            "- [ ] Fourth criterion\n",
            encoding="utf-8",
        )

        criterion_ids = ["ac_1", "ac_2", "ac_3", "ac_4"]
        barrier = threading.Barrier(len(criterion_ids))
        revisions: list[int] = []
        errors: list[BaseException] = []
        rev_guard = threading.Lock()

        def _worker(cid: str) -> None:
            try:
                barrier.wait(timeout=5)

                def _mutator(text: str, rev: int) -> tuple[str, list[dict]]:
                    # Small sleep inside the critical section magnifies any
                    # missing-lock race into a guaranteed lost update.
                    time.sleep(0.02)
                    updated, applied, rejected = apply_criteria_updates(
                        text,
                        [{"criterion_id": cid, "passed": True, "evidence": f"verified {cid}"}],
                    )
                    assert rejected == []
                    return updated, applied

                _, new_rev, _ = mutate_spec_locked(spec, _mutator, locks_dir=locks)
                with rev_guard:
                    revisions.append(new_rev)
            except BaseException as exc:  # pragma: no cover - surfaced below
                with rev_guard:
                    errors.append(exc)

        threads = [threading.Thread(target=_worker, args=(cid,)) for cid in criterion_ids]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=10)

        assert errors == []
        assert sorted(revisions) == [2, 3, 4, 5]

        final_text = spec.read_text(encoding="utf-8")
        assert read_spec_revision(final_text) == 5
        final_criteria = parse_acceptance_criteria(final_text)
        assert len(final_criteria) == 4
        assert all(c["checked"] is True for c in final_criteria)

    def test_advisory_flock_blocks_concurrent_writer_until_released(
        self, tmp_path: Path
    ) -> None:
        spec = tmp_path / "flocked.md"
        locks = tmp_path / "locks"
        locks.mkdir(parents=True, exist_ok=True)
        spec.write_text(
            "---\n"
            "title: Flocked\n"
            "spec_revision: 1\n"
            "---\n\n"
            "## Acceptance criteria\n\n"
            "- [ ] Guarded item\n",
            encoding="utf-8",
        )
        lock_file = locks / f"{hashlib.sha1(str(spec.resolve()).encode('utf-8')).hexdigest()}.lock"

        finished = threading.Event()
        completed_at: list[float] = []

        def _writer() -> None:
            mutate_spec_locked(
                spec,
                lambda text, rev: (
                    apply_criteria_updates(
                        text,
                        [{"criterion_id": "ac_1", "passed": True, "evidence": "ok"}],
                    )[0],
                    None,
                ),
                locks_dir=locks,
            )
            completed_at.append(time.monotonic())
            finished.set()

        with lock_file.open("a+", encoding="utf-8") as external_fh:
            fcntl.flock(external_fh.fileno(), fcntl.LOCK_EX)
            t = threading.Thread(target=_writer)
            t.start()
            # Writer must remain blocked while external flock is held.
            assert not finished.wait(timeout=0.12)
            released_at = time.monotonic()
            fcntl.flock(external_fh.fileno(), fcntl.LOCK_UN)

        t.join(timeout=5)
        assert finished.is_set()
        assert completed_at[0] >= released_at
        assert read_spec_revision(spec.read_text(encoding="utf-8")) == 2

    def test_default_locks_dir_uses_youros_home_and_prepends_revision_without_frontmatter(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        fake_home = tmp_path / "youros_home"
        monkeypatch.setenv("YOUROS_HOME", str(fake_home))
        spec = tmp_path / "plain.md"
        spec.write_text("# Plain Spec\n\n- [ ] Check box\n", encoding="utf-8")

        new_text, new_rev, _ = mutate_spec_locked(
            spec,
            lambda text, rev: (
                apply_criteria_updates(
                    text,
                    [{"criterion_id": "ac_1", "passed": True, "evidence": "done"}],
                )[0],
                None,
            ),
            expected_revision=1,
        )
        assert new_rev == 2
        assert new_text.startswith("---\nspec_revision: 2\n---\n\n# Plain Spec\n")
        assert "- [x] Check box" in new_text
        expected_lock = (
            fake_home
            / "locks"
            / "specs"
            / f"{hashlib.sha1(str(spec.resolve()).encode('utf-8')).hexdigest()}.lock"
        )
        assert expected_lock.exists()

    def test_concurrent_same_expected_revision_allows_one_winner_and_conflicts_loser(
        self, tmp_path: Path
    ) -> None:
        spec = tmp_path / "optimistic.md"
        locks = tmp_path / "locks"
        spec.write_text(
            "---\n"
            "title: Optimistic\n"
            "spec_revision: 1\n"
            "---\n\n"
            "## Acceptance criteria\n\n"
            "- [ ] First\n"
            "- [ ] Second\n",
            encoding="utf-8",
        )

        barrier = threading.Barrier(2)
        wins: list[int] = []
        conflicts: list[SpecRevisionConflictError] = []
        guard = threading.Lock()

        def _worker(cid: str) -> None:
            barrier.wait(timeout=5)
            try:
                _, new_rev, _ = mutate_spec_locked(
                    spec,
                    lambda text, rev: (
                        apply_criteria_updates(
                            text,
                            [{"criterion_id": cid, "passed": True, "evidence": f"ok {cid}"}],
                        )[0],
                        None,
                    ),
                    expected_revision=1,
                    locks_dir=locks,
                )
                with guard:
                    wins.append(new_rev)
            except SpecRevisionConflictError as exc:
                with guard:
                    conflicts.append(exc)

        t1 = threading.Thread(target=_worker, args=("ac_1",))
        t2 = threading.Thread(target=_worker, args=("ac_2",))
        t1.start()
        t2.start()
        t1.join(timeout=10)
        t2.join(timeout=10)

        assert wins == [2]
        assert len(conflicts) == 1
        assert conflicts[0].expected_revision == 1
        assert conflicts[0].current_revision == 2
        assert sum(1 for c in conflicts[0].criteria if c["checked"]) == 1

