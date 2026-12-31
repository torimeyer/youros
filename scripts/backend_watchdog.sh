#!/usr/bin/env bash
# backend_watchdog.sh
#
# Auto-recovery sibling for scripts/dev-backend.sh. Polls /api/health every
# 30 seconds. If two consecutive probes fail (no 200 within 5 seconds each),
# logs a WARNING and re-launches dev-backend.sh in the background so the
# demo never sits with a dead backend.
#
# This script writes its pid to /tmp/youros-backend-watchdog.pid so a second
# launch from dev-backend.sh becomes a no-op. Logs to /tmp/youros-backend-watchdog.log.
#
# Stop manually with: kill $(cat /tmp/youros-backend-watchdog.pid)
#
# Disable via: YOUROS_NO_WATCHDOG=1 scripts/dev-backend.sh
#
# Tunables (env vars):
#   YOUROS_WATCHDOG_INTERVAL   seconds between probes (default 30)
#   YOUROS_WATCHDOG_HEALTH_URL full URL to probe (default https://127.0.0.1:8000/api/health)
#   YOUROS_WATCHDOG_MAX_RESTARTS hard cap on restarts in one process lifetime
#                              (default 50, prevents infinite loops if the
#                              backend can never come up)
#   YOUROS_WATCHDOG_DEADLOCK_THRESHOLD consecutive failed health probes while
#                              the backend PID is still alive before the
#                              watchdog treats it as a deadlocked event loop
#                              and sends SIGKILL (default 10)
#                              TRADE-OFF: a higher threshold means a genuinely
#                              deadlocked event loop takes longer to recover
#                              (10 × 30s ≈ 5 min). In practice, /api/health is
#                              lightweight and should never miss 10 consecutive
#                              probes unless the loop is truly stuck, so false
#                              positives (killing a healthy-but-busy backend)
#                              drop to near-zero at threshold 10.
#   YOUROS_WATCHDOG_RESTART_WAIT seconds to wait for the new backend to become
#                              healthy after a restart before releasing the
#                              restart lock (default 15; tests use 1)
#   YOUROS_WATCHDOG_PYSPY_TIMEOUT seconds to wait for py-spy to capture a stack
#                              dump before proceeding to SIGKILL (default 5;
#                              tests use a smaller value)
#   YOUROS_WATCHDOG_KILL_ONLY    set to 1 to disable the self-restart capability
#                              and rely on launchd KeepAlive for respawn. In
#                              kill-only mode, a wedged backend is still
#                              SIGKILLed but dev-backend.sh is never spawned
#                              by the watchdog; launchd owns the restart.
#   YOUROS_WATCHDOG_PIDFILE      path to the watchdog pidfile (default
#                              /tmp/youros-backend-watchdog.pid; tests use a
#                              temp path to avoid dedup-guard conflicts with
#                              a live dev watchdog)
#   YOUROS_WATCHDOG_LOGFILE      path to the watchdog logfile (default
#                              /tmp/youros-backend-watchdog.log)
#   YOUROS_WATCHDOG_STATE_DIR    folder holding every pidfile, lock and log the
#                              watchdog owns (default /tmp). Tests point this at
#                              a throwaway folder so they cannot reach the live
#                              watchdog. The startup ghost purge only ever
#                              targets watchdogs recorded in this instance's own
#                              members file (<pidfile>.members).
#   YOUROS_WATCHDOG_PURGE_DRY_RUN set to 1 to print the pids the startup ghost
#                              purge would kill ("WOULD KILL: ...") and exit
#                              without killing anything or entering the loop.

set -u

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
# Every pidfile, lock and log this script owns lives under STATE_DIR. Tests set
# YOUROS_WATCHDOG_STATE_DIR to a throwaway folder so they can never touch the
# live watchdog's files or processes.
STATE_DIR="${YOUROS_WATCHDOG_STATE_DIR:-/tmp}"
# DEV_BACKEND is overridable so tests (and future supervisors) can point the
# watchdog at a stub instead of the real launcher that binds port 8000.
DEV_BACKEND="${YOUROS_WATCHDOG_DEV_BACKEND:-$SCRIPT_DIR/dev-backend.sh}"
PIDFILE="${YOUROS_WATCHDOG_PIDFILE:-$STATE_DIR/youros-backend-watchdog.pid}"
LOGFILE="${YOUROS_WATCHDOG_LOGFILE:-$STATE_DIR/youros-backend-watchdog.log}"
INTERVAL="${YOUROS_WATCHDOG_INTERVAL:-${MYOS_WATCHDOG_INTERVAL:-30}}"
KILL_ONLY="${YOUROS_WATCHDOG_KILL_ONLY:-${MYOS_WATCHDOG_KILL_ONLY:-0}}"
# Auto-detect scheme: use https only when the localhost cert files exist.
# This matches the logic in scripts/dev-backend.sh (lines 300-305) so the
# watchdog never probes https when uvicorn is serving http (which would always
# return curl error 000 and trigger spurious restarts). The launchd plist sets
# YOUROS_WATCHDOG_HEALTH_URL explicitly (or legacy MYOS_WATCHDOG_HEALTH_URL)
# so this auto-detect only affects dev mode.
_CONFIGURED_HEALTH_URL="${YOUROS_WATCHDOG_HEALTH_URL:-${MYOS_WATCHDOG_HEALTH_URL:-}}"
if [ -z "$_CONFIGURED_HEALTH_URL" ]; then
    if [ -f "${YOUROS_HOME:-${HOME:-}/.youros}/localhost.key" ] && [ -f "${YOUROS_HOME:-${HOME:-}/.youros}/localhost.crt" ]; then
        HEALTH_URL="https://127.0.0.1:8000/api/health"
    else
        HEALTH_URL="http://127.0.0.1:8000/api/health"
    fi
