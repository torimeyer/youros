#!/bin/bash
# Background daemon: polls /api/agents every POLL_INTERVAL seconds.
# On any user-spawned claude-code agent transitioning from running → terminal,
# appends a JSON row to the announcements file so the parent session learns
# about the completion mid-turn (not only on the next UserPromptSubmit).
#
# Launched by session-start.sh (SessionStart hook) for reliability, with
# agent-completion-drain.sh (PreToolUse hook) as a lazy fallback if the
# daemon dies mid-session. Do not start this script directly unless testing.
#
# Env overrides:
#   YOUROS_BACKEND_URL                  (default https://127.0.0.1:8000)
#   YOUROS_COMPLETION_ANNC              announcements file
#   YOUROS_COMPLETION_STATE             per-run state file (known statuses)
#   YOUROS_COMPLETION_PID               PID file written on start
#   YOUROS_COMPLETION_LOCK              singleton lock file (default ~/.youros/subagents/completion-watcher.lock)
#   YOUROS_COMPLETION_WATCHER_INTERVAL  poll interval in seconds (default 5)
#   YOUROS_COMPLETION_WATCHER_MAX_LIFETIME  hard lifetime cap in seconds (default 7200)

POLL_INTERVAL="${YOUROS_COMPLETION_WATCHER_INTERVAL:-5}"
MAX_LIFETIME="${YOUROS_COMPLETION_WATCHER_MAX_LIFETIME:-7200}"
BACKEND_URL="${YOUROS_BACKEND_URL:-https://127.0.0.1:8000}"
ANNC_FILE="${YOUROS_COMPLETION_ANNC:-$HOME/.youros/subagents/pending-completion-announcements.jsonl}"
STATE_FILE="${YOUROS_COMPLETION_STATE:-$HOME/.youros/subagents/completion-watcher-state.json}"
PID_FILE="${YOUROS_COMPLETION_PID:-$HOME/.youros/subagents/completion-watcher.pid}"
LOCK_FILE="${YOUROS_COMPLETION_LOCK:-$HOME/.youros/subagents/completion-watcher.lock}"
COUNT_FILE="${YOUROS_COMPLETION_COUNT:-}"   # running-agent count written by POLL_PY each cycle
# After this many consecutive zero-running-agent polls (post SAW_RUNNING), exit.
EMPTY_THRESHOLD="${YOUROS_COMPLETION_WATCHER_EMPTY_THRESHOLD:-3}"
MAX_BACKOFF=30   # seconds; cap for exponential backoff on poll failure

# Singleton: only one watcher may run per LOCK_FILE at any time, regardless of how
# many worktrees are open. Acquire an OS-level BSD flock(2) on an inherited file
# descriptor, reset SIGINT/SIGTERM from SIG_IGN to SIG_DFL (background jobs in
# non-interactive Bash 3.2 inherit SIG_IGN and otherwise ignore `trap ... INT`),
# and exec bash directly so the loop process itself owns the lock with no wrapper.
if [ -z "${_ACW_LOCKED:-}" ]; then
    _SELF="${BASH_SOURCE[0]:-$0}"
    mkdir -p "$(dirname "$LOCK_FILE")" 2>/dev/null || true
    exec python3 - "$LOCK_FILE" "$_SELF" <<'PY'
import fcntl, os, signal, sys, time

lock_path, script_path = sys.argv[1], sys.argv[2]
fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o644)
os.set_inheritable(fd, True)
deadline = time.monotonic() + 1.0
while True:
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        break
    except OSError:
        if time.monotonic() >= deadline:
            sys.exit(0)
        time.sleep(0.05)

signal.signal(signal.SIGINT, signal.SIG_DFL)
signal.signal(signal.SIGTERM, signal.SIG_DFL)
os.environ["_ACW_LOCKED"] = "1"
os.execvp("bash", ["bash", script_path])
PY
fi

