#!/usr/bin/env bash
# yourOS browser end-to-end tests.
#
# Uses agent-browser (Vercel) to drive a real browser against the running
# frontend on port 3010. Each journey opens pages, clicks elements, fills
# forms, and verifies the UI renders real content (not blank or loading).
#
# This script is designed to be called from e2e_smoke.sh as Phase 6,
# but can also run standalone.
#
# Prerequisites:
#   - agent-browser installed (brew install agent-browser && agent-browser install)
#   - Frontend running on http://localhost:3010
#   - Backend running on http://localhost:8000
#
# Usage:
#   ./scripts/e2e_browser.sh             # run all browser tests
#   SKIP_BROWSER=1 ./scripts/e2e_browser.sh  # skip (exit 0)
#   E2E_REQUIRE_BROWSER=1 ./scripts/e2e_browser.sh  # pre-flight misses FAIL
#                                                    # (exit 1) instead of SKIP (→2804)
#
# The script is idempotent: all test data is cleaned up via the API.

set -u

GREEN='\033[0;32m'
RED='\033[0;31m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
NC='\033[0m'

REPO_DIR="$(cd "$(dirname "$0")/.." && pwd)"
. "$REPO_DIR/scripts/smoke_guard.sh"
SKIP_BROWSER="${SKIP_BROWSER:-0}"
# →2804: when set, the pre-flight checks below fail loudly (exit 1) instead of
# silently skipping (exit 0). The release gate (e2e_smoke.sh) sets this so an
# unreachable frontend/backend or a missing agent-browser cannot produce a
# hollow green release.
E2E_REQUIRE_BROWSER="${E2E_REQUIRE_BROWSER:-0}"
SCREENSHOT_DIR="${REPO_DIR}/e2e-screenshots"

# Use a dedicated agent-browser session so we do not collide with any
# user session that might be open.
export AGENT_BROWSER_SESSION="smoke-${YOUROS_SMOKE_TOKEN:0:12}"
export AGENT_BROWSER_PROFILE="$HOME/browser-profile"

# Set to 1 when the post-kill pgrep check finds the helper still running;
# subsequent ab() calls return 1 silently so FAIL does not inflate per-command.
_AB_STALE_DAEMON=0
_AB_TIMEOUT_FLAG="$(mktemp -t ab-timeout.XXXXXX 2>/dev/null || echo "/tmp/ab-timeout.$$")"
: > "$_AB_TIMEOUT_FLAG" 2>/dev/null || true

PASS=0
FAIL=0
SKIP=0

# Holds the real OS name captured before Journey 5 overwrites it.
# Initialized here so the _browser_cleanup trap can safely reference it
# even if the script is interrupted before Journey 5 runs (set -u safety).
ORIGINAL_OS_NAME=""
# Set to 1 when Journey 5's capture came back empty twice. The restore paths
# use it to warn loudly instead of writing an empty OS name (→2685).
OS_NAME_CAPTURE_FAILED=0
# Set to 1 after a verified successful OS name restore, so the EXIT trap's
# second call is a no-op (→2779).
_OS_NAME_RESTORE_DONE=0

phase_pass() {
    echo -e "  ${GREEN}PASS${NC}  $1"
    PASS=$((PASS + 1))
}

phase_fail() {
    echo -e "  ${RED}FAIL${NC}  $1"
    FAIL=$((FAIL + 1))
}

phase_skip() {
    echo -e "  ${YELLOW}SKIP${NC}  $1"
    SKIP=$((SKIP + 1))
}

header() {
    echo ""
    echo -e "${BLUE}=== $1 ===${NC}"
    echo ""
}

# --- Pre-flight checks -------------------------------------------------------

if [ "$SKIP_BROWSER" = "1" ]; then
    if [ "$E2E_REQUIRE_BROWSER" = "1" ]; then
        echo -e "${YELLOW}WARNING${NC}  SKIP_BROWSER=1 is an explicit operator skip; honoring it even though E2E_REQUIRE_BROWSER=1 requires browser coverage"
    fi
    echo -e "${YELLOW}SKIP${NC}  Browser tests skipped (SKIP_BROWSER=1)"
    exit 0
fi

if ! command -v agent-browser > /dev/null 2>&1; then
    if [ "$E2E_REQUIRE_BROWSER" = "1" ]; then
        echo -e "${RED}FAIL${NC}  agent-browser not installed. Install with: brew install agent-browser && agent-browser install"
        exit 1
    fi
    echo -e "${YELLOW}SKIP${NC}  agent-browser not installed. Install with: brew install agent-browser && agent-browser install"
    exit 0