else
    HEALTH_URL="$_CONFIGURED_HEALTH_URL"
fi
MAX_RESTARTS="${YOUROS_WATCHDOG_MAX_RESTARTS:-50}"
# Seconds to sleep between retries inside probe_once (default 5; tests set to 0
# so the inner retry loop completes in milliseconds instead of 10 seconds).
PROBE_RETRY_SLEEP="${YOUROS_WATCHDOG_PROBE_RETRY_SLEEP:-5}"

# Port the backend listens on. The watchdog reads the matching pidfile
# (/tmp/youros-backend-<port>.pid) to verify whether a backend process is
# actually running before attempting a restart. Default 8000; tests pass
# a different port via env var so they don't collide with a live dev
# backend on :8000.
BACKEND_PORT="${YOUROS_WATCHDOG_BACKEND_PORT:-8000}"
STANDBY_PORT="${YOUROS_WATCHDOG_STANDBY_PORT:-8002}"
DATA_DIR="${YOUROS_HOME:-${MYOS_DIR:-${HOME:-}/.youros}}"
ACTIVE_PORT_FILE="${YOUROS_WATCHDOG_ACTIVE_PORT_FILE:-${ACTIVE_PORT_FILE:-$DATA_DIR/active_backend_port}}"
RELOAD_LOCK="${YOUROS_WATCHDOG_RELOAD_LOCK:-$STATE_DIR/youros-zero-downtime-reload.lock}"
STANDBY_DRAIN_SECONDS="${YOUROS_WATCHDOG_STANDBY_DRAIN:-2}"
BACKEND_PIDFILE="$STATE_DIR/youros-backend-${BACKEND_PORT}.pid"
LAUNCHER_LOCK="$STATE_DIR/youros-backend-launcher-${BACKEND_PORT}.lock"
ENGINE_CMD_PATTERN="${YOUROS_WATCHDOG_ENGINE_CMD_PATTERN:-uvicorn.*main:app}"
if [ -n "${YOUROS_WATCHDOG_ENGINE_PATH:-}" ]; then
    ENGINE_EXPECTED_PATH="$(cd "$YOUROS_WATCHDOG_ENGINE_PATH" 2>/dev/null && pwd -P || printf '%s' "$YOUROS_WATCHDOG_ENGINE_PATH")"
elif [ -f "$SCRIPT_DIR/../api/main.py" ]; then
    ENGINE_EXPECTED_PATH="$(cd "$SCRIPT_DIR/../api" 2>/dev/null && pwd -P || true)"
else
    ENGINE_EXPECTED_PATH=""
fi
AGENTS_BUSY_EXTRA_THRESHOLD="${YOUROS_WATCHDOG_AGENTS_BUSY_EXTRA_THRESHOLD:-10}"
AGENT_STATE_FILE="${YOUROS_WATCHDOG_AGENT_STATE_FILE:-}"
# Serialises concurrent restart_backend calls across watchdog instances.
# Two simultaneous watchdogs both seeing a dead PID can both pass the
# backend_pid_alive check and both spawn dev-backend.sh — the second then
# kills the uvicorn the first just started (kill-and-replace) and starts
# its own, producing a double-bind on port 8000 via macOS SO_REUSEPORT.
RESTART_LOCK="$STATE_DIR/youros-backend-restart.lock"
# Serialises concurrent watchdog startups so two simultaneous launches cannot
# both pass the dedup check (→942 recurrence: duplicate log lines at identical
# timestamps confirmed two live watchdogs).
STARTUP_LOCK="${PIDFILE%.pid}-startup.lock"

# Dedup guard: exit immediately if a live watchdog is already registered.
# Multiple watchdog processes spawn when concurrent dev-backend.sh launchers
# both pass the (previously racy) "is watchdog running?" check at the same
# time.  Two watchdogs firing simultaneously both call restart_backend, which
# runs dev-backend.sh twice, which races on the PIDFILE and port — one wins
# the exec/port race, the other fails with EADDRINUSE, and the dead loser's
# PID ends up in PIDFILE.  On the next reload the watchdog sees that stale PID
# as dead, bypasses backend_pid_alive(), and kills the live uvicorn.
#
# The TOCTOU fix (→942 recurrence): wrap the read-check-write in STARTUP_LOCK
# so only one process at a time can evaluate PIDFILE and claim ownership.
# Without this, two concurrent spawns both read a stale dead PID, both skip
# the dedup exit, and both execute `echo $$ > "$PIDFILE"` — producing two
# live watchdogs even though the last write "wins" the file.
_sl_waited=0
while ! ( set -o noclobber; echo $$ > "$STARTUP_LOCK" ) 2>/dev/null; do
    _sl_holder=$(cat "$STARTUP_LOCK" 2>/dev/null || true)
    if [ -n "$_sl_holder" ] && kill -0 "$_sl_holder" 2>/dev/null; then
        if [ "$_sl_waited" -ge 5 ]; then
            # Startup lock held for > 5s — bail rather than stack a third watchdog.
            exit 0
        fi
        sleep 1
        _sl_waited=$((_sl_waited + 1))
    else
        # Stale lock: holder is dead. Remove and retry.
        rm -f "$STARTUP_LOCK" 2>/dev/null || true
    fi
