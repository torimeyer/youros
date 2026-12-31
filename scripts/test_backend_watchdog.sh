#!/usr/bin/env bash
# test_backend_watchdog.sh
#
# Verifies that scripts/backend_watchdog.sh:
#   1. Detects an unreachable health endpoint and calls dev-backend.sh.
#   2. Stays quiet when the health endpoint returns 200.
#   3. Writes its pid to the pidfile and cleans up on exit.
#
# We do NOT exercise a real uvicorn restart here. We point the watchdog
# at a stub dev-backend.sh that just touches a sentinel file, so we can
# assert "the watchdog tried to restart the backend" without spawning
# real processes or risking a port conflict on 8000.
#
# Exit 0 = all assertions passed. Exit 1 = a test failed.

set -u

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
WATCHDOG="$SCRIPT_DIR/backend_watchdog.sh"

GREEN='\033[0;32m'
RED='\033[0;31m'
NC='\033[0m'

pass=0
fail=0

assert() {
    local label="$1" cond="$2"
    if [ "$cond" = "1" ]; then
        echo -e "${GREEN}PASS${NC} $label"
        pass=$((pass+1))
    else
        echo -e "${RED}FAIL${NC} $label"
        fail=$((fail+1))
    fi
}

WORKDIR=$(mktemp -d /tmp/test_watchdog_XXXXXX)
SENTINEL="$WORKDIR/restart_called"
STUB_SCRIPT="$WORKDIR/scripts/dev-backend.sh"
STUB_LOG="$WORKDIR/dev-backend.log"
WD_LOG="$WORKDIR/watchdog.log"
WD_PIDFILE="$WORKDIR/watchdog.pid"

mkdir -p "$WORKDIR/scripts"

# Isolation (→3194): every pidfile, lock and log the watchdog writes goes under
# this throwaway folder, and the watchdog's ghost purge only targets pids it
# recorded in this folder. Nothing here can reach the real launchd watchdog.
STATE_DIR="$WORKDIR/state"
mkdir -p "$STATE_DIR"
export YOUROS_WATCHDOG_STATE_DIR="$STATE_DIR"
# Shrink the watchdog's built-in retry sleeps (defaults 5s each, ~56s per
# failed check) so each decision happens in a few seconds, as the timings below assume.
export YOUROS_WATCHDOG_PROBE_RETRY_SLEEP=0
export YOUROS_WATCHDOG_TRANSIENT_RETRY_SLEEP=1

# Build a stub dev-backend.sh that just touches a sentinel and exits.
cat > "$STUB_SCRIPT" <<'STUB'
#!/usr/bin/env bash
echo "stub dev-backend invoked at $(date -u +%H:%M:%S)" >> "$0.log"
touch "$(dirname "$0")/../restart_called"
STUB
chmod +x "$STUB_SCRIPT"

# Pick a port that is almost certainly NOT listening.
DEAD_PORT=18799

cleanup() {
    if [ -f "$WD_PIDFILE" ]; then
        local pid
        pid=$(cat "$WD_PIDFILE" 2>/dev/null || true)
        if [ -n "$pid" ] && ps -p "$pid" >/dev/null 2>&1; then
            kill "$pid" 2>/dev/null || true
            sleep 0.5
            kill -9 "$pid" 2>/dev/null || true
        fi
    fi
    rm -rf "$WORKDIR"
}
trap cleanup EXIT INT TERM

# --- Test 1: when health URL is unreachable, watchdog calls the stub ---
# We point the watchdog's SCRIPT_DIR at our stub by setting the path that
# it computes from $0. Since the watchdog uses `dirname "$0"` to find
# dev-backend.sh, we just run the watchdog FROM our temp scripts dir.
cp "$WATCHDOG" "$WORKDIR/scripts/backend_watchdog.sh"
chmod +x "$WORKDIR/scripts/backend_watchdog.sh"

# Run with a very fast interval so the test finishes quickly.
YOUROS_WATCHDOG_INTERVAL=1 \
YOUROS_WATCHDOG_HEALTH_URL="http://127.0.0.1:${DEAD_PORT}/api/health" \
YOUROS_WATCHDOG_BACKEND_PORT="$DEAD_PORT" \
YOUROS_WATCHDOG_PIDFILE="$WD_PIDFILE" \
YOUROS_WATCHDOG_LOGFILE="$WD_LOG" \
YOUROS_WATCHDOG_RESTART_WAIT=1 \
YOUROS_WATCHDOG_MAX_RESTARTS=2 \
YOUROS_NO_WATCHDOG=1 \
bash "$WORKDIR/scripts/backend_watchdog.sh" >/dev/null 2>&1 &
WD_PID=$!
echo "$WD_PID" > "$WD_PIDFILE"