fi

if ! curl -sS ${CURL_OPTS} --connect-timeout 3 -m 5 -o /dev/null -w "%{http_code}" "${FRONTEND_URL}" 2>/dev/null | grep -q "^200$"; then
    if [ "$E2E_REQUIRE_BROWSER" = "1" ]; then
        echo -e "${RED}FAIL${NC}  Frontend not reachable on ${FRONTEND_URL}. Start it first."
        exit 1
    fi
    echo -e "${YELLOW}SKIP${NC}  Frontend not reachable on ${FRONTEND_URL}. Start it first."
    exit 0
fi

if ! curl -sS ${CURL_OPTS} --connect-timeout 3 -m 5 -o /dev/null -w "%{http_code}" "${API_BASE}/api/settings" 2>/dev/null | grep -q "^200$"; then
    if [ "$E2E_REQUIRE_BROWSER" = "1" ]; then
        echo -e "${RED}FAIL${NC}  Backend not reachable on ${API_BASE}. Start it first."
        exit 1
    fi
    echo -e "${YELLOW}SKIP${NC}  Backend not reachable on ${API_BASE}. Start it first."
    exit 0
fi

mkdir -p "$SCREENSHOT_DIR"

# --- OS-name capture and restore guards (→2685) ------------------------------

# Capture the user's current OS name before Journey 5 mutates it.
# A backend hiccup at capture time must not poison the restore value, so an
# empty read is retried once before giving up. If both attempts come back
# empty, the restore steps are skipped so an empty name is never written.
capture_original_os_name() {
    local attempt
    for attempt in 1 2; do
        ORIGINAL_OS_NAME=$(curl -sS ${CURL_OPTS} --connect-timeout 3 -m 5 "${API_BASE}/api/settings" 2>/dev/null \
            | python3 -c "import sys,json; print(json.load(sys.stdin).get('os_name',''))" 2>/dev/null)
        if [ -n "$ORIGINAL_OS_NAME" ]; then
            if [ "$ORIGINAL_OS_NAME" = "e2e-browser-os" ]; then
                echo -e "  ${YELLOW}WARN${NC}  captured OS name is 'e2e-browser-os': this is the e2e test value, not the user's real name; a previous run leaked it into settings. Skipping restore so the test value is not re-planted as the original." >&2
                ORIGINAL_OS_NAME=""
                OS_NAME_CAPTURE_FAILED=1
                return 1
            fi
            return 0
        fi
        [ "$attempt" = "1" ] && sleep 1
    done
    OS_NAME_CAPTURE_FAILED=1
    echo -e "  ${YELLOW}WARN${NC}  could not read the current OS name from the API (2 attempts); the restore steps will be SKIPPED so an empty name is never written" >&2
    return 1
}

# Restore the OS name captured before Journey 5. Never writes an empty value:
# an empty ORIGINAL_OS_NAME means the capture failed (backend hiccup) or
# Journey 5 never ran, and PATCHing "" would wipe the user's real OS name.
restore_original_os_name() {
    if [ "${_OS_NAME_RESTORE_DONE:-0}" = "1" ]; then
        return 0
    fi
    if [ -z "${ORIGINAL_OS_NAME:-}" ]; then
        if [ "${OS_NAME_CAPTURE_FAILED:-0}" = "1" ]; then
            echo -e "  ${YELLOW}WARN${NC}  OS name restore SKIPPED: the original value was never captured. If Settings now shows 'e2e-browser-os', set your OS name back by hand in Settings > Preferences." >&2
        fi
        return 0
    fi
    local body
    body=$(python3 -c "import json,sys; print(json.dumps({'os_name': sys.argv[1]}))" "$ORIGINAL_OS_NAME")
    curl -sS ${CURL_OPTS} --connect-timeout 3 -m 5 \
        -X PATCH "${API_BASE}/api/settings" \
        -H 'content-type: application/json' \
        -d "$body" > /dev/null 2>&1 || true
    local restored
    restored=$(curl -sS ${CURL_OPTS} --connect-timeout 3 -m 5 "${API_BASE}/api/settings" 2>/dev/null \
        | python3 -c "import sys,json; d=sys.stdin.read(); print(json.loads(d).get('os_name','') if d.strip() else '')" 2>/dev/null || true)
    if [ "$restored" = "$ORIGINAL_OS_NAME" ]; then
        _OS_NAME_RESTORE_DONE=1
    else
        echo -e "  ${RED:-}WARN${NC}  OS name restore MISMATCH: API now shows '${restored}', expected '${ORIGINAL_OS_NAME}'. If you see the wrong name in Settings, update it manually." >&2
    fi
}