done
# STARTUP_LOCK held. Now check+write PIDFILE as an atomic unit.
if [ -f "$PIDFILE" ]; then
    _existing_wd=$(cat "$PIDFILE" 2>/dev/null || true)
    if [ -n "$_existing_wd" ] && [ "$_existing_wd" != "$$" ] && kill -0 "$_existing_wd" 2>/dev/null; then
        echo "[$(date -u +"%Y-%m-%dT%H:%M:%SZ")] watchdog: duplicate start detected (pid $_existing_wd already running), exiting" >> "$LOGFILE"
        rm -f "$STARTUP_LOCK" 2>/dev/null || true
        exit 0
    fi
fi
# Always keep the freshest pid in the pidfile, even when invoked directly.
echo $$ > "$PIDFILE"
rm -f "$STARTUP_LOCK" 2>/dev/null || true

# Kill any ghost watchdog processes that survived a pre-fix double-spawn.
# The STARTUP_LOCK (above) serializes concurrent startups so only ONE new
# watchdog writes PIDFILE, but ghost siblings from before the STARTUP_LOCK
# fix was deployed can still be alive — they hold no lock and are not in
# PIDFILE. Without this purge they run indefinitely, and
# both fire restart_backend on the next backend failure, causing dual
# dev-backend.sh spawns and the kill-and-replace cascade in →942.
# (Ghosts that predate the members file also exit on their own: the main-loop
# self-check below makes any watchdog quit once PIDFILE names a different live pid.)
ts() { date -u +"%Y-%m-%dT%H:%M:%SZ"; }
log() { echo "[$(ts)] watchdog: $*" >> "$LOGFILE"; }

# A ghost is a watchdog process that THIS instance started and recorded. Every
# watchdog appends its pid to a members file next to its pidfile (inside the
# state dir). The purge only ever looks at pids in that file, so a second copy
# with a different pidfile or state dir (a test run, another checkout) is a
# different instance and can never be killed from here. Nothing is found by
# scanning the process list by name, because that cannot tell instances apart
# (ps will not show another process's environment on macOS).
MEMBERS_FILE="${PIDFILE}.members"
echo "$$" >> "$MEMBERS_FILE" 2>/dev/null || true

ghost_candidates() {
    local pid cmd
    [ -f "$MEMBERS_FILE" ] || return 0
    for pid in $(sort -u "$MEMBERS_FILE" 2>/dev/null); do
        case "$pid" in ''|*[!0-9]*) continue ;; esac
        [ "$pid" = "$$" ] && continue
        kill -0 "$pid" 2>/dev/null || continue
        # Guard against pid reuse: it must still be a watchdog script process.
        cmd=$(ps -o command= -p "$pid" 2>/dev/null || true)
        printf '%s\n' "$cmd" | grep -Eq '(^|/| )backend_watchdog\.sh( |$)' || continue
        echo "$pid"
    done
}

_ghost_wds=$(ghost_candidates)
if [ "${YOUROS_WATCHDOG_PURGE_DRY_RUN:-0}" = "1" ]; then
    echo "WOULD KILL: $(echo "$_ghost_wds" | tr '\n' ' ')"
    rm -f "$PIDFILE" 2>/dev/null || true
    grep -vx "$$" "$MEMBERS_FILE" > "$MEMBERS_FILE.$$" 2>/dev/null || true
    mv -f "$MEMBERS_FILE.$$" "$MEMBERS_FILE" 2>/dev/null || rm -f "$MEMBERS_FILE.$$" 2>/dev/null || true
    exit 0
fi
if [ -n "$_ghost_wds" ]; then
    log "INFO purging ghost watchdog(s): $(echo "$_ghost_wds" | tr '\n' ' ')"
    # shellcheck disable=SC2086
    kill $_ghost_wds 2>/dev/null || true
fi