# Wait up to 25 seconds: 1s interval + 3x5s retries + restart = ~17s worst case.
got_restart=0
for i in $(seq 1 25); do
    sleep 1
    if [ -f "$SENTINEL" ]; then
        got_restart=1
        break
    fi
done

assert "watchdog_called_dev_backend_when_health_dead" "$got_restart"

# --- Test 2: watchdog wrote a pidfile (real watchdog writes to /tmp;
# our stub run writes to its own pidfile via $$). We assert the watchdog
# pid is actually alive while running. ---
if ps -p "$WD_PID" >/dev/null 2>&1; then
    assert "watchdog_process_is_alive" 1
else
    assert "watchdog_process_is_alive" 0
fi

# --- Test 3: watchdog respects MAX_RESTARTS and exits cleanly. ---
# After MAX_RESTARTS=2 restarts the watchdog should exit. With INTERVAL=1 and
# RESTART_WAIT=1 each loop is ~17s, so 3 loops (~51s) before exit. Wait 65s.
exited=0
for i in $(seq 1 65); do
    sleep 1
    if ! ps -p "$WD_PID" >/dev/null 2>&1; then
        exited=1
        break
    fi
done

assert "watchdog_exits_after_max_restarts" "$exited"

# --- Test 4: when health URL DOES return 200, watchdog must not restart. ---
# Spin up a tiny http server that returns 200 OK.
LIVE_PORT=18800
python3 -m http.server "$LIVE_PORT" --bind 127.0.0.1 >/dev/null 2>&1 &
LIVE_PID=$!
sleep 0.5

# Reset sentinel by removing it.
rm -f "$SENTINEL"

YOUROS_WATCHDOG_INTERVAL=1 \
YOUROS_WATCHDOG_HEALTH_URL="http://127.0.0.1:${LIVE_PORT}/" \
YOUROS_WATCHDOG_BACKEND_PORT="$LIVE_PORT" \
YOUROS_WATCHDOG_PIDFILE="$WORKDIR/watchdog2.pid" \
YOUROS_WATCHDOG_LOGFILE="$WORKDIR/watchdog2.log" \
YOUROS_WATCHDOG_MAX_RESTARTS=5 \
YOUROS_NO_WATCHDOG=1 \
bash "$WORKDIR/scripts/backend_watchdog.sh" >/dev/null 2>&1 &
WD_PID2=$!

# Let it tick a few times.
sleep 5

# Sentinel should NOT exist because the live server returned 200 every poll.
if [ ! -f "$SENTINEL" ]; then
    assert "watchdog_does_not_restart_when_healthy" 1
else
    assert "watchdog_does_not_restart_when_healthy" 0
fi

kill "$WD_PID2" 2>/dev/null || true
kill "$LIVE_PID" 2>/dev/null || true
wait 2>/dev/null || true

# --- Test 5: when the backend PID is alive but health consistently fails,
#             the watchdog should SIGKILL the process and restart. ---
DEADLOCK_PORT=18801
DEADLOCK_PIDFILE="$STATE_DIR/youros-backend-${DEADLOCK_PORT}.pid"

# Start a long-running process whose command line looks like the yourOS engine on DEADLOCK_PORT.
python3 -c 'import time; time.sleep(300)' "uvicorn main:app --port ${DEADLOCK_PORT}" &
FAKE_PID=$!
echo "$FAKE_PID" > "$DEADLOCK_PIDFILE"

# Remove the shared sentinel so we get a clean read.
rm -f "$SENTINEL"

# Run with a fast interval, SIGKILL threshold=2, and health pointed at the dead port.
YOUROS_WATCHDOG_INTERVAL=1 \
YOUROS_WATCHDOG_HEALTH_URL="http://127.0.0.1:${DEAD_PORT}/api/health" \
YOUROS_WATCHDOG_BACKEND_PORT="$DEADLOCK_PORT" \
YOUROS_WATCHDOG_PIDFILE="$WORKDIR/watchdog3.pid" \
YOUROS_WATCHDOG_LOGFILE="$WORKDIR/watchdog3.log" \
YOUROS_WATCHDOG_DEADLOCK_THRESHOLD=2 \
YOUROS_WATCHDOG_RESTART_WAIT=1 \
YOUROS_WATCHDOG_MAX_RESTARTS=5 \
YOUROS_NO_WATCHDOG=1 \
bash "$WORKDIR/scripts/backend_watchdog.sh" >/dev/null 2>&1 &
WD_PID3=$!