# Clean up browser session on exit so we do not leave a headless Chrome running.
# Also restores the OS name if Journey 5 captured one. This runs even on
# SIGINT/SIGTERM, preventing the test value from leaking into real user settings.
_browser_cleanup() {
    # →2688: close only the e2e-torios session, not every browser session on
    # the machine; closing --all would yank sessions out from under other work.
    agent-browser close 2>/dev/null || true
    rm -f "${_AB_TIMEOUT_FLAG:-}" 2>/dev/null || true
    # Restores ORIGINAL_OS_NAME through the guarded helper, which refuses to
    # write an empty value if the capture failed (→2685).
    restore_original_os_name
}
trap _browser_cleanup EXIT INT TERM HUP

header "Browser e2e tests (agent-browser)"

# Helper: run an agent-browser command with an optional timeout and capture output.
# Preserves agent-browser's exit status (124 on timeout).
# →2739c: _AB_STALE_DAEMON is set once, right after the pre-run kill step,
# by a pgrep check. The "ignored: daemon already running" warning that
# agent-browser prints is benign once our own daemon is running; we no longer
# treat it as an error.
E2E_AB_TIMEOUT="${E2E_AB_TIMEOUT:-60}"
ab() {
    local _ab_out _ab_rc=0
    if [ "$_AB_STALE_DAEMON" = "1" ] || [ -s "${_AB_TIMEOUT_FLAG:-}" ]; then
        return 1
    fi
    _ab_out=$(perl - "$E2E_AB_TIMEOUT" agent-browser "$@" 2>&1 <<'PERL_EOF'
use POSIX ":sys_wait_h";
my $secs = shift @ARGV;
my $pid = fork();
die "fork: $!" unless defined $pid;
if ($pid == 0) {
    setpgrp(0, 0);
    exec { $ARGV[0] } @ARGV or die "exec: $!";
}
local $SIG{ALRM} = sub {
    kill "KILL", -$pid;
    waitpid($pid, 0);
    exit 124;
};
alarm $secs;
waitpid($pid, 0);
alarm 0;
exit($? >> 8);
PERL_EOF
    ) || _ab_rc=$?
    if [ "$_ab_rc" -eq 124 ] && [ -n "${_AB_TIMEOUT_FLAG:-}" ]; then
        echo "1" > "$_AB_TIMEOUT_FLAG" 2>/dev/null || true
        echo "agent-browser timed out after ${E2E_AB_TIMEOUT}s" >&2
    fi
    echo "$_ab_out"
    return "$_ab_rc"
}

# Guard: if a stale daemon or helper timeout was detected, emit one SKIP line
# per journey and return 1 so the caller can skip the journey body entirely (→2739b).
# Returns 0 (run the journey) when healthy.
_ab_journey_guard() {
    if [ "$_AB_STALE_DAEMON" = "1" ]; then
        phase_skip "$1: stale agent-browser daemon, previous close did not kill it"
        return 1
    fi
    if [ -s "${_AB_TIMEOUT_FLAG:-}" ]; then
        phase_skip "$1: agent-browser helper timed out"
        return 1
    fi
    return 0
}

# Helper: get text content from a snapshot, grep for a pattern.
# Usage: snapshot_contains "pattern"
snapshot_contains() {
    local pattern="$1"
    local snap
    snap=$(ab snapshot 2>&1)
    if echo "$snap" | grep -qi "$pattern"; then
        return 0
    else
        return 1
    fi
}

