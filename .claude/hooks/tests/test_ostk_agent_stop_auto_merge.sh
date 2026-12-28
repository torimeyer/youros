#!/bin/bash
# Tests: ostk-agent-stop.sh auto-merges worktree branches onto main via SubagentStop.
#
# Verifies the fix for →1548: background/worktree agents were skipped by
# complete-agent.sh (PostToolUse fires at launch, not finish). SubagentStop
# fires in the CHILD session when the agent actually exits. The hook uses
# git plumbing (git-common-dir + git branch --show-current) to find the
# main repo and branch — no side-channel name files required.
#
# →2466 made auto-merge opt-in (AGENT_AUTO_MERGE_ENABLED=1) and added a
# dirty-worktree guard. Merge-path tests set the env var explicitly; tests 5
# and 6 cover the SKIP-OPT-IN and ATTN-DIRTY-SKIP guards (→3039).
set -uo pipefail

HOOK="$(cd "$(dirname "$0")/.." && pwd)/ostk-agent-stop.sh"
WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT

# Mock external commands: ostk (kernel write), curl (/complete call).
BIN="$WORK/bin"
mkdir -p "$BIN"
printf '#!/bin/bash\nexit 0\n' > "$BIN/ostk"
chmod +x "$BIN/ostk"
cat <<'EOF' > "$BIN/curl"
#!/bin/bash
if [[ "$*" == *"/api/review-gate/status"* ]]; then
    if [ "${MOCK_REVIEW_GATE_FAIL:-0}" = "1" ]; then
        exit 7
    fi
    printf '{"enabled": %s}\n' "${MOCK_REVIEW_GATE_ENABLED:-false}"
fi
exit 0
EOF
chmod +x "$BIN/curl"

FAIL=0

# run_hook_in_worktree WORKTREE_DIR AGENT_NAME [AUTO_MERGE] → prints hook stderr
# AUTO_MERGE=1 sets AGENT_AUTO_MERGE_ENABLED=1; anything else leaves it unset.
run_hook_in_worktree() {
    local wt_dir="$1" name="$2" auto="${3:-}"
    local envset="-u AGENT_AUTO_MERGE_ENABLED"
    [ "$auto" = "1" ] && envset="AGENT_AUTO_MERGE_ENABLED=1"
    local homed="$WORK/home-$name"
    mkdir -p "$homed/.youros/subagents"
    printf '%s' "$name" > "$homed/.youros/subagents/last.name"
    local payload='{"session_id":"test-session-'"$name"'"}'
    # Run hook with CWD inside the worktree so git commands see worktree context.
    env $envset PATH="$BIN:$PATH" HOME="$homed" \
        bash -c "cd '$wt_dir' && bash '$HOOK'" <<< "$payload" 2>&1 >/dev/null || true
}

# ── Test 1: worktree branch fast-forwards onto main ──────────────────────
echo "=== test 1: SubagentStop auto-merges worktree branch onto main ==="
REPO1="$WORK/repo1"
git init -q "$REPO1"
git -C "$REPO1" config user.email "test@test.com"
git -C "$REPO1" config user.name "Test"
git -C "$REPO1" commit --allow-empty -m "init" -q

# Create a worktree on a branch named worktree-agent-<slug>
WT_BRANCH="worktree-agent-test-bg-agent-$(date +%s)"
WT_DIR="$WORK/wt1"
git -C "$REPO1" worktree add -q -b "$WT_BRANCH" "$WT_DIR"
git -C "$WT_DIR" commit --allow-empty -m "agent work in worktree" -q

WANT_TIP=$(git -C "$WT_DIR" rev-parse "$WT_BRANCH")
MAIN_BEFORE=$(git -C "$REPO1" rev-parse main 2>/dev/null || git -C "$REPO1" rev-parse HEAD)

