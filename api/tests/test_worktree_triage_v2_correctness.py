"""
Correctness tests for worktree-triage-v2-2026-05-13.md.
Re-runs git log for the absorbed sample of worktrees and asserts the
classification matches the rule.

Rule:
  ABSORBED: git log main..<branch> is empty
"""
import os
import subprocess
import pytest

# Repo root is derived at runtime (env override first, then git) so the
# test is checkout-agnostic instead of pinning one machine's path.
REPO = os.environ.get("YOUROS_REPO_ROOT") or subprocess.run(
    ["git", "rev-parse", "--show-toplevel"],
    capture_output=True,
    text=True,
).stdout.strip() or "."


def _run(cmd):
    r = subprocess.run(cmd, shell=True, capture_output=True, text=True, cwd=REPO)
    return r.stdout.strip()


def _log_ahead(branch):
    return _run(f"git log main..{branch} --oneline")


# --- ABSORBED sample (first 3) ---
ABSORBED_SAMPLE = [
    ("worktree-agent-build-agent-completion-push-hook-651d67",),
    ("worktree-agent-diagnose-agents-test-cancel-all-f99075",),
    ("worktree-agent-diagnose-store-drift-52cb2a2e",),
]


@pytest.mark.parametrize("branch", [b for (b,) in ABSORBED_SAMPLE])
def test_absorbed_log_empty(branch):
    """ABSORBED: git log main..<branch> must be empty."""
    assert _log_ahead(branch) == "", (
        f"Branch {branch} has commits ahead of main but was classified ABSORBED"
    )
