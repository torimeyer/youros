#!/bin/bash
# Regression test for →3124: agent-finish watcher pile-up (962 copies, load 537).
#
# Proves, in a private sandbox (own lock, PID, state files, fake backend):
#   1. 5 simultaneous launches (from main + worktree-style paths): exactly 1 survives.
#   2. After the periodic purge window, still exactly 1, the lock is still held,
#      and a late extra launch does not add a copy.
#   3. A plain TERM to the survivor exits it within a few seconds (lock released).
#   4. A plain INT exits it too.
#   5. After the survivor exits, a new launch takes over (lock not stale).
#   6. The hard lifetime cap ends a copy even when an agent row stays "running".
#
# Never touches the live watcher: every process is matched by the sandbox path.
# Run: bash .claude/hooks/tests/test_3124_watcher_pileup.sh   (about 40s)

set -u

REPO_ROOT="$(cd "$(dirname "$0")/../../.." && pwd)"
SRC="$REPO_ROOT/.claude/hooks/lib/agent-completion-watcher.sh"
SCRATCH="$(mktemp -d -t watcher-3124.XXXXXX)"
SERVER_PID=""
FAILED=0

# Two copies of the script at different paths, like a main checkout and a worktree.
MAIN_COPY="$SCRATCH/main/.claude/hooks/lib/agent-completion-watcher.sh"
WT_COPY="$SCRATCH/wt/.claude/worktrees/agent-x/.claude/hooks/lib/agent-completion-watcher.sh"
mkdir -p "$(dirname "$MAIN_COPY")" "$(dirname "$WT_COPY")"
cp "$SRC" "$MAIN_COPY"; cp "$SRC" "$WT_COPY"

LOCK="$SCRATCH/w.lock"; PIDF="$SCRATCH/w.pid"
ANNC="$SCRATCH/annc.jsonl"; STATE="$SCRATCH/state.json"

# Only ever touch processes whose command line contains the sandbox path.
sandbox_pids() { pgrep -f "$SCRATCH" 2>/dev/null | grep -v "^$$\$" || true; }
cleanup() {
    [ -n "$SERVER_PID" ] && kill -9 "$SERVER_PID" 2>/dev/null || true
    for p in $(sandbox_pids); do kill -9 "$p" 2>/dev/null || true; done
    rm -rf "$SCRATCH"
}
trap cleanup EXIT INT TERM

fail() { echo "FAIL: $1"; FAILED=1; }
pass() { echo "  pass: $1"; }

# Count bash loop copies (not lockf wrappers) running a sandbox copy.
loop_pids() {
    ps -axo pid=,command= | awk -v s="$SCRATCH" \
        '$2=="bash" && index($0,s) && index($0,"agent-completion-watcher.sh"){print $1}'
}
loop_count() { loop_pids | wc -l | tr -d ' '; }
lockf_count() {
    ps -axo pid=,command= | awk -v s="$SCRATCH" \
        '$2 ~ /lockf$/ && index($0,s){n++} END{print n+0}'
}
# 0 when the lock file is held by someone, 1 when free.
lock_held() {
    python3 - "$LOCK" <<'PY'
import sys, fcntl, os
fd = os.open(sys.argv[1], os.O_CREAT | os.O_RDWR, 0o644)
try:
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    sys.exit(1)
except OSError:
    sys.exit(0)
PY
}

# Fake backend: one agent row stuck "running" forever (stale row).
PORT=$((30000 + RANDOM % 10000))
python3 - "$PORT" <<'PY' &
import sys, http.server, signal
signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200); self.send_header("Content-Type", "application/json"); self.end_headers()
        self.wfile.write(b'{"agents":[{"name":"stale-agent","source":"claude-code","status":"running"}]}')
    def log_message(self, *a, **k): return
http.server.HTTPServer(("127.0.0.1", int(sys.argv[1])), H).serve_forever()
PY
SERVER_PID=$!
sleep 0.5