STDERR1=$(run_hook_in_worktree "$WT_DIR" "test-bg-agent" 1)
MAIN_AFTER=$(git -C "$REPO1" rev-parse main 2>/dev/null || git -C "$REPO1" rev-parse HEAD)

if [ "$MAIN_AFTER" = "$WANT_TIP" ]; then
    echo "PASS: main fast-forwarded to $MAIN_AFTER"
    echo "  hook says: $STDERR1"
else
    echo "FAIL: main not fast-forwarded. want=$WANT_TIP got=$MAIN_AFTER (before=$MAIN_BEFORE)"
    echo "  hook says: $STDERR1"
    FAIL=1
fi

# Verify MERGED entry in merge-debt.log
HOMED1="$WORK/home-test-bg-agent"
if grep -q "MERGED" "$HOMED1/.youros/logs/merge-debt.log" 2>/dev/null; then
    echo "PASS: merge-debt.log has MERGED entry"
else
    echo "FAIL: merge-debt.log missing MERGED entry"
    cat "$HOMED1/.youros/logs/merge-debt.log" 2>/dev/null || echo "(log missing)"
    FAIL=1
fi

# ── Test 2: non-worktree-agent branch is silently skipped ────────────────
echo "=== test 2: non-worktree-agent branch skipped without logging ==="
REPO2="$WORK/repo2"
git init -q "$REPO2"
git -C "$REPO2" config user.email "test@test.com"
git -C "$REPO2" config user.name "Test"
git -C "$REPO2" commit --allow-empty -m "init" -q

# Worktree on a branch that does NOT start with worktree-agent-
WT_BRANCH2="feature-foo-$(date +%s)"
WT_DIR2="$WORK/wt2"
git -C "$REPO2" worktree add -q -b "$WT_BRANCH2" "$WT_DIR2"
git -C "$WT_DIR2" commit --allow-empty -m "non-agent work" -q

MAIN_BEFORE2=$(git -C "$REPO2" rev-parse main 2>/dev/null || git -C "$REPO2" rev-parse HEAD)
STDERR2=$(run_hook_in_worktree "$WT_DIR2" "test-skip-agent")
MAIN_AFTER2=$(git -C "$REPO2" rev-parse main 2>/dev/null || git -C "$REPO2" rev-parse HEAD)

if [ "$MAIN_AFTER2" = "$MAIN_BEFORE2" ]; then
    echo "PASS: main unchanged for non-worktree-agent branch"
else
    echo "FAIL: main changed for non-worktree-agent branch. before=$MAIN_BEFORE2 after=$MAIN_AFTER2"
    FAIL=1
fi

# ── Test 3: diverged history — main unchanged, ATTN-NOT-FF in debt log ───
echo "=== test 3: diverged branch logs ATTN and leaves main unchanged ==="
REPO3="$WORK/repo3"
git init -q "$REPO3"
git -C "$REPO3" config user.email "test@test.com"
git -C "$REPO3" config user.name "Test"
git -C "$REPO3" commit --allow-empty -m "init" -q

WT_BRANCH3="worktree-agent-diverged-$(date +%s)"
WT_DIR3="$WORK/wt3"
git -C "$REPO3" worktree add -q -b "$WT_BRANCH3" "$WT_DIR3"
git -C "$WT_DIR3" commit --allow-empty -m "worktree commit" -q
# Diverge main
git -C "$REPO3" commit --allow-empty -m "main diverged commit" -q

MAIN_BEFORE3=$(git -C "$REPO3" rev-parse main 2>/dev/null || git -C "$REPO3" rev-parse HEAD)
STDERR3=$(run_hook_in_worktree "$WT_DIR3" "test-div-agent" 1)
MAIN_AFTER3=$(git -C "$REPO3" rev-parse main 2>/dev/null || git -C "$REPO3" rev-parse HEAD)

if [ "$MAIN_AFTER3" = "$MAIN_BEFORE3" ]; then
    echo "PASS: main unchanged for diverged branch"
    echo "  hook says: $STDERR3"