# Helper: wait until page content matches pattern, retrying up to timeout_secs.
# Skips snapshots showing the app boot screen ("Loading yourOS...").
# Usage: wait_for_content "pattern" [timeout_secs] [grep_flags]
# Returns 0 if matched; 1 if timed out. Sets WAIT_CONTENT_SNAP.
wait_for_content() {
    local pattern="$1"
    local timeout="${2:-15}"
    local grep_flags="${3:--qiE}"
    local deadline=$(($(date +%s) + timeout))
    WAIT_CONTENT_SNAP=""
    # Fast-path: stale daemon means no browser is reachable (→2739b).
    if [ "$_AB_STALE_DAEMON" = "1" ]; then
        return 1
    fi
    while true; do
        local _snap_rc=0
        WAIT_CONTENT_SNAP=$(ab snapshot 2>&1) || _snap_rc=$?
        if [ "$_snap_rc" -eq 124 ]; then
            return 1
        fi
        # Treat the boot screen as not-ready; keep retrying
        if ! echo "$WAIT_CONTENT_SNAP" | grep -qE "^Loading( yourOS)?\.\.\.$"; then
            # shellcheck disable=SC2086
            if echo "$WAIT_CONTENT_SNAP" | grep $grep_flags "$pattern"; then
                return 0
            fi
        fi
        [ "$(date +%s)" -ge "$deadline" ] && return 1
        ab wait 1000 > /dev/null 2>&1
    done
}

# Guard (→2685): the onboarding wizard must not be covering the app.
# In a cold e2e browser session the first-load settings fetch can time out
# (HYDRATION_SETTINGS_TIMEOUT_MS in app/src/stores/app.ts); the store then
# falls back to localStorage, which says onboarded=false in a fresh profile,
# and App.tsx mounts the OnboardingWizard over every route even though the
# backend says onboarded=true. One reload gives hydration a second chance.
# The healthy path costs a single DOM query.
# Usage: ensure_no_onboarding_wizard "Journey 3"
# Returns 0 when the app is usable. On failure it records a phase_fail that
# names the real reason and returns 1 so the caller skips its click steps.
ensure_no_onboarding_wizard() {
    local label="$1"
    local wizard onboarded
    wizard=$(ab eval "!!document.querySelector('[data-testid=\"onboarding-wizard\"]')" 2>&1)
    if ! echo "$wizard" | grep -q "true"; then
        return 0
    fi
    onboarded=$(curl -sS ${CURL_OPTS} --connect-timeout 3 -m 5 "${API_BASE}/api/settings" 2>/dev/null \
        | python3 -c "import sys,json; print(str(json.load(sys.stdin).get('onboarded','')).lower())" 2>/dev/null)
    if [ "$onboarded" != "true" ]; then
        ab screenshot "$SCREENSHOT_DIR/onboarding-wizard-blocking.png" > /dev/null 2>&1
        phase_fail "$label: onboarding wizard is covering the app and the server also says onboarded='${onboarded}', this machine has not finished onboarding"
        return 1
    fi
    echo -e "  ${YELLOW}WARN${NC}  $label: onboarding wizard is covering the app but the server says onboarded=true; reloading once (cold-session settings hydration race)"
    ab eval "location.reload()" > /dev/null 2>&1
    # Give the reloaded page the full hydration window (the 5s settings-fetch
    # timeout) plus render margin before re-checking, so a still-hydrating
    # page cannot pass as healthy and then flip to the wizard mid-journey.
    ab wait 7000 > /dev/null 2>&1
    wizard=$(ab eval "!!document.querySelector('[data-testid=\"onboarding-wizard\"]')" 2>&1)
    if ! echo "$wizard" | grep -q "true"; then
        return 0
    fi
    ab screenshot "$SCREENSHOT_DIR/onboarding-wizard-blocking.png" > /dev/null 2>&1
    phase_fail "$label: onboarding wizard is covering the app; settings hydration failed in the browser even after a reload (server says onboarded=true)"
    return 1
}

# =============================================================================
# Journey 1: Dashboard loads with real data
# =============================================================================

header "Journey 1: Dashboard loads with real data"
if _ab_journey_guard "Journey 1"; then

ab open "$FRONTEND_URL" > /dev/null 2>&1
# ->2739c: allow 20s on first load: a cold helper + browser takes longer than
# the default 15s. Same criteria; wider window only for this first open().
if wait_for_content "open|tasks|focus|agents|Home" 20; then
    phase_pass "dashboard shows real content (not blank)"
else
    phase_fail "dashboard appears blank or stuck on loading"
fi
snap="$WAIT_CONTENT_SNAP"

# Take an annotated screenshot
ab screenshot "$SCREENSHOT_DIR/dashboard.png" --annotate > /dev/null 2>&1
if [ -f "$SCREENSHOT_DIR/dashboard.png" ]; then
    phase_pass "dashboard screenshot saved"
else
    phase_fail "dashboard screenshot not created"
fi

# Verify it does NOT show just the boot screen ("Loading..." or "Loading yourOS...")
if echo "$snap" | grep -qE "^Loading( yourOS)?\.\.\.$"; then
    phase_fail "dashboard stuck on Loading..."