launch() {   # $1 = script path, $2 = optional max lifetime
    YOUROS_BACKEND_URL="http://127.0.0.1:$PORT" \
    YOUROS_COMPLETION_ANNC="$ANNC" YOUROS_COMPLETION_STATE="$STATE" \
    YOUROS_COMPLETION_PID="$PIDF" YOUROS_COMPLETION_LOCK="$LOCK" \
    YOUROS_COMPLETION_WATCHER_INTERVAL="1" \
    YOUROS_COMPLETION_WATCHER_MAX_LIFETIME="${2:-3600}" \
        bash "$1" </dev/null >/dev/null 2>&1 &
}
wait_gone() {   # $1 pid, $2 seconds
    for _ in $(seq 1 $(( $2 * 10 ))); do
        kill -0 "$1" 2>/dev/null || return 0
        sleep 0.1
    done
    return 1
}

# ── Test 1: 5 simultaneous launches, mixed paths → exactly 1 loop ─────────────
for i in 1 2 3; do launch "$MAIN_COPY"; done
for i in 1 2;   do launch "$WT_COPY";   done
sleep 4
N=$(loop_count)
[ "$N" -eq 1 ] && pass "T1: exactly 1 copy after 5 simultaneous launches" \
                || fail "T1: expected 1 copy, got $N"

# ── Test 2: survive the purge window; lock still held; late launch adds none ──
sleep 14      # > 12 polls at 1s, covers any periodic purge
launch "$WT_COPY"; sleep 3
N=$(loop_count); L=$(lockf_count)
[ "$N" -eq 1 ] && pass "T2a: still exactly 1 copy after purge window and a late launch" \
                || fail "T2a: expected 1 copy, got $N"
if lock_held; then pass "T2b: lock still held by the survivor"
else fail "T2b: lock was released while a copy is alive (lockf wrappers alive: $L)"; fi

# ── Test 3: plain TERM exits within 4s and frees the lock ─────────────────────
SURV=$(loop_pids | head -1)
if [ -z "$SURV" ]; then fail "T3: no survivor to signal"; else
    kill "$SURV" 2>/dev/null
    if wait_gone "$SURV" 4; then pass "T3a: plain TERM exited the survivor"
    else fail "T3a: survivor ignored plain TERM"; kill -9 "$SURV" 2>/dev/null; fi
    sleep 1
    if lock_held; then fail "T3b: lock still held after survivor exited"; else pass "T3b: lock released"; fi
fi
for p in $(sandbox_pids); do kill -9 "$p" 2>/dev/null; done; sleep 0.5

# ── Test 4: new launch takes over after the survivor is gone ──────────────────
launch "$MAIN_COPY"; sleep 3
N=$(loop_count)
[ "$N" -eq 1 ] && pass "T4: new launch took over (1 copy)" || fail "T4: expected 1 copy, got $N"

# ── Test 5: plain INT exits too ───────────────────────────────────────────────
SURV=$(loop_pids | head -1)
if [ -n "$SURV" ]; then
    kill -INT "$SURV" 2>/dev/null
    # Background jobs in a non-interactive shell start with SIGINT ignored, so
    # real INT delivery must still exit: the script has to reset it itself.
    wait_gone "$SURV" 4 && pass "T5: plain INT exited the survivor" \
                        || { fail "T5: survivor ignored INT"; kill -9 "$SURV" 2>/dev/null; }
else fail "T5: no survivor"; fi
for p in $(sandbox_pids); do kill -9 "$p" 2>/dev/null; done; sleep 0.5

# ── Test 6: lifetime cap ends a copy although an agent row stays "running" ────
launch "$MAIN_COPY" 3; sleep 1
SURV=$(loop_pids | head -1)
if [ -z "$SURV" ]; then fail "T6: copy did not start"; else
    wait_gone "$SURV" 8 && pass "T6: lifetime cap ended the copy (stale running row)" \
                        || { fail "T6: copy outlived MAX_LIFETIME=3"; kill -9 "$SURV" 2>/dev/null; }
fi

if [ "$FAILED" -eq 0 ]; then echo "PASS"; exit 0; else echo "FAILED"; exit 1; fi
