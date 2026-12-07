#!/usr/bin/env bash
# Stop yourOS cleanly.
#
# Ctrl+C in the terminal that started ./start.sh only kills the shell
# running uvicorn. scripts/dev-backend.sh pairs uvicorn with
# backend_watchdog.sh, and the watchdog traps SIGTERM and re-spawns
# uvicorn, so a naive `kill` won't free port 8000. This script kills
# the watchdog FIRST (with SIGKILL so the trap can't save it), then
# the uvicorn worker, then any Vite dev server. Only this instance's own
# processes are touched (see own_watchdog_pids).
#
# Usage:
#   ./scripts/stop.sh
#
# Environment:
#   PORT / UVICORN_PORT  backend port (default 8000)
#   VITE_PORT            frontend dev port (default 3010)

set -u

# Every pidfile this script reads lives under STATE_DIR, the same folder the
# watchdog uses (YOUROS_WATCHDOG_STATE_DIR, default /tmp). Tests point it at a
# throwaway folder so they can never reach the live stack.
STATE_DIR="${YOUROS_WATCHDOG_STATE_DIR:-/tmp}"
WATCHDOG_PIDFILE="${YOUROS_WATCHDOG_PIDFILE:-$STATE_DIR/youros-backend-watchdog.pid}"
WATCHDOG_MEMBERS="${WATCHDOG_PIDFILE}.members"

UVICORN_PORT="${PORT:-${UVICORN_PORT:-8000}}"
VITE_PORT="${VITE_PORT:-3010}"

kill_pids() {
    local sig="$1"; shift
    local pids=("$@")
    [ "${#pids[@]}" -eq 0 ] && return 0
    kill "-$sig" "${pids[@]}" 2>/dev/null || true
}

pids_on_port() {
    lsof -tiTCP:"$1" -sTCP:LISTEN 2>/dev/null || true
}

# On macOS after install, the backend and watchdog are launchd agents
# (com.youros.backend + com.youros.watchdog). KeepAlive=true means a plain
# kill will cause launchd to respawn them immediately. Use launchctl
# bootout first so launchd knows we want them stopped.
# The launchd agents belong to the real install, so they are only touched when
# the state folder is the default one (not a throwaway test folder).
if [ "$(uname)" = "Darwin" ] && [ -z "${YOUROS_WATCHDOG_STATE_DIR:-}" ]; then
    USER_UID=$(id -u)
    for label in com.youros.watchdog com.youros.backend; do
        if launchctl print "gui/${USER_UID}/${label}" >/dev/null 2>&1; then
            echo "Stopping launchd agent: $label"
            launchctl bootout "gui/${USER_UID}/${label}" 2>/dev/null || true
            sleep 0.3
        fi
    done
fi

# Watchdogs that belong to THIS instance: the pid in the pidfile plus every pid
# in the members file, each still alive and still a backend_watchdog.sh process
# (guards against pid reuse). Nothing is found by scanning the process list by
# name, because that cannot tell instances apart and would hit other checkouts.
own_watchdog_pids() {
    local pid cmd
    for pid in $( { cat "$WATCHDOG_PIDFILE" 2>/dev/null; cat "$WATCHDOG_MEMBERS" 2>/dev/null; } | sort -u); do
        case "$pid" in ''|*[!0-9]*) continue ;; esac
        kill -0 "$pid" 2>/dev/null || continue
        cmd=$(ps -o command= -p "$pid" 2>/dev/null || true)
        printf '%s\n' "$cmd" | grep -Eq '(^|/| )backend_watchdog\.sh( |$)' || continue
        echo "$pid"
    done
}

# 1. Watchdog (dev mode or non-launchd). It traps SIGTERM and respawns
#    uvicorn, so send SIGKILL.
watchdog_pids=$(own_watchdog_pids)
if [ -n "$watchdog_pids" ]; then
    echo "Stopping backend watchdog: $watchdog_pids"
    # shellcheck disable=SC2086
    kill_pids 9 $watchdog_pids
    sleep 0.3
fi

# 2. Uvicorn on the backend port.
backend_pids=$(pids_on_port "$UVICORN_PORT")
if [ -n "$backend_pids" ]; then
    echo "Stopping backend on port $UVICORN_PORT: $backend_pids"
    # shellcheck disable=SC2086
    kill_pids TERM $backend_pids
    sleep 0.5
    still=$(pids_on_port "$UVICORN_PORT")
    if [ -n "$still" ]; then
        # shellcheck disable=SC2086
        kill_pids 9 $still
        sleep 0.2
    fi
fi

# 3. Vite dev server on the frontend port.
vite_pids=$(pids_on_port "$VITE_PORT")
if [ -n "$vite_pids" ]; then
    echo "Stopping frontend on port $VITE_PORT: $vite_pids"
    # shellcheck disable=SC2086
    kill_pids TERM $vite_pids
    sleep 0.3
    still=$(pids_on_port "$VITE_PORT")
    if [ -n "$still" ]; then
        # shellcheck disable=SC2086
        kill_pids 9 $still
    fi
fi

# 4. Clean up stale pid files so the next start isn't confused.
rm -f "$STATE_DIR/youros-backend-${UVICORN_PORT}.pid" "$WATCHDOG_PIDFILE" "$WATCHDOG_MEMBERS" 2>/dev/null || true

# 5. Report final state.
if [ -z "$(pids_on_port "$UVICORN_PORT")" ] && \
   [ -z "$(pids_on_port "$VITE_PORT")" ] && \
   [ -z "$(own_watchdog_pids)" ]; then
    echo "yourOS stopped."
    exit 0
else
    echo "Warning: something is still listening; re-run to retry." >&2
    exit 1
fi
