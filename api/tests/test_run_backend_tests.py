"""Tests for scripts/run_backend_tests.py, the parallel backend test runner."""
from __future__ import annotations

import argparse
import importlib.util
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "run_backend_tests.py"
_spec = importlib.util.spec_from_file_location("run_backend_tests", SCRIPT)
runner = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(runner)


@pytest.mark.parametrize("n", [1, 2, 4, 7, 24])
def test_split_keeps_every_file_once_and_in_order(n):
    files = runner.discover()
    groups = runner.split(files, runner.weigh(files), n)
    assert [f for g in groups for f in g] == files
    assert len(groups) <= n


def test_discover_finds_nested_test_files():
    files = runner.discover()
    assert Path("tests/test_run_backend_tests.py") in files
    assert any(len(f.parts) > 2 for f in files)


def test_parse_counts_reads_the_summary_line():
    out = "3 failed in the text\n2 failed, 8169 passed, 16 skipped, 1 error in 337.06s (0:05:37)"
    assert runner.parse_counts(out) == {"passed": 8169, "failed": 2, "error": 1, "skipped": 16}


@pytest.mark.parametrize("bad", ["0/4", "5/4", "x", "1"])
def test_parse_part_rejects_nonsense(bad):
    with pytest.raises(argparse.ArgumentTypeError):
        runner.parse_part(bad)


@pytest.mark.parametrize("code,counts_line,expected", [
    (0, "4 passed in 0.10s", 0),
    (1, "FAILED tests/test_x.py::test_y\n1 failed, 3 passed in 0.10s", 1),
    (2, "crashed before any summary", 1),
    (124, "4 passed in 0.10s", 1),
    (0, "4 skipped in 0.10s", 1),
])
def test_exit_code_reports_any_broken_chunk(monkeypatch, code, counts_line, expected):
    monkeypatch.setattr(runner, "run_chunk", lambda *a: (code, counts_line))
    assert runner.main(["--workers", "2"]) == expected


def test_mixed_empty_group_fails(monkeypatch):
    results = iter([(5, "no tests ran in 0.11s")])
    monkeypatch.setattr(runner, "run_chunk", lambda *a: next(results, (0, "4 passed in 0.10s")))
    assert runner.main(["--workers", "2"]) == 1
