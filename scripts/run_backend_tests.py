#!/usr/bin/env python3
"""Run the backend test suite in several processes at once.

Test files are kept in their normal alphabetical order and cut into
consecutive chunks. Each chunk runs in its own pytest process, so a file never
sees leftovers from a different set of neighbours than it does in a plain run.
(Handing files out in a shuffled order made about 200 healthy tests fail.)

Usage:
  scripts/run_backend_tests.py                 # whole suite
  scripts/run_backend_tests.py --part 2/4      # second quarter (used on GitHub)
  scripts/run_backend_tests.py --workers 4
  scripts/run_backend_tests.py -- --tb=long    # extra pytest options

Exit code is 0 only when every chunk passed and at least one test ran.
"""
from __future__ import annotations

import argparse
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
API = REPO / "api"
CHUNKS_PER_WORKER = 3
CHUNK_TIMEOUT_S = 180
# Rough start-up cost of a test file, in "tests", so tiny files still count.
FILE_WEIGHT = 2

_TEST_DEF = re.compile(r"^\s*(?:async )?def test_", re.MULTILINE)
_COUNT = re.compile(r"(\d+) (passed|failed|errors?|skipped)\b")


def discover(api: Path = API) -> list[Path]:
    """Every test file, in the order pytest itself would run them."""
    tests = api / "tests"
    found = {p for pat in ("test_*.py", "*_test.py") for p in tests.rglob(pat)}
    return sorted(p.relative_to(api) for p in found)


def split(items: list, weights: list[int], n: int) -> list[list]:
    """Cut ``items`` into at most ``n`` consecutive groups of similar weight."""
    total = sum(weights)
    groups: list[list] = [[] for _ in range(n)]
    seen = 0
    for item, weight in zip(items, weights):
        groups[min(n - 1, seen * n // total)].append(item)
        seen += weight
    return [g for g in groups if g]


def weigh(files: list[Path], api: Path = API) -> list[int]:
    return [
        FILE_WEIGHT + len(_TEST_DEF.findall((api / f).read_text(encoding="utf-8")))
        for f in files
    ]


def parse_counts(output: str) -> dict[str, int]:
    """Read pytest's closing summary line."""
    counts = {"passed": 0, "failed": 0, "error": 0, "skipped": 0}
    for line in reversed(output.splitlines()):
        if re.search(r" in [\d.]+s", line):
            for number, word in _COUNT.findall(line):
                counts["error" if word.startswith("error") else word] += int(number)
            break
    return counts


def run_chunk(python: str, files: list[Path], extra: list[str]) -> tuple[int, str]:
    cmd = [python, "-m", "pytest", "-p", "release_coverage", "-q", "--tb=short", "--timeout=60", "--timeout-method=thread", *extra, *map(str, files)]
    with tempfile.TemporaryFile() as out_file:
        proc = subprocess.Popen(
            cmd,
            cwd=API,
            stdin=subprocess.DEVNULL,
            stdout=out_file,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        timed_out = False
        try:
            code = proc.wait(timeout=CHUNK_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            timed_out = True
            code = 124
        finally:
            # Reap any leaked child processes in this chunk's process group so
            # background helpers never hold resources or stall CI.
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError, OSError):
                pass
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
        out_file.seek(0)
        text = out_file.read().decode("utf-8", errors="replace")
        if timed_out:
            return 124, f"{text}\nchunk stopped after {CHUNK_TIMEOUT_S}s"
        return code, text


def parse_part(value: str) -> tuple[int, int]:
    match = re.fullmatch(r"(\d+)/(\d+)", value)
    if not match or not 1 <= int(match[1]) <= int(match[2]):
        raise argparse.ArgumentTypeError("use the form 2/4")
    return int(match[1]), int(match[2])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the backend tests in parallel.")
    # Leave room for the frontend tests, which run at the same time.
    parser.add_argument("--workers", type=int, default=max(2, min(8, (os.cpu_count() or 4) * 4 // 7)))
    parser.add_argument("--part", type=parse_part, default=(1, 1), metavar="N/M")
    parser.add_argument("extra", nargs="*", help="extra pytest options, after --")
    args = parser.parse_args(argv)

    venv = API / ".venv" / "bin" / "python"
    python = str(venv) if venv.exists() else sys.executable

    files = discover()
    index, of = args.part
    parts = split(files, weigh(files), of)
    mine = parts[index - 1] if index <= len(parts) else []
    if not mine:
        print("No backend tests found.")
        return 1
    chunks = split(mine, weigh(mine), args.workers * CHUNKS_PER_WORKER)

    started = time.monotonic()
    totals = {"passed": 0, "failed": 0, "error": 0, "skipped": 0}
    broken: list[str] = []
    print(f"{len(mine)} test files, {len(chunks)} chunks, {args.workers} at a time", flush=True)
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        jobs = {}
        for idx, c in enumerate(chunks, start=1):
            print(f"[start {idx}/{len(chunks)}] {c[0]} .. {c[-1]} ({len(c)} files)", flush=True)
            jobs[pool.submit(run_chunk, python, c, args.extra)] = (idx, c, time.monotonic())
        for finished, job in enumerate(as_completed(jobs), start=1):
            idx, c, t0 = jobs[job]
            code, output = job.result()
            for key, number in parse_counts(output).items():
                totals[key] += number
            # Exit code 5 means every test in the chunk was filtered out.
            ok = (code == 0 and any(parse_counts(output).values())) or (code == 5 and any(opt in ("-k", "-m") for opt in args.extra))
            if not ok:
                names = re.findall(r"^(?:FAILED|ERROR) (tests/\S+)", output, re.MULTILINE)
                broken += names or [f"{c[0]} .. {c[-1]} (exit code {code})"]
                print(output, flush=True)
            print(f"[{finished}/{len(chunks)}] chunk {idx} {'ok' if ok else 'FAILED'} in {time.monotonic() - t0:.0f}s ({c[0]} .. {c[-1]})", flush=True)

    print(
        f"{totals['passed']} passed, {totals['failed']} failed, {totals['error']} errors, "
        f"{totals['skipped']} skipped in {time.monotonic() - started:.0f}s"
    )
    for name in broken:
        print(f"FAILED {name}")
    return 1 if broken or not totals["passed"] else 0


if __name__ == "__main__":
    sys.exit(main())