cleanup() {
    # Only remove files we own. Unconditional removal deletes a successor
    # watchdog's PID record if this watchdog exits after a newer one has
    # already overwritten the file — leaving the successor orphaned and
    # invisible to the next dev-backend.sh check, which then starts a
    # third watchdog. That third watchdog races with the second on the
    # next backend crash, causing a concurrent double-spawn of dev-backend.sh
    # and the SO_REUSEPORT double-bind seen in →942.
    if [ -f "$PIDFILE" ] && [ "$(cat "$PIDFILE" 2>/dev/null || true)" = "$$" ]; then
        rm -f "$PIDFILE" 2>/dev/null || true
    fi
    if [ -f "$MEMBERS_FILE" ]; then
        grep -vx "$$" "$MEMBERS_FILE" > "$MEMBERS_FILE.$$" 2>/dev/null || true
        mv -f "$MEMBERS_FILE.$$" "$MEMBERS_FILE" 2>/dev/null || rm -f "$MEMBERS_FILE.$$" 2>/dev/null || true
    fi
    if [ -f "$RESTART_LOCK" ] && [ "$(cat "$RESTART_LOCK" 2>/dev/null || true)" = "$$" ]; then
        rm -f "$RESTART_LOCK" 2>/dev/null || true
    fi
    if [ -f "$STARTUP_LOCK" ] && [ "$(cat "$STARTUP_LOCK" 2>/dev/null || true)" = "$$" ]; then
        rm -f "$STARTUP_LOCK" 2>/dev/null || true
    fi
}
# INT/TERM must actually exit: a handler that only ran cleanup() left the loop
# running, so `kill <pid>` never stopped the watchdog. EXIT then runs cleanup.
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM


probe_once() {
    # Returns 0 if /api/health returns 200 within 5 seconds, else nonzero.
    # Retries 3x with PROBE_RETRY_SLEEP between attempts to survive TLS
    # handshake warm-up after restart.
    #
    # WHY || true instead of || echo "000":
    # curl -w "%{http_code}" always writes "000" to stdout when no HTTP
    # response is received (connection refused, timeout, TLS error). If we
    # also append `|| echo "000"`, the captured value becomes "000000"
    # (6 chars), which != "000", so the retry loop breaks immediately on the
    # first failure — zero retries. With || true the exit status is suppressed
    # without touching stdout, keeping code="000" so the loop retries.
    #
    # WHY --tls-max 1.2 is removed:
    # The backend negotiates TLS 1.3 by default. Capping at TLS 1.2 forces an
    # extra round-trip handshake; on a loaded system this can push the total
    # transfer time over the 5 s -m limit. A direct probe without --tls-max 1.2
    # reliably returns 200 in <1 s. Matching that flag set removes the skew.
    local code
    code="000"
    for _retry in 1 2 3; do
        code=$(curl --silent --insecure --tlsv1.2 --connect-timeout 3 -m 5 -o /dev/null -w "%{http_code}" "$HEALTH_URL" 2>/dev/null) || true
        [ "$code" != "000" ] && break
        [ "$_retry" -lt 3 ] && sleep "$PROBE_RETRY_SLEEP"
    done
    [ "$code" = "200" ]
}

_lsof_bin() {
    if command -v lsof >/dev/null 2>&1; then
        command -v lsof
    elif [ -x /usr/sbin/lsof ]; then
        echo /usr/sbin/lsof
    fi
}