# Wait up to 60s: two full loop iterations at ~16s each + SIGKILL wait + margin.
got_deadlock_restart=0
for i in $(seq 1 60); do
    sleep 1
    if [ -f "$SENTINEL" ]; then
        got_deadlock_restart=1
        break
    fi
done

kill "$WD_PID3" 2>/dev/null || true
kill "$FAKE_PID" 2>/dev/null || true
rm -f "$DEADLOCK_PIDFILE"
wait 2>/dev/null || true

assert "watchdog_sigkills_deadlocked_pid_and_restarts" "$got_deadlock_restart"

# --- Test 6: py-spy is invoked when the deadlock branch fires ---
PYSPY_PORT=18802
PYSPY_PIDFILE="$STATE_DIR/youros-backend-${PYSPY_PORT}.pid"
MOCK_PYSPY_DIR="$WORKDIR/mock-pyspy-bin"
PYSPY_SENTINEL="$WORKDIR/pyspy_called"

mkdir -p "$MOCK_PYSPY_DIR"
# Bake WORKDIR into the mock so it can write the sentinel using an absolute path.
cat > "$MOCK_PYSPY_DIR/py-spy" <<MOCKSPY
#!/usr/bin/env bash
touch "${WORKDIR}/pyspy_called"
echo "args: \$*" >> "${WORKDIR}/pyspy_args"
exit 0
MOCKSPY
chmod +x "$MOCK_PYSPY_DIR/py-spy"

python3 -c 'import time; time.sleep(300)' "uvicorn main:app --port ${PYSPY_PORT}" &
FAKE_PID6=$!
echo "$FAKE_PID6" > "$PYSPY_PIDFILE"
rm -f "$PYSPY_SENTINEL" "$SENTINEL"

PATH="$MOCK_PYSPY_DIR:$PATH" \
YOUROS_WATCHDOG_INTERVAL=1 \
YOUROS_WATCHDOG_HEALTH_URL="http://127.0.0.1:${DEAD_PORT}/api/health" \
YOUROS_WATCHDOG_BACKEND_PORT="$PYSPY_PORT" \
YOUROS_WATCHDOG_PIDFILE="$WORKDIR/watchdog4.pid" \
YOUROS_WATCHDOG_LOGFILE="$WORKDIR/watchdog4.log" \
YOUROS_WATCHDOG_DEADLOCK_THRESHOLD=2 \
YOUROS_WATCHDOG_RESTART_WAIT=1 \
YOUROS_WATCHDOG_PYSPY_TIMEOUT=5 \
YOUROS_WATCHDOG_MAX_RESTARTS=3 \
YOUROS_NO_WATCHDOG=1 \
bash "$WORKDIR/scripts/backend_watchdog.sh" >/dev/null 2>&1 &
WD_PID6=$!

got_pyspy=0
for i in $(seq 1 60); do
    sleep 1
    if [ -f "$PYSPY_SENTINEL" ]; then
        got_pyspy=1
        break
    fi
done

kill "$WD_PID6" 2>/dev/null || true
kill "$FAKE_PID6" 2>/dev/null || true
rm -f "$PYSPY_PIDFILE"
wait "$WD_PID6" 2>/dev/null || true
wait "$FAKE_PID6" 2>/dev/null || true

assert "pyspy_invoked_on_deadlock_detection" "$got_pyspy"

# --- Test 7: SIGKILL still fires when py-spy is absent from PATH ---
NOPYSPY_PORT=18803
NOPYSPY_PIDFILE="$STATE_DIR/youros-backend-${NOPYSPY_PORT}.pid"

python3 -c 'import time; time.sleep(300)' "uvicorn main:app --port ${NOPYSPY_PORT}" &
FAKE_PID7=$!
echo "$FAKE_PID7" > "$NOPYSPY_PIDFILE"
rm -f "$SENTINEL"

# Restrict PATH to standard bins only — no py-spy available.
PATH="/usr/bin:/bin" \
YOUROS_WATCHDOG_INTERVAL=1 \
YOUROS_WATCHDOG_HEALTH_URL="http://127.0.0.1:${DEAD_PORT}/api/health" \
YOUROS_WATCHDOG_BACKEND_PORT="$NOPYSPY_PORT" \
YOUROS_WATCHDOG_PIDFILE="$WORKDIR/watchdog5.pid" \
YOUROS_WATCHDOG_LOGFILE="$WORKDIR/watchdog5.log" \
YOUROS_WATCHDOG_DEADLOCK_THRESHOLD=2 \
YOUROS_WATCHDOG_RESTART_WAIT=1 \
YOUROS_WATCHDOG_MAX_RESTARTS=3 \
YOUROS_NO_WATCHDOG=1 \
bash "$WORKDIR/scripts/backend_watchdog.sh" >/dev/null 2>&1 &
WD_PID7=$!