else
    phase_pass "dashboard is not stuck on Loading"
fi

fi # Journey 1 stale-daemon guard

# =============================================================================
# Journey 2: Sidebar navigation works
# =============================================================================

header "Journey 2: Sidebar navigation"
if _ab_journey_guard "Journey 2"; then

# The sidebar has NavLinks. We test Tasks, Agents, and Ideas pages.
# We use snapshot -i to find interactive elements, then click by link text.

# --- Navigate to Tasks ---
ab open "${FRONTEND_URL}/tasks" > /dev/null 2>&1
if wait_for_content "What needs to be done|New task title|New Task"; then
    phase_pass "Tasks page renders content"
else
    phase_fail "Tasks page appears blank"
fi
ab screenshot "$SCREENSHOT_DIR/tasks.png" > /dev/null 2>&1

# --- Navigate to Agents ---
ab open "${FRONTEND_URL}/agents" > /dev/null 2>&1
if wait_for_content "agent|spawn|fleet|template"; then
    phase_pass "Agents page renders content"
else
    phase_fail "Agents page appears blank"
fi
ab screenshot "$SCREENSHOT_DIR/agents.png" > /dev/null 2>&1

# --- Navigate to Specs ---
ab open "${FRONTEND_URL}/specs" > /dev/null 2>&1
if wait_for_content "spec|Specs|Create|document"; then
    phase_pass "Specs page renders content"
else
    phase_fail "Specs page appears blank"
fi
ab screenshot "$SCREENSHOT_DIR/specs.png" > /dev/null 2>&1

# --- Navigate to Settings ---
ab open "${FRONTEND_URL}/settings" > /dev/null 2>&1
if wait_for_content "connect|Google|Slack|AI Provider|Connections|Preferences"; then
    phase_pass "Settings page renders content"
else
    phase_fail "Settings page appears blank"
fi
ab screenshot "$SCREENSHOT_DIR/settings.png" > /dev/null 2>&1

fi # Journey 2 stale-daemon guard

# =============================================================================
# Journey 3: Create a task via UI
# =============================================================================

header "Journey 3: Create task via UI"
if _ab_journey_guard "Journey 3"; then

ab open "${FRONTEND_URL}/tasks" > /dev/null 2>&1
# Wait until the Tasks page input is present before interacting
wait_for_content "What needs to be done|Open|Closed|tasks" > /dev/null 2>&1 || ab wait 2000 > /dev/null 2>&1

if [ -s "${_AB_TIMEOUT_FLAG:-}" ]; then
    phase_fail "Journey 3: agent-browser helper timed out"