pid_is_youros_engine() {
    # Returns 0 only if $1 is a live process whose command matches yourOS's engine
    # AND belongs to the expected yourOS backend (expected port and install path
    # when known), so the watchdog can never SIGKILL an unrelated uvicorn app.
    local pid="$1"
    local expected_port="${2:-$BACKEND_PORT}"
    case "$pid" in ''|*[!0-9]*) return 1 ;; esac
    kill -0 "$pid" 2>/dev/null || return 1
    local cmd
    cmd=$(ps -o command= -p "$pid" 2>/dev/null || true)
    [ -n "$cmd" ] || return 1
    printf '%s\n' "$cmd" | grep -Eq "$ENGINE_CMD_PATTERN" || return 1

    # 1. If the command specifies a port, it must match expected_port.
    local cmd_port=""
    cmd_port=$(printf '%s\n' "$cmd" | sed -nE 's/.*(--port[= ]|-p[= ])([0-9]+).*/\2/p' | head -n 1)
    if [ -n "$cmd_port" ] && [ "$cmd_port" != "$expected_port" ]; then
        return 1
    fi

    local lsof_cmd pid_cwd=""
    lsof_cmd=$(_lsof_bin)
    if [ -n "$lsof_cmd" ]; then
        pid_cwd=$("$lsof_cmd" -a -p "$pid" -d cwd -Fn 2>/dev/null | sed -n 's/^n//p' | head -n 1 || true)
    fi

    # 2. If an expected yourOS engine path is known, verify cmd or cwd belongs to it
    #    using strict path boundaries so sibling dirs like api-old never match.
    if [ -n "$ENGINE_EXPECTED_PATH" ]; then
        local path_matched=0
        local expected_clean="${ENGINE_EXPECTED_PATH%/}"
        case " $cmd " in
            *" $expected_clean "*|*" $expected_clean/"*|*"=$expected_clean "*|*"=$expected_clean/"*) path_matched=1 ;;
        esac
        if [ "$path_matched" = "0" ] && [ -n "$pid_cwd" ]; then
            case "$pid_cwd" in
                "$expected_clean"|"$expected_clean"/*) path_matched=1 ;;
            esac
        fi
        [ "$path_matched" = "1" ] || return 1
    fi

    # 3. Require positive port ownership: either --port $expected_port on the command
    #    line OR the process is listening on TCP port $expected_port.
    if [ "$cmd_port" = "$expected_port" ]; then
        return 0
    fi
    if [ -n "$lsof_cmd" ] && "$lsof_cmd" -a -p "$pid" -iTCP:"$expected_port" -sTCP:LISTEN -t 2>/dev/null | grep -qx "$pid"; then
        return 0
    fi

    return 1
}

resolve_agent_state_file() {
    if [ -n "$AGENT_STATE_FILE" ]; then
        printf '%s\n' "$AGENT_STATE_FILE"
        return 0
    fi
    if [ -f "$DATA_DIR/engine-state/.ostk/agent_state.json" ]; then
        printf '%s\n' "$DATA_DIR/engine-state/.ostk/agent_state.json"
        return 0
    fi
    local repo_root="${OSTK_PROJECT_ROOT:-$SCRIPT_DIR/..}"
    if [ -f "$repo_root/.ostk/agent_state.json" ]; then
        printf '%s\n' "$repo_root/.ostk/agent_state.json"
        return 0
    fi
    return 1
}

active_working_agents_count() {
    local state_file
    state_file=$(resolve_agent_state_file 2>/dev/null || true)
    if [ -z "$state_file" ] || [ ! -f "$state_file" ] || ! command -v python3 >/dev/null 2>&1; then
        echo 0
        return 0
    fi
    python3 - "$state_file" <<'PY' 2>/dev/null || echo 0
import json, os, sys
from pathlib import Path

try:
    data = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
except Exception:
    print(0)
    sys.exit(0)

if not isinstance(data, dict):
    print(0)
    sys.exit(0)

count = 0
for meta in data.values():
    if not isinstance(meta, dict) or meta.get("status") != "running":
        continue
    pid = meta.get("pid")
    if isinstance(pid, int) and pid > 0:
        try:
            os.kill(pid, 0)
            count += 1
        except PermissionError:
            count += 1
        except OSError:
            pass
    else:
        count += 1
print(count)
PY
}

mark_stopped_agents_interrupted() {
    # After stopping a frozen engine, mark ONLY agents that really stopped as
    # "interrupted" and leave every agent's worktree folder untouched so Recover
    # can pick up their work.
    local state_file
    state_file=$(resolve_agent_state_file 2>/dev/null || true)
    if [ -z "$state_file" ] || [ ! -f "$state_file" ] || ! command -v python3 >/dev/null 2>&1; then
        return 0
    fi
    local summary
    summary=$(python3 - "$state_file" <<'PY' 2>/dev/null || true
import json, os, sys, tempfile
from datetime import datetime, timezone
from pathlib import Path

state_path = Path(sys.argv[1])
try:
    data = json.loads(state_path.read_text(encoding="utf-8"))
except Exception:
    sys.exit(0)

if not isinstance(data, dict):
    sys.exit(0)

now_iso = datetime.now(timezone.utc).isoformat()
marked = 0
still_alive = 0

for meta in data.values():
    if not isinstance(meta, dict) or meta.get("status") != "running":
        continue
    pid = meta.get("pid")
    alive = False
    if isinstance(pid, int) and pid > 0:
        try:
            os.kill(pid, 0)
            alive = True
        except PermissionError:
            alive = True
        except OSError:
            alive = False
    if alive:
        still_alive += 1
        continue
    meta["status"] = "interrupted"
    meta["interrupted_at"] = now_iso
    meta["interrupted_reason"] = "engine_freeze_restart"
    marked += 1

if marked > 0:
    fd, tmp_name = tempfile.mkstemp(dir=str(state_path.parent), prefix=".agent_state.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2)
            fh.write("\n")
        os.replace(tmp_name, state_path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise

print(f"marked={marked} still_alive={still_alive}")
PY
)
    if [ -n "$summary" ]; then
        log "INFO updated agent state after freeze recovery ($summary; worktree folders preserved)"
    fi
}

backend_pid_alive() {
    # Returns 0 if the pid recorded in BACKEND_PIDFILE is a live yourOS engine process.
    if [ ! -f "$BACKEND_PIDFILE" ]; then
        return 1
    fi
    local pid
    pid=$(cat "$BACKEND_PIDFILE" 2>/dev/null || true)
    if [ -z "$pid" ]; then
        return 1
    fi
    if pid_is_youros_engine "$pid"; then
        return 0
    fi
    if kill -0 "$pid" 2>/dev/null; then
        log "WARNING pid $pid in $BACKEND_PIDFILE is not yourOS engine; refusing to treat it as backend"
        rm -f "$BACKEND_PIDFILE" 2>/dev/null || true
    fi
    return 1
}

launcher_lock_held() {
    # Returns 0 if the launcher lock is held by a live process. Used to
    # avoid stacking a second dev-backend.sh on top of one that is
    # already in flight (e.g. the operator just re-ran the script).
    if [ ! -f "$LAUNCHER_LOCK" ]; then
        return 1
    fi
    local holder
    holder=$(cat "$LAUNCHER_LOCK" 2>/dev/null || true)
    if [ -n "$holder" ] && kill -0 "$holder" 2>/dev/null; then
        return 0
    fi
    return 1
}

reload_lock_held() {
    # Returns 0 if a blue-green zero-downtime reload is currently in flight.
    if [ ! -f "$RELOAD_LOCK" ]; then
        return 1
    fi
    local holder
    holder=$(cat "$RELOAD_LOCK" 2>/dev/null || true)
    if [ -n "$holder" ] && kill -0 "$holder" 2>/dev/null; then
        return 0
    fi
    return 1
}

restore_active_port_if_needed() {
    # When primary :8000 is healthy again after a failed reload left live
    # traffic on the promoted standby :8002, atomically point active_backend_port
    # back at BACKEND_PORT and stop the superseded standby after a brief drain.
    if [ "$STANDBY_PORT" = "$BACKEND_PORT" ] || [ ! -f "$ACTIVE_PORT_FILE" ]; then
        return 0
    fi
    local cur_port
    cur_port=$(tr -d '[:space:]' < "$ACTIVE_PORT_FILE" 2>/dev/null || true)
    if [ "$cur_port" != "$STANDBY_PORT" ]; then
        return 0
    fi
    if reload_lock_held; then
        return 0
    fi
    local parent_dir tmp_file
    parent_dir="$(dirname "$ACTIVE_PORT_FILE")"
    mkdir -p "$parent_dir" 2>/dev/null || true
    tmp_file="${ACTIVE_PORT_FILE}.tmp.$$"
    if printf '%s\n' "$BACKEND_PORT" > "$tmp_file" 2>/dev/null && mv -f "$tmp_file" "$ACTIVE_PORT_FILE" 2>/dev/null; then
        log "INFO primary backend on port $BACKEND_PORT healthy; restored active_backend_port from $cur_port to $BACKEND_PORT"
    else
        rm -f "$tmp_file" 2>/dev/null || true
        log "WARNING failed to restore active_backend_port to $BACKEND_PORT"
        return 1
    fi
    local lsof_cmd candidate_pids verified_standby_pids="" pid
    lsof_cmd=$(_lsof_bin)
    candidate_pids=""
    if [ -n "$lsof_cmd" ]; then
        candidate_pids=$("$lsof_cmd" -tiTCP:"$STANDBY_PORT" -sTCP:LISTEN 2>/dev/null | sort -u || true)
    fi
    for pid in $candidate_pids; do
        if pid_is_youros_engine "$pid" "$STANDBY_PORT"; then
            verified_standby_pids="${verified_standby_pids:+$verified_standby_pids }$pid"
        else
            log "WARNING refusing to stop non-engine listener PID $pid on standby port $STANDBY_PORT"
        fi
    done
    if [ -n "$verified_standby_pids" ]; then
        sleep "$STANDBY_DRAIN_SECONDS"
        # shellcheck disable=SC2086
        kill -TERM $verified_standby_pids 2>/dev/null || true
        local tick=0
        while [ "$tick" -lt 20 ]; do
            local any_alive=0
            for pid in $verified_standby_pids; do
                if kill -0 "$pid" 2>/dev/null; then
                    any_alive=1
                    break
                fi
            done
            if [ "$any_alive" -eq 0 ]; then
                break
            fi
            sleep 0.1
            tick=$((tick + 1))
        done
        local leftover=""
        for pid in $verified_standby_pids; do
            if kill -0 "$pid" 2>/dev/null; then
                leftover="${leftover:+$leftover }$pid"
            fi
        done
        if [ -n "$leftover" ]; then
            # shellcheck disable=SC2086
            kill -KILL $leftover 2>/dev/null || true
        fi
        log "INFO stopped superseded standby listener on port $STANDBY_PORT (pid(s): $verified_standby_pids)"
    fi
    return 0
}

restart_backend() {
    # Before spawning a new dev-backend.sh, confirm there really is no
    # live backend AND no in-flight launcher. The health endpoint can
    # briefly stop answering during a uvicorn reload or under MCP
    # flapping even when the uvicorn parent pid is still alive and the
    # server is about to recover. If the pid is alive we skip the
    # restart entirely to avoid stacking a second uvicorn next to the
    # one that is just slow to respond.
    if backend_pid_alive; then
        consecutive_pid_alive_failures=$((consecutive_pid_alive_failures + 1))
        _base_threshold="${YOUROS_WATCHDOG_DEADLOCK_THRESHOLD:-10}"
        _working_agents=$(active_working_agents_count)
        if [ "$_working_agents" -gt 0 ] 2>/dev/null; then
            _threshold=$((_base_threshold + AGENTS_BUSY_EXTRA_THRESHOLD))
        else
            _threshold="$_base_threshold"
        fi
        if [ "$consecutive_pid_alive_failures" -lt "$_threshold" ]; then
            if [ "$_working_agents" -gt 0 ] 2>/dev/null; then
                log "INFO health probe failed but backend pid alive and ${_working_agents} agent(s) working (deadlock check ${consecutive_pid_alive_failures}/${_threshold}); waiting longer before restart"
            else
                log "INFO health probe failed but backend pid alive (deadlock check ${consecutive_pid_alive_failures}/${_threshold}); skipping restart"
            fi
            return 0
        fi
        _locked_pid=$(cat "$BACKEND_PIDFILE" 2>/dev/null || true)
        log "WARNING backend pid $_locked_pid alive but health probe failed ${consecutive_pid_alive_failures}x -- event loop likely deadlocked; sending SIGKILL"
        # Capture a py-spy thread dump before killing so we can diagnose what
        # was blocking the asyncio event loop.
        _pyspy_out="$STATE_DIR/youros-deadlock-$(date +%s)-pid${_locked_pid}.txt"
        _pyspy_timeout="${YOUROS_WATCHDOG_PYSPY_TIMEOUT:-5}"
        if command -v py-spy >/dev/null 2>&1; then
            _pyspy_exit=0
            if command -v timeout >/dev/null 2>&1; then
                _pyspy_timeout_cmd="timeout"
            elif command -v gtimeout >/dev/null 2>&1; then
                _pyspy_timeout_cmd="gtimeout"
            else
                _pyspy_timeout_cmd=""
            fi
            if [ -n "$_pyspy_timeout_cmd" ]; then
                "$_pyspy_timeout_cmd" "$_pyspy_timeout" py-spy dump --pid "$_locked_pid" > "$_pyspy_out" 2>&1 || _pyspy_exit=$?
            else
                py-spy dump --pid "$_locked_pid" > "$_pyspy_out" 2>&1 &
                _pyspy_bg=$!
                _pyspy_waited=0
                while [ "$_pyspy_waited" -lt "$_pyspy_timeout" ] && kill -0 "$_pyspy_bg" 2>/dev/null; do
                    sleep 1
                    _pyspy_waited=$((_pyspy_waited + 1))
                done
                if kill -0 "$_pyspy_bg" 2>/dev/null; then
                    kill "$_pyspy_bg" 2>/dev/null || true
                    wait "$_pyspy_bg" 2>/dev/null || true
                    _pyspy_exit=124
                else
                    wait "$_pyspy_bg" 2>/dev/null || true
                    _pyspy_exit=$?
                fi
            fi
            if [ "$_pyspy_exit" -eq 0 ]; then
                log "INFO captured py-spy dump for pid $_locked_pid to $_pyspy_out"
            elif grep -qi "permission\|insufficient" "$_pyspy_out" 2>/dev/null; then
                log "INFO py-spy needs sudo on macOS; run: sudo py-spy dump --pid $_locked_pid"
            else
                log "WARNING py-spy dump failed for pid $_locked_pid (exit=$_pyspy_exit)"
            fi
        else
            log "INFO py-spy not found on PATH; skipping stack dump before SIGKILL"
        fi
        # Confirm the PID is STILL yourOS's own engine right before sending SIGKILL
        # (guards against PID reuse during the py-spy window).
        if ! pid_is_youros_engine "$_locked_pid"; then
            log "WARNING pid $_locked_pid is no longer yourOS engine right before SIGKILL; refusing to kill"
            rm -f "$BACKEND_PIDFILE" 2>/dev/null || true
            consecutive_pid_alive_failures=0
            if [ "$KILL_ONLY" = "1" ]; then
                return 0
            fi
        else
            kill -9 "$_locked_pid" 2>/dev/null || true
            # Wait up to 5s for the process to actually die before spawning a replacement.
            _kw=0
            while [ "$_kw" -lt 5 ] && kill -0 "$_locked_pid" 2>/dev/null; do
                sleep 1
                _kw=$((_kw + 1))
            done
            if kill -0 "$_locked_pid" 2>/dev/null; then
                log "ERROR pid $_locked_pid still alive after SIGKILL; proceeding anyway"
            else
                log "INFO pid $_locked_pid confirmed dead after SIGKILL"
            fi
            rm -f "$BACKEND_PIDFILE" 2>/dev/null || true
            consecutive_pid_alive_failures=0
            mark_stopped_agents_interrupted
            # Kill-only mode: launchd (KeepAlive=true) owns the respawn. We SIGKILLed
            # the wedged uvicorn above; do NOT launch dev-backend.sh, or we would race
            # launchd for port 8000 -- the exact double-bind the locking below guards
            # against. launchd sees the process exit and respawns it in ~1s.
            if [ "$KILL_ONLY" = "1" ]; then
                log "INFO kill-only mode: wedged backend SIGKILLed, leaving respawn to launchd"
                return 0
            fi
        fi
        # Fall through to the normal restart path below.
    fi
    # Kill-only mode, crash path: the pid is dead (process already exited). launchd
    # respawns on exit, so the watchdog must do nothing here -- launching
    # dev-backend.sh would create a second uvicorn racing launchd's respawn.
    if [ "$KILL_ONLY" = "1" ]; then
        log "INFO kill-only mode: backend down and pid dead, leaving respawn to launchd"
        return 0
    fi
    # Acquire restart lock atomically before spawning. When two watchdog
    # instances run simultaneously both can pass backend_pid_alive (both
    # read the same stale dead PID) and launcher_lock_held (neither has
    # started yet) and both spawn dev-backend.sh. The second dev-backend.sh
    # then kills the uvicorn the first just started (kill-and-replace),
    # briefly dropping the backend again — which re-triggers both watchdogs
    # and creates the 50-restart cascade seen in →942.
    if ! ( set -o noclobber; echo $$ > "$RESTART_LOCK" ) 2>/dev/null; then
        _rl_holder=$(cat "$RESTART_LOCK" 2>/dev/null || true)
        if [ -n "$_rl_holder" ] && kill -0 "$_rl_holder" 2>/dev/null; then
            log "INFO another watchdog ($_rl_holder) is already restarting; skipping duplicate restart"
            return 0
        fi
        # Stale lock: holder is dead. Remove and retry once.
        rm -f "$RESTART_LOCK" 2>/dev/null || true
        if ! ( set -o noclobber; echo $$ > "$RESTART_LOCK" ) 2>/dev/null; then
            log "INFO restart lock contested; skipping restart"
            return 0
        fi
    fi
    # Re-check after acquiring the lock: another watchdog may have already
    # restarted the backend while we were spinning.
    if backend_pid_alive; then
        rm -f "$RESTART_LOCK" 2>/dev/null || true
        log "INFO backend recovered while acquiring restart lock; skipping restart"
        return 0
    fi
    if launcher_lock_held; then
        rm -f "$RESTART_LOCK" 2>/dev/null || true
        log "INFO dev-backend.sh launcher lock held by pid $(cat "$LAUNCHER_LOCK" 2>/dev/null); skipping restart"
        return 0
    fi
    if [ "$KILL_ONLY" = "1" ]; then
        log "INFO kill-only mode: backend down; launchd owns respawn, not launching dev-backend.sh"
        rm -f "$RESTART_LOCK" 2>/dev/null || true
        return 0
    fi
    log "WARNING backend unreachable and pid dead, restarting via $DEV_BACKEND"
    if [ ! -x "$DEV_BACKEND" ]; then
        log "ERROR dev-backend.sh not executable at $DEV_BACKEND, cannot restart"
        rm -f "$RESTART_LOCK" 2>/dev/null || true
        return 1
    fi
    # Launch the backend detached so this watchdog stays parent of nothing
    # but itself. The watchdog itself stays alive across restarts so a
    # second crash inside the same dev session also gets caught. The
    # launcher lock in dev-backend.sh serializes this invocation against
    # any concurrent manual run.
    YOUROS_NO_WATCHDOG=1 nohup "$DEV_BACKEND" >> "$STATE_DIR/dev-backend.log" 2>&1 &
    log "INFO restart launched, dev-backend.sh pid=$!"
    # Hold the restart lock until uvicorn has had time to bind (up to
    # YOUROS_WATCHDOG_RESTART_WAIT seconds, default 15). Tests set this to a
    # small value so they don't have to wait the full startup window.
    _restart_wait="${YOUROS_WATCHDOG_RESTART_WAIT:-15}"
    _rw=0
    _recovered=0
    while [ "$_rw" -lt "$_restart_wait" ]; do
        if probe_once; then
            _recovered=1
            break
        fi
        sleep 1
        _rw=$((_rw + 1))
    done
    rm -f "$RESTART_LOCK" 2>/dev/null || true
    if [ "$_recovered" = "1" ]; then
        restore_active_port_if_needed
    fi
}

restarts=0
consecutive_pid_alive_failures=0
log "INFO watchdog started, interval=${INTERVAL}s, health=$HEALTH_URL"

while :; do
    # Self-check: exit if PIDFILE now has a different live PID. This catches
    # any ghost watchdog that survived long enough to reach the main loop —
    # once a newer canonical watchdog writes its PID, all ghosts detect it
    # here and exit within one INTERVAL (30 s) rather than running forever.
    _loop_wd=$(cat "$PIDFILE" 2>/dev/null || true)
    if [ -n "$_loop_wd" ] && [ "$_loop_wd" != "$$" ] && kill -0 "$_loop_wd" 2>/dev/null; then
        log "INFO superseded by pid $_loop_wd; exiting to avoid ghost watchdog"
        exit 0
    fi
    sleep "$INTERVAL"
    if probe_once; then
        consecutive_pid_alive_failures=0
        restore_active_port_if_needed
        continue
    fi
    # Three spaced retries absorb the full uvicorn reload window
    # (reload-delay 10.0 means /api/health can be briefly unanswered
    # for up to 10 seconds). Only after three consecutive misses
    # spaced 5 seconds apart do we consider the backend actually down.
    # This removes most of the restart thrash caused by MCP flapping.
    sleep "${YOUROS_WATCHDOG_TRANSIENT_RETRY_SLEEP:-5}" && probe_once && { log "INFO transient miss, recovered on retry"; restore_active_port_if_needed; continue; }
    sleep "${YOUROS_WATCHDOG_TRANSIENT_RETRY_SLEEP:-5}" && probe_once && { log "INFO transient miss, recovered on retry"; restore_active_port_if_needed; continue; }
    sleep "${YOUROS_WATCHDOG_TRANSIENT_RETRY_SLEEP:-5}" && probe_once && { log "INFO transient miss, recovered on retry"; restore_active_port_if_needed; continue; }
    restarts=$((restarts + 1))
    if [ "$restarts" -gt "$MAX_RESTARTS" ]; then
        log "ERROR exceeded max restarts ($MAX_RESTARTS), exiting"
        exit 1
    fi
    restart_backend
    # Give the new uvicorn time to bind before the next probe.
    sleep 5
done