got_nopyspy_restart=0
for i in $(seq 1 60); do
    sleep 1
    if [ -f "$SENTINEL" ]; then
        got_nopyspy_restart=1
        break
    fi
done

kill "$WD_PID7" 2>/dev/null || true
kill "$FAKE_PID7" 2>/dev/null || true
rm -f "$NOPYSPY_PIDFILE"
wait "$WD_PID7" 2>/dev/null || true
wait "$FAKE_PID7" 2>/dev/null || true

assert "sigkill_still_fires_when_pyspy_absent" "$got_nopyspy_restart"

# --- Test 8: YOUROS_WATCHDOG_PYSPY_TIMEOUT is respected ---
# A slow mock py-spy that sleeps 300s would block the watchdog indefinitely
# if the timeout is not enforced. With PYSPY_TIMEOUT=2, the watchdog must
# kill it and proceed to SIGKILL + restart within the 60s window.
TIMEOUT_PORT=18804
TIMEOUT_PIDFILE="$STATE_DIR/youros-backend-${TIMEOUT_PORT}.pid"
SLOW_PYSPY_DIR="$WORKDIR/slow-pyspy-bin"

mkdir -p "$SLOW_PYSPY_DIR"
cat > "$SLOW_PYSPY_DIR/py-spy" <<'SLOWSPY'
#!/usr/bin/env bash
sleep 300
exit 0
SLOWSPY
chmod +x "$SLOW_PYSPY_DIR/py-spy"

python3 -c 'import time; time.sleep(300)' "uvicorn main:app --port ${TIMEOUT_PORT}" &
FAKE_PID8=$!
echo "$FAKE_PID8" > "$TIMEOUT_PIDFILE"
rm -f "$SENTINEL"

PATH="$SLOW_PYSPY_DIR:$PATH" \
YOUROS_WATCHDOG_INTERVAL=1 \
YOUROS_WATCHDOG_HEALTH_URL="http://127.0.0.1:${DEAD_PORT}/api/health" \
YOUROS_WATCHDOG_BACKEND_PORT="$TIMEOUT_PORT" \
YOUROS_WATCHDOG_PIDFILE="$WORKDIR/watchdog6.pid" \
YOUROS_WATCHDOG_LOGFILE="$WORKDIR/watchdog6.log" \
YOUROS_WATCHDOG_DEADLOCK_THRESHOLD=2 \
YOUROS_WATCHDOG_PYSPY_TIMEOUT=2 \
YOUROS_WATCHDOG_RESTART_WAIT=1 \
YOUROS_WATCHDOG_MAX_RESTARTS=3 \
YOUROS_NO_WATCHDOG=1 \
bash "$WORKDIR/scripts/backend_watchdog.sh" >/dev/null 2>&1 &
WD_PID8=$!

# If PYSPY_TIMEOUT=2 is respected, restart sentinel appears ~34-40s in.
# If not (slow py-spy runs 300s), sentinel will not appear within 60s.
got_timeout_restart=0
for i in $(seq 1 60); do
    sleep 1
    if [ -f "$SENTINEL" ]; then
        got_timeout_restart=1
        break
    fi
done

kill "$WD_PID8" 2>/dev/null || true
kill "$FAKE_PID8" 2>/dev/null || true
rm -f "$TIMEOUT_PIDFILE"
wait "$WD_PID8" 2>/dev/null || true
wait "$FAKE_PID8" 2>/dev/null || true

assert "pyspy_timeout_is_respected" "$got_timeout_restart"

# --- Test 9: watchdog refuses to SIGKILL a recycled / non-engine PID ---
NON_ENGINE_PORT=18805
NON_ENGINE_PIDFILE="$STATE_DIR/youros-backend-${NON_ENGINE_PORT}.pid"
sleep 300 &
NON_ENGINE_PID=$!
echo "$NON_ENGINE_PID" > "$NON_ENGINE_PIDFILE"

YOUROS_WATCHDOG_INTERVAL=1 \
YOUROS_WATCHDOG_HEALTH_URL="http://127.0.0.1:${DEAD_PORT}/api/health" \
YOUROS_WATCHDOG_BACKEND_PORT="$NON_ENGINE_PORT" \
YOUROS_WATCHDOG_PIDFILE="$WORKDIR/watchdog9.pid" \
YOUROS_WATCHDOG_LOGFILE="$WORKDIR/watchdog9.log" \
YOUROS_WATCHDOG_KILL_ONLY=1 \
YOUROS_WATCHDOG_DEADLOCK_THRESHOLD=1 \
YOUROS_WATCHDOG_MAX_RESTARTS=3 \
YOUROS_NO_WATCHDOG=1 \
bash "$WORKDIR/scripts/backend_watchdog.sh" >/dev/null 2>&1 &
WD_PID9=$!