else
    echo "FAIL: main changed for diverged branch. before=$MAIN_BEFORE3 after=$MAIN_AFTER3"
    FAIL=1
fi

HOMED3="$WORK/home-test-div-agent"
if grep -q "ATTN-NOT-FF" "$HOMED3/.youros/logs/merge-debt.log" 2>/dev/null; then
    echo "PASS: merge-debt.log has ATTN-NOT-FF entry"
else
    echo "FAIL: merge-debt.log missing ATTN-NOT-FF entry"
    cat "$HOMED3/.youros/logs/merge-debt.log" 2>/dev/null || echo "(log missing)"
    FAIL=1
fi

# ── Test 4: empty AGENT_NAME (bridge-guard case) still auto-merges ───────
# This is the primary regression that caused 8 of 12 agents to miss auto-merge.
# When register-agent.sh exits via bridge guard, last.name is never written.
# Auto-merge must still fire because it uses git plumbing, not last.name.
echo "=== test 4: empty AGENT_NAME (bridge-guard case) still auto-merges ==="
REPO4="$WORK/repo4"
git init -q "$REPO4"
git -C "$REPO4" config user.email "test@test.com"
git -C "$REPO4" config user.name "Test"
git -C "$REPO4" commit --allow-empty -m "init" -q

WT_BRANCH4="worktree-agent-bridge-guard-$(date +%s)"
WT_DIR4="$WORK/wt4"
git -C "$REPO4" worktree add -q -b "$WT_BRANCH4" "$WT_DIR4"
git -C "$WT_DIR4" commit --allow-empty -m "agent work (bridge-guard case)" -q

WANT_TIP4=$(git -C "$WT_DIR4" rev-parse "$WT_BRANCH4")

# Use a fresh home dir with NO last.name written (simulating bridge guard)
HOMED4="$WORK/home-bridge-no-name"
mkdir -p "$HOMED4/.youros/subagents"
# Intentionally do NOT write last.name

STDERR4=$(env AGENT_AUTO_MERGE_ENABLED=1 PATH="$BIN:$PATH" HOME="$HOMED4" bash -c "cd '$WT_DIR4' && bash '$HOOK'" <<< '{}' 2>&1 >/dev/null || true)
MAIN_AFTER4=$(git -C "$REPO4" rev-parse main 2>/dev/null || git -C "$REPO4" rev-parse HEAD)

if [ "$MAIN_AFTER4" = "$WANT_TIP4" ]; then
    echo "PASS: main fast-forwarded even with empty AGENT_NAME"
    echo "  hook says: $STDERR4"
else
    echo "FAIL: main not fast-forwarded for bridge-guard case. want=$WANT_TIP4 got=$MAIN_AFTER4"
    echo "  hook says: $STDERR4"
    FAIL=1
fi

if grep -q "MERGED" "$HOMED4/.youros/logs/merge-debt.log" 2>/dev/null; then
    echo "PASS: merge-debt.log has MERGED entry with unknown agent label"
else
    echo "FAIL: merge-debt.log missing MERGED entry"
    cat "$HOMED4/.youros/logs/merge-debt.log" 2>/dev/null || echo "(log missing)"
    FAIL=1
fi

# ── Test 5: no opt-in env var — main unchanged, SKIP-OPT-IN logged ───────
echo "=== test 5: without AGENT_AUTO_MERGE_ENABLED, main unchanged and SKIP-OPT-IN logged ==="
REPO5="$WORK/repo5"
git init -q "$REPO5"
git -C "$REPO5" config user.email "test@test.com"
git -C "$REPO5" config user.name "Test"
git -C "$REPO5" commit --allow-empty -m "init" -q

WT_BRANCH5="worktree-agent-no-optin-$(date +%s)"
WT_DIR5="$WORK/wt5"
git -C "$REPO5" worktree add -q -b "$WT_BRANCH5" "$WT_DIR5"
git -C "$WT_DIR5" commit --allow-empty -m "agent work, no opt-in" -q