mkdir -p "$(dirname "$ANNC_FILE")" 2>/dev/null || true
mkdir -p "$(dirname "$STATE_FILE")" 2>/dev/null || true

echo $$ > "$PID_FILE" 2>/dev/null || true

START_EPOCH="$(date +%s)"
CURL_PID=""
CURL_TMP=""
SLEEP_PID=""
# Allocate a per-run temp file for the running-agent count if not injected.
if [ -z "$COUNT_FILE" ]; then
    COUNT_FILE="$(mktemp -t completion-watcher-count.XXXXXX 2>/dev/null)" || COUNT_FILE=""
fi

_cleanup() {
    [ -n "${SLEEP_PID:-}" ] && kill "${SLEEP_PID}" 2>/dev/null || true
    [ -n "${CURL_PID:-}" ] && kill "${CURL_PID}" 2>/dev/null || true
    rm -f "$PID_FILE" "${CURL_TMP:-}" "${COUNT_FILE:-}"
}
trap '_cleanup' EXIT
trap 'exit 0' INT TERM

_sleep_bounded() {
    local want="$1"
    local now rem
    now="$(date +%s)"
    rem=$((MAX_LIFETIME - (now - START_EPOCH)))
    if [ "$rem" -le 0 ]; then
        exit 0
    fi
    if [ "$want" -gt "$rem" ]; then
        want="$rem"
    fi
    sleep "$want" &
    SLEEP_PID=$!
    wait "$SLEEP_PID" 2>/dev/null || true
    SLEEP_PID=""
}

# Python snippet: compare current /api/agents response against the known-state
# file. Emit any running → terminal transitions to the announcements file.
# Updates the state file so the next poll starts from current reality.
POLL_PY='
import json, os, sys
from datetime import datetime, timezone

TERMINAL      = {"completed", "failed", "cancelled", "terminated_stale", "completed_timeout", "stopped"}
EXCLUDE_NAMES = {"ack-bot", "heartbeat-bot", "e2e-smoke"}

resp_file  = sys.argv[1]
annc_file  = sys.argv[2]
state_file = sys.argv[3]
count_file = sys.argv[4] if len(sys.argv) > 4 else ""

try:
    with open(resp_file, "r") as f:
        data = json.load(f)
except Exception:
    sys.exit(0)

# Load last-known statuses
known = {}
try:
    with open(state_file, "r") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            d = json.loads(line)
            known[d["name"]] = d["status"]
except Exception:
    pass

# Build current snapshot from poll response.
# Use ?summary=1 (no limit, all sources) so both claude-code and gemini-cli
# agents beyond slot 100 are visible. summary=1 drops heavy fields;
# completed_at/summary may be absent.
WATCHED_SOURCES = {"claude-code", "gemini-cli"}
current = {}
for a in data.get("agents", []) or []:
    if a.get("source") not in WATCHED_SOURCES:
        continue
    name = a.get("name") or ""
    if not name or name.startswith(("claude-code-", "gemini-cli-")) or name in EXCLUDE_NAMES:
        continue  # skip main-session rows and bots
    current[name] = a.get("status") or ""

# Detect running → terminal transitions
now = datetime.now(timezone.utc)
announcements = []
for name, status in current.items():
    if known.get(name) == "running" and status in TERMINAL:
        announcements.append({
            "name":         name,
            "status":       status,
            "completed_at": now.isoformat(),
            "summary":      "",
            "detected_at":  now.isoformat(),
        })

if announcements:
    os.makedirs(os.path.dirname(annc_file) or ".", exist_ok=True)
    with open(annc_file, "a") as f:
        for ann in announcements:
            f.write(json.dumps(ann) + "\n")

# Persist new full state snapshot (overwrites; no need to keep paged-out running
# agents since the no-limit query always returns the complete picture).
os.makedirs(os.path.dirname(state_file) or ".", exist_ok=True)
with open(state_file, "w") as f:
    for name, status in current.items():
        f.write(json.dumps({"name": name, "status": status}) + "\n")