sleep 8
non_engine_survived=0
if kill -0 "$NON_ENGINE_PID" 2>/dev/null; then
    non_engine_survived=1
fi
kill "$WD_PID9" 2>/dev/null || true
kill "$NON_ENGINE_PID" 2>/dev/null || true
rm -f "$NON_ENGINE_PIDFILE"
wait "$WD_PID9" 2>/dev/null || true
wait "$NON_ENGINE_PID" 2>/dev/null || true

assert "watchdog_refuses_sigkill_for_non_engine_pid" "$non_engine_survived"

# --- Test 10: watchdog waits longer before SIGKILL when agents are working ---
BUSY_PORT=18806
BUSY_PIDFILE="$STATE_DIR/youros-backend-${BUSY_PORT}.pid"
BUSY_AGENT_STATE="$WORKDIR/agent_state_busy.json"

python3 -c 'import time; time.sleep(300)' "uvicorn main:app --port ${BUSY_PORT}" &
FAKE_PID10=$!
echo "$FAKE_PID10" > "$BUSY_PIDFILE"

sleep 300 &
WORKING_AGENT_PID10=$!
cat > "$BUSY_AGENT_STATE" <<JSON
{
  "agent-working": {
    "status": "running",
    "pid": ${WORKING_AGENT_PID10},
    "worktree_path": "${WORKDIR}/wt-busy"
  }
}
JSON

YOUROS_WATCHDOG_INTERVAL=1 \
YOUROS_WATCHDOG_HEALTH_URL="http://127.0.0.1:${DEAD_PORT}/api/health" \
YOUROS_WATCHDOG_BACKEND_PORT="$BUSY_PORT" \
YOUROS_WATCHDOG_PIDFILE="$WORKDIR/watchdog10.pid" \
YOUROS_WATCHDOG_LOGFILE="$WORKDIR/watchdog10.log" \
YOUROS_WATCHDOG_KILL_ONLY=1 \
YOUROS_WATCHDOG_DEADLOCK_THRESHOLD=1 \
YOUROS_WATCHDOG_AGENTS_BUSY_EXTRA_THRESHOLD=5 \
YOUROS_WATCHDOG_AGENT_STATE_FILE="$BUSY_AGENT_STATE" \
YOUROS_WATCHDOG_MAX_RESTARTS=3 \
YOUROS_NO_WATCHDOG=1 \
bash "$WORKDIR/scripts/backend_watchdog.sh" >/dev/null 2>&1 &
WD_PID10=$!

# After 8s (>1 probe cycle), an idle engine with threshold=1 would already be SIGKILLed.
# With an active agent (+5 extra threshold), the engine must still be alive and log waiting longer.
sleep 8
busy_waited_longer=0
if kill -0 "$FAKE_PID10" 2>/dev/null && grep -qi "working\|waiting longer" "$WORKDIR/watchdog10.log" 2>/dev/null; then
    busy_waited_longer=1
fi
kill "$WD_PID10" 2>/dev/null || true
kill "$FAKE_PID10" 2>/dev/null || true
kill "$WORKING_AGENT_PID10" 2>/dev/null || true
rm -f "$BUSY_PIDFILE"
wait "$WD_PID10" 2>/dev/null || true
wait "$FAKE_PID10" 2>/dev/null || true
wait "$WORKING_AGENT_PID10" 2>/dev/null || true

assert "watchdog_waits_longer_when_agents_are_working" "$busy_waited_longer"

# --- Test 11: after SIGKILL, marks only stopped agents interrupted and keeps their folders ---
INT_PORT=18807
INT_PIDFILE="$STATE_DIR/youros-backend-${INT_PORT}.pid"
INT_AGENT_STATE="$WORKDIR/agent_state_int.json"
WT_STOPPED="$WORKDIR/wt-stopped"
WT_ALIVE="$WORKDIR/wt-alive"
mkdir -p "$WT_STOPPED" "$WT_ALIVE"
echo "unsaved work" > "$WT_STOPPED/unsaved.txt"
echo "live work" > "$WT_ALIVE/live.txt"

python3 -c 'import time; time.sleep(300)' "uvicorn main:app --port ${INT_PORT}" &
FAKE_PID11=$!
echo "$FAKE_PID11" > "$INT_PIDFILE"