MAIN_BEFORE5=$(git -C "$REPO5" rev-parse main 2>/dev/null || git -C "$REPO5" rev-parse HEAD)
STDERR5=$(run_hook_in_worktree "$WT_DIR5" "test-no-optin")
MAIN_AFTER5=$(git -C "$REPO5" rev-parse main 2>/dev/null || git -C "$REPO5" rev-parse HEAD)

if [ "$MAIN_AFTER5" = "$MAIN_BEFORE5" ]; then
    echo "PASS: main unchanged without opt-in"
    echo "  hook says: $STDERR5"
else
    echo "FAIL: main changed without opt-in. before=$MAIN_BEFORE5 after=$MAIN_AFTER5"
    FAIL=1
fi

HOMED5="$WORK/home-test-no-optin"
if grep -q "SKIP-OPT-IN" "$HOMED5/.youros/logs/merge-debt.log" 2>/dev/null; then
    echo "PASS: merge-debt.log has SKIP-OPT-IN entry"
else
    echo "FAIL: merge-debt.log missing SKIP-OPT-IN entry"
    cat "$HOMED5/.youros/logs/merge-debt.log" 2>/dev/null || echo "(log missing)"
    FAIL=1
fi

# ── Test 6: opt-in set but worktree dirty — main unchanged, ATTN-DIRTY-SKIP ─
echo "=== test 6: opt-in set but untracked file in worktree, main unchanged and ATTN-DIRTY-SKIP logged ==="
REPO6="$WORK/repo6"
git init -q "$REPO6"
git -C "$REPO6" config user.email "test@test.com"
git -C "$REPO6" config user.name "Test"
git -C "$REPO6" commit --allow-empty -m "init" -q

WT_BRANCH6="worktree-agent-dirty-$(date +%s)"
WT_DIR6="$WORK/wt6"
git -C "$REPO6" worktree add -q -b "$WT_BRANCH6" "$WT_DIR6"
git -C "$WT_DIR6" commit --allow-empty -m "agent work, then an unsaved file" -q
echo "uncommitted report" > "$WT_DIR6/report.txt"

MAIN_BEFORE6=$(git -C "$REPO6" rev-parse main 2>/dev/null || git -C "$REPO6" rev-parse HEAD)
STDERR6=$(run_hook_in_worktree "$WT_DIR6" "test-dirty" 1)
MAIN_AFTER6=$(git -C "$REPO6" rev-parse main 2>/dev/null || git -C "$REPO6" rev-parse HEAD)

if [ "$MAIN_AFTER6" = "$MAIN_BEFORE6" ]; then
    echo "PASS: main unchanged for dirty worktree"
    echo "  hook says: $STDERR6"
else
    echo "FAIL: main changed for dirty worktree. before=$MAIN_BEFORE6 after=$MAIN_AFTER6"
    FAIL=1
fi

HOMED6="$WORK/home-test-dirty"
if grep -q "ATTN-DIRTY-SKIP" "$HOMED6/.youros/logs/merge-debt.log" 2>/dev/null; then
    echo "PASS: merge-debt.log has ATTN-DIRTY-SKIP entry"
else
    echo "FAIL: merge-debt.log missing ATTN-DIRTY-SKIP entry"
    cat "$HOMED6/.youros/logs/merge-debt.log" 2>/dev/null || echo "(log missing)"
    FAIL=1
fi

if [ -f "$WT_DIR6/report.txt" ]; then
    echo "PASS: untracked file in worktree preserved"
else
    echo "FAIL: untracked file in worktree was lost"
    FAIL=1
fi

# ── Done ─────────────────────────────────────────────────────────────────
if [ "$FAIL" -eq 0 ]; then
    echo ""
    echo "all tests passed"
else
    echo ""
    echo "some tests FAILED"
    exit 1
fi