elif ensure_no_onboarding_wizard "Journey 3"; then
    # The Tasks page has an input with placeholder "What needs to be done?"
    # and a round blue add button next to it.
    # The app refuses titles starting with "e2e-" (they look like leftovers), and
    # drops trailing numbers, so use a plain title that ends in a letter.
    TASK_TITLE="Browser check $(date +%s)x"

    # Set the input value via native setter (triggers React onChange) then click the add button.
    # ab find+fill does not reliably fire React's synthetic onChange in headless Chrome,
    # so we use the nativeInputValueSetter pattern and click the submit button directly.
    # Wrap every ab eval block in an IIFE (() => { ... })() so consecutive eval calls
    # on the same page never collide on top-level const/let declarations.
    _j3_set_out=$(ab eval "(() => {
      const inp = document.querySelector('[data-testid=\"quick-add-task-input\"], input[placeholder=\"What needs to be done?\"]');
      if (!inp) return 'missing-input';
      const s = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
      s.call(inp, '${TASK_TITLE}');
      inp.dispatchEvent(new Event('input', {bubbles: true}));
      return 'set';
    })()" 2>&1) || true
    if ! echo "$_j3_set_out" | grep -q "set"; then
        echo -e "  ${YELLOW}WARN${NC}  Journey 3 input eval unexpected output: ${_j3_set_out}" >&2
    fi
    ab wait 400 > /dev/null 2>&1
    _j3_click_out=$(ab eval "(() => {
      const inp = document.querySelector('[data-testid=\"quick-add-task-input\"], input[placeholder=\"What needs to be done?\"]');
      const btn = document.querySelector('[data-testid=\"quick-add-task-submit\"]') || (inp && inp.parentElement && inp.parentElement.nextElementSibling);
      if (!btn) return 'missing-btn';
      btn.click();
      return 'clicked';
    })()" 2>&1) || true
    if ! echo "$_j3_click_out" | grep -q "clicked"; then
        echo -e "  ${YELLOW}WARN${NC}  Journey 3 submit eval unexpected output: ${_j3_click_out}" >&2
    fi
    # Ask the server, not the page: the typed text is still in the input box
    # when saving fails, so looking for it on screen always "found" the task.
    # Saved titles get a capital first letter, so compare without case.
    created_task_id=""
    _task_deadline=$(($(date +%s) + 15))
    while [ -z "$created_task_id" ] && [ "$(date +%s)" -lt "$_task_deadline" ]; do
        created_task_id=$(curl -sS ${CURL_OPTS} --connect-timeout 3 -m 5 "${API_BASE}/api/tasks?include_test_data=true" 2>/dev/null | python3 -c "
import sys, json
for t in json.load(sys.stdin).get('tasks', []):
    if '${TASK_TITLE}'.lower() in t.get('title', '').lower():
        print(t['id'])
        break
" 2>/dev/null || true)
        [ -n "$created_task_id" ] || sleep 0.5
    done
    if [ -n "$created_task_id" ]; then
        phase_pass "task typed in the browser is saved"
    else
        phase_fail "task typed in the browser was never saved"
    fi

    ab screenshot "$SCREENSHOT_DIR/task-created.png" > /dev/null 2>&1

    if [ -n "$created_task_id" ]; then
        curl -sS ${CURL_OPTS} -X DELETE "${API_BASE}/api/tasks/${created_task_id}" > /dev/null 2>&1
    fi
else
    phase_skip "Journey 3 skipped: onboarding wizard is covering the app"
fi

fi # Journey 3 stale/timeout guard

# =============================================================================
# Journey 4: Chat panel works
# =============================================================================

header "Journey 4: Chat panel"
if _ab_journey_guard "Journey 4"; then

ab open "${FRONTEND_URL}" > /dev/null 2>&1
# Wait until the home page renders real content before checking DOM
wait_for_content "open|tasks|focus|agents|Home" > /dev/null 2>&1 || ab wait 2000 > /dev/null 2>&1

if [ -s "${_AB_TIMEOUT_FLAG:-}" ]; then
    phase_fail "Journey 4: agent-browser helper timed out"
elif ensure_no_onboarding_wizard "Journey 4"; then
    # The chat toggle button in the TopBar has data-testid="topbar-toggle-chat-btn"
    # (title="Open Chat...") when closed, while lazy-loaded ChatPanel renders
    # button[aria-label="Close chat"] once Suspense finishes mounting when open.
    # Poll up to 20s so a cold lazy ChatPanel chunk has time to mount under load.
    chat_btn_check="false"
    _chat_deadline=$(($(date +%s) + 20))
    while true; do
        _eval_rc=0
        chat_btn_check=$(ab eval "!!document.querySelector('[data-testid=\"topbar-toggle-chat-btn\"], button[title*=\"Chat\"], button[aria-label=\"Close chat\"]')" 2>&1) || _eval_rc=$?
        [ "$_eval_rc" -eq 124 ] && break
        echo "$chat_btn_check" | grep -q "true" && break
        [ "$(date +%s)" -ge "$_chat_deadline" ] && break
        ab wait 500 > /dev/null 2>&1
    done
    unset _chat_deadline
    if echo "$chat_btn_check" | grep -q "true"; then
        phase_pass "chat toggle button found in TopBar"

        # If chat started open, close it first so clicking open exercises the toggle cleanly.
        ab eval "(() => {
          const closeFirst = document.querySelector('button[aria-label=\"Close chat\"]');
          if (closeFirst && !document.querySelector('[data-testid=\"topbar-toggle-chat-btn\"]')) {
            closeFirst.click();
          }
        })()" > /dev/null 2>&1
        ab wait 500 > /dev/null 2>&1

        ab eval "(() => {
          const openBtn = document.querySelector('[data-testid=\"topbar-toggle-chat-btn\"], button[title*=\"Open Chat\"]');
          if (openBtn) openBtn.click();
        })()" > /dev/null 2>&1
        ab wait 2000 > /dev/null 2>&1

        chat_dom=$(ab eval "(() => {
          const panel = document.querySelector('[data-tour=\"chat\"]');
          const textarea = document.querySelector('textarea');
          const chatTabs = document.querySelector('.chat-tabs, [class*=\"chat\"]');
          return (panel || textarea || chatTabs) ? 'found' : 'missing';
        })()" 2>&1)
        if echo "$chat_dom" | grep -q "found"; then
            phase_pass "chat panel DOM elements present after toggle"
        else
            phase_fail "chat panel did not open after clicking the chat button"
        fi

        ab screenshot "$SCREENSHOT_DIR/chat-open.png" > /dev/null 2>&1

        # Close the chat panel
        ab eval "(() => {
          const closeBtn = document.querySelector('button[aria-label=\"Close chat\"], [data-testid=\"topbar-toggle-chat-btn\"], button[title*=\"Chat\"]');
          if (closeBtn) closeBtn.click();
        })()" > /dev/null 2>&1
        ab wait 500 > /dev/null 2>&1
    else
        phase_fail "chat toggle button not found in snapshot"
    fi