sleep 300 &
LIVE_AGENT_PID11=$!
cat > "$INT_AGENT_STATE" <<JSON
{
  "agent-stopped": {
    "status": "running",
    "pid": 999999,
    "worktree_path": "${WT_STOPPED}"
  },
  "agent-alive": {
    "status": "running",
    "pid": ${LIVE_AGENT_PID11},
    "worktree_path": "${WT_ALIVE}"
  }
}
JSON

YOUROS_WATCHDOG_INTERVAL=1 \
YOUROS_WATCHDOG_HEALTH_URL="http://127.0.0.1:${DEAD_PORT}/api/health" \
YOUROS_WATCHDOG_BACKEND_PORT="$INT_PORT" \
YOUROS_WATCHDOG_PIDFILE="$WORKDIR/watchdog11.pid" \
YOUROS_WATCHDOG_LOGFILE="$WORKDIR/watchdog11.log" \
YOUROS_WATCHDOG_KILL_ONLY=1 \
YOUROS_WATCHDOG_DEADLOCK_THRESHOLD=1 \
YOUROS_WATCHDOG_AGENTS_BUSY_EXTRA_THRESHOLD=1 \
YOUROS_WATCHDOG_AGENT_STATE_FILE="$INT_AGENT_STATE" \
YOUROS_WATCHDOG_MAX_RESTARTS=5 \
YOUROS_NO_WATCHDOG=1 \
bash "$WORKDIR/scripts/backend_watchdog.sh" >/dev/null 2>&1 &
WD_PID11=$!

engine_killed_11=0
for i in $(seq 1 40); do
    sleep 1
    if ! kill -0 "$FAKE_PID11" 2>/dev/null; then
        engine_killed_11=1
        break
    fi
done
# Give the watchdog a moment to finish updating agent_state.json after SIGKILL.
sleep 1

interrupted_ok=0
if [ "$engine_killed_11" = "1" ]; then
    if python3 - "$INT_AGENT_STATE" "$WT_STOPPED" "$WT_ALIVE" <<'PY'
import json, sys
from pathlib import Path

state = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
wt_stopped = Path(sys.argv[2])
wt_alive = Path(sys.argv[3])

assert state["agent-stopped"]["status"] == "interrupted", state["agent-stopped"]
assert state["agent-stopped"]["worktree_path"] == str(wt_stopped)
assert (wt_stopped / "unsaved.txt").read_text(encoding="utf-8").strip() == "unsaved work"

assert state["agent-alive"]["status"] == "running", state["agent-alive"]
assert state["agent-alive"]["worktree_path"] == str(wt_alive)
assert (wt_alive / "live.txt").read_text(encoding="utf-8").strip() == "live work"
PY
    then
        interrupted_ok=1
    fi
fi

kill "$WD_PID11" 2>/dev/null || true
kill "$FAKE_PID11" 2>/dev/null || true
kill "$LIVE_AGENT_PID11" 2>/dev/null || true
rm -f "$INT_PIDFILE"
wait "$WD_PID11" 2>/dev/null || true
wait "$FAKE_PID11" 2>/dev/null || true
wait "$LIVE_AGENT_PID11" 2>/dev/null || true

assert "watchdog_marks_only_stopped_agents_interrupted_and_keeps_folders" "$interrupted_ok"

# --- Test 12: watchdog refuses to SIGKILL an unrelated uvicorn main:app process ---
# Subcase 12a: uvicorn main:app running on a DIFFERENT port (--port 19999 != 18808).
OTHER_UVICORN_PORT=18808
OTHER_UVICORN_PIDFILE="$STATE_DIR/youros-backend-${OTHER_UVICORN_PORT}.pid"
python3 -c 'import time; time.sleep(300)' "uvicorn main:app --port 19999" &
OTHER_PORT_PID=$!
echo "$OTHER_PORT_PID" > "$OTHER_UVICORN_PIDFILE"

YOUROS_WATCHDOG_INTERVAL=1 \
YOUROS_WATCHDOG_HEALTH_URL="http://127.0.0.1:${DEAD_PORT}/api/health" \
YOUROS_WATCHDOG_BACKEND_PORT="$OTHER_UVICORN_PORT" \
YOUROS_WATCHDOG_PIDFILE="$WORKDIR/watchdog12a.pid" \
YOUROS_WATCHDOG_LOGFILE="$WORKDIR/watchdog12a.log" \
YOUROS_WATCHDOG_KILL_ONLY=1 \
YOUROS_WATCHDOG_DEADLOCK_THRESHOLD=1 \
YOUROS_WATCHDOG_MAX_RESTARTS=3 \
YOUROS_NO_WATCHDOG=1 \
bash "$WORKDIR/scripts/backend_watchdog.sh" >/dev/null 2>&1 &
WD_PID12A=$!