# Write running-agent count so the shell can exit once all agents are terminal.
running_count = sum(1 for s in current.values() if s not in TERMINAL)
if count_file:
    try:
        with open(count_file, "w") as f:
            f.write(str(running_count) + "\n")
    except Exception:
        pass
'

POLL_COUNT=0
FAIL_COUNT=0      # consecutive failed polls; drives exponential backoff
EMPTY_POLLS=0     # consecutive polls where running-agent count == 0
SAW_RUNNING=0     # set to 1 once we observe at least one running agent

while true; do
    _sleep_bounded "$POLL_INTERVAL"
    POLL_COUNT=$((POLL_COUNT + 1))

    if [ $(( $(date +%s) - START_EPOCH )) -ge "$MAX_LIFETIME" ]; then
        exit 0
    fi

    # ── In-flight curl guard ──────────────────────────────────────────────────
    # If the previous curl is still running (backend slower than POLL_INTERVAL),
    # skip this iteration — do not queue another curl under a wedged backend.
    if [ -n "$CURL_PID" ] && kill -0 "$CURL_PID" 2>/dev/null; then
        continue
    fi

    # ── Process previous curl result ──────────────────────────────────────────
    if [ -n "$CURL_PID" ]; then
        wait "$CURL_PID" 2>/dev/null
        CURL_EXIT=$?
        if [ "$CURL_EXIT" -eq 0 ] && [ -s "${CURL_TMP:-}" ]; then
            # Successful poll: process transitions, reset failure counter.
            python3 -c "$POLL_PY" "$CURL_TMP" "$ANNC_FILE" "$STATE_FILE" "${COUNT_FILE:-}" 2>/dev/null || true
            FAIL_COUNT=0

            # ── Fix 1: Exit when all running agents reach terminal state ──────
            # Read the running-agent count written by POLL_PY.
            if [ -n "${COUNT_FILE:-}" ] && [ -f "$COUNT_FILE" ]; then
                _rc=$(tr -d '[:space:]' < "$COUNT_FILE" 2>/dev/null)
                if [ "${_rc:-1}" -eq 0 ]; then
                    EMPTY_POLLS=$((EMPTY_POLLS + 1))
                else
                    EMPTY_POLLS=0
                    SAW_RUNNING=1
                fi
                # Only exit after we've seen at least one running agent — avoids
                # exiting immediately at session start when no agents are up yet.
                if [ "$SAW_RUNNING" -eq 1 ] && [ "$EMPTY_POLLS" -ge "$EMPTY_THRESHOLD" ]; then
                    exit 0
                fi
            fi
        else
            # ── Fix 2: Exponential backoff on poll failure ────────────────────
            # Prevents tight-loop stampede when the backend is slow or down.
            # Backoff: 2^FAIL_COUNT seconds, capped at MAX_BACKOFF.
            FAIL_COUNT=$((FAIL_COUNT + 1))
            if [ "$FAIL_COUNT" -le 4 ]; then
                _backoff=$(( 1 << FAIL_COUNT ))   # 2, 4, 8, 16
            else
                _backoff="$MAX_BACKOFF"
            fi
            _sleep_bounded "$_backoff"
        fi
        rm -f "$CURL_TMP" 2>/dev/null || true
        CURL_PID=""
        CURL_TMP=""
    fi

    # ── Fire the next poll in the background ──────────────────────────────────
    # summary=1 keeps payload ~120KB even with 500+ agents; the no-limit ensures
    # newly-spawned agents beyond the old 100-row cutoff are always visible.
    CURL_TMP="$(mktemp -t completion-watcher-resp.XXXXXX 2>/dev/null)" || continue
    curl -sSk --connect-timeout 2 -m 8 \
        "${BACKEND_URL}/api/agents?summary=1" \
        -o "$CURL_TMP" 2>/dev/null &
    CURL_PID=$!
done
