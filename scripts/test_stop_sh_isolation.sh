#!/bin/bash
# stop.sh must only stop this instance's own watchdog (recorded in the pidfile
# and members file under YOUROS_WATCHDOG_STATE_DIR), never a look-alike process
# that belongs to another instance. Everything here runs in a throwaway folder
# with unused ports, and never touches launchd or the live stack.
set -u
THIS_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
STOP="$THIS_DIR/../stop.sh"
TMP="$(mktemp -d)"
PASS=0; FAIL=0
pass() { echo "PASS: $1"; PASS=$((PASS+1)); }
fail() { echo "FAIL: $1 - $2"; FAIL=$((FAIL+1)); }
cleanup() {
  [ -n "${DECOY_PID:-}" ] && kill -9 "$DECOY_PID" 2>/dev/null
  [ -n "${OWN_PID:-}" ] && kill -9 "$OWN_PID" 2>/dev/null
  rm -rf "$TMP"
}
trap cleanup EXIT

STATE="$TMP/state"; mkdir -p "$STATE" "$TMP/own" "$TMP/other"
# Two look-alike watchdogs: same script name, long-lived, no network.
for d in own other; do
  printf '#!/bin/bash\nsleep 300 &\nwait\n' > "$TMP/$d/backend_watchdog.sh"
  chmod +x "$TMP/$d/backend_watchdog.sh"
done
"$TMP/own/backend_watchdog.sh" >/dev/null 2>&1 < /dev/null & OWN_PID=$!
"$TMP/other/backend_watchdog.sh" >/dev/null 2>&1 < /dev/null & DECOY_PID=$!
sleep 0.5
# Register only the "own" one, exactly as backend_watchdog.sh does.
echo "$OWN_PID" > "$STATE/youros-backend-watchdog.pid"
echo "$OWN_PID" > "$STATE/youros-backend-watchdog.pid.members"
echo "99999" > "$STATE/youros-backend-59981.pid"

out=$(YOUROS_WATCHDOG_STATE_DIR="$STATE" PORT=59981 VITE_PORT=59982 bash "$STOP" 2>&1); rc=$?

sleep 0.3
if kill -0 "$OWN_PID" 2>/dev/null; then fail own_watchdog_stopped "still alive"; else pass own_watchdog_stopped; fi
if kill -0 "$DECOY_PID" 2>/dev/null; then pass decoy_left_alone; else fail decoy_left_alone "decoy was killed"; fi
[ ! -f "$STATE/youros-backend-59981.pid" ] && pass backend_pidfile_removed_in_state_dir || fail backend_pidfile_removed_in_state_dir "still present"
echo "$out" | grep -q "launchd" && fail launchd_skipped_with_throwaway_state "touched launchd: $out" || pass launchd_skipped_with_throwaway_state
[ "$rc" -eq 0 ] && pass exits_0_while_decoy_runs || fail exits_0_while_decoy_runs "rc=$rc out=$out"

echo "passed: $PASS / failed: $FAIL"
[ "$FAIL" -eq 0 ]