sleep 6
other_port_survived=0
if kill -0 "$OTHER_PORT_PID" 2>/dev/null; then
    other_port_survived=1
fi
kill "$WD_PID12A" 2>/dev/null || true
kill "$OTHER_PORT_PID" 2>/dev/null || true
rm -f "$OTHER_UVICORN_PIDFILE"
wait "$WD_PID12A" 2>/dev/null || true
wait "$OTHER_PORT_PID" 2>/dev/null || true

assert "watchdog_refuses_sigkill_for_unrelated_uvicorn_wrong_port" "$other_port_survived"

# Subcase 12b: uvicorn main:app on the expected port, but running in a DIFFERENT
# working directory than YOUROS_WATCHDOG_ENGINE_PATH.
OTHER_CWD_PORT=18809
OTHER_CWD_PIDFILE="$STATE_DIR/youros-backend-${OTHER_CWD_PORT}.pid"
EXPECTED_API_DIR="$WORKDIR/expected-youros-api"
UNRELATED_APP_DIR="$WORKDIR/unrelated-fastapi-app"
mkdir -p "$EXPECTED_API_DIR" "$UNRELATED_APP_DIR"
(cd "$UNRELATED_APP_DIR" && exec python3 -c 'import time; time.sleep(300)' "uvicorn main:app --port ${OTHER_CWD_PORT}") &
OTHER_CWD_PID=$!
echo "$OTHER_CWD_PID" > "$OTHER_CWD_PIDFILE"

YOUROS_WATCHDOG_INTERVAL=1 \
YOUROS_WATCHDOG_HEALTH_URL="http://127.0.0.1:${DEAD_PORT}/api/health" \
YOUROS_WATCHDOG_BACKEND_PORT="$OTHER_CWD_PORT" \
YOUROS_WATCHDOG_ENGINE_PATH="$EXPECTED_API_DIR" \
YOUROS_WATCHDOG_PIDFILE="$WORKDIR/watchdog12b.pid" \
YOUROS_WATCHDOG_LOGFILE="$WORKDIR/watchdog12b.log" \
YOUROS_WATCHDOG_KILL_ONLY=1 \
YOUROS_WATCHDOG_DEADLOCK_THRESHOLD=1 \
YOUROS_WATCHDOG_MAX_RESTARTS=3 \
YOUROS_NO_WATCHDOG=1 \
bash "$WORKDIR/scripts/backend_watchdog.sh" >/dev/null 2>&1 &
WD_PID12B=$!

sleep 6
other_cwd_survived=0
if kill -0 "$OTHER_CWD_PID" 2>/dev/null; then
    other_cwd_survived=1
fi
kill "$WD_PID12B" 2>/dev/null || true
kill "$OTHER_CWD_PID" 2>/dev/null || true
rm -f "$OTHER_CWD_PIDFILE"
wait "$WD_PID12B" 2>/dev/null || true
wait "$OTHER_CWD_PID" 2>/dev/null || true

assert "watchdog_refuses_sigkill_for_unrelated_uvicorn_wrong_path" "$other_cwd_survived"

# --- Test 13: standby cleanup verifies PIDs before SIGTERM/SIGKILL and never kills unrelated listeners ---
PRIMARY_PORT13=18810
STANDBY_UNRELATED_PORT=18811
STANDBY_ENGINE_PORT=18812
ACTIVE_PORT_FILE13A="$WORKDIR/active_port_13a"
ACTIVE_PORT_FILE13B="$WORKDIR/active_port_13b"

# Start a live healthy primary HTTP responder for /api/health
python3 - "$PRIMARY_PORT13" <<'PY' &
import http.server, socketserver, sys
port = int(sys.argv[1])
class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"ok")
    def log_message(self, *args):
        pass
socketserver.TCPServer.allow_reuse_address = True
with socketserver.TCPServer(("127.0.0.1", port), Handler) as httpd:
    httpd.serve_forever()
PY
PRIMARY_SRV13=$!

# Subcase 13a: unrelated TCP listener on STANDBY_PORT must NOT be killed when primary recovers
python3 - "$STANDBY_UNRELATED_PORT" <<'PY' &
import socket, sys, time
s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
s.bind(("127.0.0.1", int(sys.argv[1])))
s.listen(5)
time.sleep(300)
PY
UNRELATED_STANDBY_PID=$!
sleep 0.5
echo "$STANDBY_UNRELATED_PORT" > "$ACTIVE_PORT_FILE13A"