else
    phase_skip "Journey 4 skipped: onboarding wizard is covering the app"
fi

fi # Journey 4 stale/timeout guard

# =============================================================================
# Journey 5: Settings round trip
# =============================================================================

header "Journey 5: Settings round trip"
if _ab_journey_guard "Journey 5"; then

# Save the original OS name via API. The capture retries once on an empty
# read so a backend hiccup cannot poison the restore value (→2685).
capture_original_os_name

ab open "${FRONTEND_URL}/settings" > /dev/null 2>&1
wait_for_content "connect|Google|Slack|AI Provider|Connections|Preferences" > /dev/null 2>&1 || ab wait 2000 > /dev/null 2>&1

if [ -s "${_AB_TIMEOUT_FLAG:-}" ]; then
    phase_fail "Journey 5: agent-browser helper timed out"
elif ensure_no_onboarding_wizard "Journey 5"; then
    # Find the OS Identifier input and change it.
    # OS Identifier is in the Preferences tab (hidden by default, must click the tab first).
    TEST_OS_NAME="e2e-browser-os"

    # Assert the Preferences tab is actually on screen before clicking (→2685).
    # If it is missing this is not a usable Settings page; fail with what IS
    # on screen instead of silently doing nothing and blaming persistence.
    prefs_tab=$(ab eval "Boolean(document.querySelector('button[data-section=\"general\"]') || Array.from(document.querySelectorAll('button')).find(b => b.textContent?.trim() === 'Preferences'))" 2>&1)
    if ! echo "$prefs_tab" | grep -q "true"; then
        body_excerpt=$(ab eval "document.body.innerText.slice(0, 100)" 2>&1)
        phase_fail "Settings page shows no Preferences tab; on screen: ${body_excerpt}"
    else
        # Step 1: Click the General / Preferences section to make the OS Identifier input visible.
        ab eval "(() => {
          const btn = document.querySelector('button[data-section=\"general\"]') || Array.from(document.querySelectorAll('button')).find(b => b.textContent?.trim() === 'Preferences');
          if (btn) btn.click();
        })()" > /dev/null 2>&1
        ab wait 1000 > /dev/null 2>&1

        # →2777 diagnostics (off by default): record every /settings request the
        # page makes from here on, so a failing run shows what each save carried.
        if [ "${E2E_SPY:-0}" = "1" ]; then
            ab eval "(() => {
              window.__spy = [];
              if (!window.__spyInstalled) {
                window.__spyInstalled = true;
                const of = window.fetch;
                window.fetch = function(u, o) {
                  let entry = null;
                  try {
                    if (String(u).includes('/settings')) {
                      entry = { t: Date.now(), m: (o && o.method) || 'GET', b: (o && o.body) ? String(o.body) : null };
                      window.__spy.push(entry);
                    }
                  } catch (e) {}
                  const p = of.apply(this, arguments);
                  if (entry) {
                    p.then(
                      (r) => { entry.s = r.status; entry.dt = Date.now() - entry.t; },
                      (err) => { entry.err = String(err); entry.dt = Date.now() - entry.t; }
                    );
                  }
                  return p;
                };
              }
            })()" > /dev/null 2>&1
        fi

        # Step 2: Set the input value via native setter and fire 'input' event.
        # This triggers React's onChange (setOsName) in the same React batch.
        # We do NOT fire blur here: React 18 batches setState calls inside a synthetic
        # event, so osName state is not committed until after the event handler returns.
        # Firing blur in the same eval means handleOsNameBlur reads the OLD osName.
        ab eval "(() => {
          const inp = document.querySelector('#os-identifier-input') || Array.from(document.querySelectorAll('input[type=text]')).find(i => {
            const label = i.closest('div.mb-5')?.querySelector('label');
            return label && label.textContent.includes('OS Identifier');
          });
          if (inp) {
            inp.focus();
            const s = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
            s.call(inp, '${TEST_OS_NAME}');
            inp.dispatchEvent(new Event('input', {bubbles: true}));
          }
        })()" > /dev/null 2>&1

        # Step 3: Wait for React to commit the state update, then trigger save via Enter.
        # onKeyDown -> handleOsNameBlur -> api.patch('/settings', { os_name: osName })
        # At this point osName state holds TEST_OS_NAME so the PATCH sends the right value.
        ab wait 600 > /dev/null 2>&1
        ab press Enter > /dev/null 2>&1
        ab wait 1000 > /dev/null 2>&1

        # Verify the change persisted by reading from the API. The save may
        # retry once or twice on a dropped connection (→2777), so poll up to
        # 10s for the value to land instead of reading exactly once. The
        # contract under test is "the rename eventually persists", and a
        # single early read marked healthy retries as failures.
        settings_after=""
        # 15s covers the full retry envelope: two 5s hung attempts plus
        # delays plus one clean save.
        _persist_deadline=$(($(date +%s) + 15))
        while true; do
            settings_after=$(curl -sS ${CURL_OPTS} --connect-timeout 3 -m 5 "${API_BASE}/api/settings" 2>/dev/null | python3 -c "import sys,json; print(json.load(sys.stdin).get('os_name',''))" 2>/dev/null)
            [ "$settings_after" = "$TEST_OS_NAME" ] && break
            [ "$(date +%s)" -ge "$_persist_deadline" ] && break
            sleep 0.5
        done
        unset _persist_deadline
        if [ "$settings_after" = "$TEST_OS_NAME" ]; then
            phase_pass "OS name changed via browser UI"
        else
            phase_fail "OS name did not persist within 15s (got: $settings_after, expected: $TEST_OS_NAME)"
        fi

        # →2777 diagnostics dump (only with E2E_SPY=1): what the page actually
        # sent, what the input holds now, and where focus is.
        if [ "${E2E_SPY:-0}" = "1" ]; then
            echo "SPY-INPUT: $(ab eval "(document.querySelector('#os-identifier-input') || Array.from(document.querySelectorAll('input[type=text]')).find(i => i.closest('div.mb-5')?.querySelector('label')?.textContent?.includes('OS Identifier')) || {}).value" 2>&1 | tail -1)"
            echo "SPY-FOCUS: $(ab eval "document.activeElement ? document.activeElement.tagName : 'none'" 2>&1 | tail -1)"
            echo "SPY-REQS: $(ab eval 'JSON.stringify(window.__spy)' 2>&1 | tail -1)"
        fi

        # Restore the original name through the guarded helper: it never
        # writes an empty value (→2685).
        restore_original_os_name
        if [ -n "${ORIGINAL_OS_NAME:-}" ]; then
            # Verify restoration
            settings_restored=$(curl -sS ${CURL_OPTS} "${API_BASE}/api/settings" 2>/dev/null | python3 -c "import sys,json; print(json.load(sys.stdin).get('os_name',''))" 2>/dev/null)
            if [ "$settings_restored" = "$ORIGINAL_OS_NAME" ]; then
                phase_pass "OS name restored to original"
            else
                phase_fail "OS name restoration failed (got: $settings_restored)"
            fi
        else
            phase_skip "OS name restore skipped: original capture was empty, never writing an empty OS name"
        fi
    fi
else
    phase_skip "Journey 5 skipped: onboarding wizard is covering the app"
fi

ab screenshot "$SCREENSHOT_DIR/settings-roundtrip.png" > /dev/null 2>&1

fi # Journey 5 stale/timeout guard

# =============================================================================
# Summary
# =============================================================================

header "Browser test summary"
echo -e "  ${GREEN}PASS${NC} $PASS"
echo -e "  ${RED}FAIL${NC} $FAIL"
echo -e "  ${YELLOW}SKIP${NC} $SKIP"
echo ""

# Export counts so the caller (e2e_smoke.sh) can add them to its totals
export BROWSER_PASS=$PASS
export BROWSER_FAIL=$FAIL
export BROWSER_SKIP=$SKIP

if [ "$FAIL" -eq 0 ]; then
    exit 0
else
    exit 1
fi