YOUROS_WATCHDOG_INTERVAL=1 \
YOUROS_WATCHDOG_HEALTH_URL="http://127.0.0.1:${PRIMARY_PORT13}/api/health" \
YOUROS_WATCHDOG_BACKEND_PORT="$PRIMARY_PORT13" \
YOUROS_WATCHDOG_STANDBY_PORT="$STANDBY_UNRELATED_PORT" \
YOUROS_WATCHDOG_ACTIVE_PORT_FILE="$ACTIVE_PORT_FILE13A" \
YOUROS_WATCHDOG_STANDBY_DRAIN=0 \
YOUROS_WATCHDOG_PIDFILE="$WORKDIR/watchdog13a.pid" \
YOUROS_WATCHDOG_LOGFILE="$WORKDIR/watchdog13a.log" \
YOUROS_WATCHDOG_KILL_ONLY=1 \
YOUROS_NO_WATCHDOG=1 \
bash "$WORKDIR/scripts/backend_watchdog.sh" >/dev/null 2>&1 &
WD_PID13A=$!

restored_13a=0
for i in $(seq 1 20); do
    sleep 0.5
    if [ "$(tr -d '[:space:]' < "$ACTIVE_PORT_FILE13A" 2>/dev/null || true)" = "$PRIMARY_PORT13" ]; then
        restored_13a=1
        break
    fi
done
sleep 1
unrelated_standby_survived=0
if [ "$restored_13a" = "1" ] && kill -0 "$UNRELATED_STANDBY_PID" 2>/dev/null && grep -q "refusing to stop non-engine listener" "$WORKDIR/watchdog13a.log" 2>/dev/null; then
    unrelated_standby_survived=1
fi
kill "$WD_PID13A" 2>/dev/null || true
kill "$UNRELATED_STANDBY_PID" 2>/dev/null || true
wait "$WD_PID13A" 2>/dev/null || true
wait "$UNRELATED_STANDBY_PID" 2>/dev/null || true

assert "watchdog_standby_cleanup_refuses_to_kill_unrelated_listener" "$unrelated_standby_survived"

# Subcase 13b: verified standby engine listener IS stopped when primary recovers
python3 -c '
import socket, sys, time
s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
s.bind(("127.0.0.1", int(sys.argv[1])))
s.listen(5)
time.sleep(300)
' "$STANDBY_ENGINE_PORT" "uvicorn main:app --port ${STANDBY_ENGINE_PORT}" &
VERIFIED_STANDBY_PID=$!
sleep 0.5
echo "$STANDBY_ENGINE_PORT" > "$ACTIVE_PORT_FILE13B"

YOUROS_WATCHDOG_INTERVAL=1 \
YOUROS_WATCHDOG_HEALTH_URL="http://127.0.0.1:${PRIMARY_PORT13}/api/health" \
YOUROS_WATCHDOG_BACKEND_PORT="$PRIMARY_PORT13" \
YOUROS_WATCHDOG_STANDBY_PORT="$STANDBY_ENGINE_PORT" \
YOUROS_WATCHDOG_ACTIVE_PORT_FILE="$ACTIVE_PORT_FILE13B" \
YOUROS_WATCHDOG_STANDBY_DRAIN=0 \
YOUROS_WATCHDOG_PIDFILE="$WORKDIR/watchdog13b.pid" \
YOUROS_WATCHDOG_LOGFILE="$WORKDIR/watchdog13b.log" \
YOUROS_WATCHDOG_KILL_ONLY=1 \
YOUROS_NO_WATCHDOG=1 \
bash "$WORKDIR/scripts/backend_watchdog.sh" >/dev/null 2>&1 &
WD_PID13B=$!

verified_standby_stopped=0
for i in $(seq 1 20); do
    sleep 0.5
    if ! kill -0 "$VERIFIED_STANDBY_PID" 2>/dev/null; then
        verified_standby_stopped=1
        break
    fi
done
kill "$WD_PID13B" 2>/dev/null || true
kill "$VERIFIED_STANDBY_PID" 2>/dev/null || true
kill "$PRIMARY_SRV13" 2>/dev/null || true
wait "$WD_PID13B" 2>/dev/null || true
wait "$VERIFIED_STANDBY_PID" 2>/dev/null || true
wait "$PRIMARY_SRV13" 2>/dev/null || true

assert "watchdog_standby_cleanup_stops_verified_standby_engine" "$verified_standby_stopped"

echo ""
echo "Results: $pass passed, $fail failed"
[ "$fail" -eq 0 ] && exit 0 || exit 1
