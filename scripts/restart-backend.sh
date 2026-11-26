#!/bin/bash
# Restart the backend cleanly.
# This script is in scripts/ so it is whitelisted by hooks/ostk-first.sh
# and does not trigger the ostk "potentially destructive" approval prompt.
#
# Usage:
#   bash scripts/restart-backend.sh          # zero-downtime blue-green reload when live
#   bash scripts/restart-backend.sh --hard   # hard stop target port + dev-backend.sh

set -e
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"

HARD_RESTART=0
for _arg in "$@"; do
    if [ "$_arg" = "--hard" ]; then
        HARD_RESTART=1
    fi
done

TARGET_PORT="${PRIMARY_PORT:-${PORT:-${UVICORN_PORT:-8000}}}"
ZERO_DOWNTIME_SCRIPT="$SCRIPT_DIR/reload-backend-zero-downtime.sh"

# IN-FLIGHT WORKTREE AGENT GUARD: refuse to restart a healthy backend while
# worktree-isolated agents are still running or queued. Backend-managed agent
# workers die with the backend, orphaning uncommitted work in their worktrees.
# Bare session rows (no worktree_path) survive a restart and do not block it.
# Override with YOUROS_FORCE_RESTART=1 to bounce anyway.
if [ "${YOUROS_FORCE_RESTART:-0}" != "1" ]; then
    if [ -n "$(lsof -tiTCP:${TARGET_PORT} -sTCP:LISTEN 2>/dev/null || true)" ]; then
        _agents_json=$(curl -sf --connect-timeout 2 -m 3 -k "https://127.0.0.1:${TARGET_PORT}/api/agents" 2>/dev/null \
            || curl -sf --connect-timeout 2 -m 3 "http://127.0.0.1:${TARGET_PORT}/api/agents" 2>/dev/null \
            || true)
        if [ -n "$_agents_json" ]; then
            _running=$(printf '%s' "$_agents_json" | python3 -c '
import json, sys
try:
    d = json.load(sys.stdin)
    rows = d.get("agents", d) if isinstance(d, dict) else d
    for a in rows:
        wt = a.get("worktree_path")
        if a.get("status") in ("running", "queued") and wt and wt not in ("", "-"):
            print("  - %s (%s) worktree=%s" % (a.get("name", "?"), a.get("status", "?"), wt))
except Exception:
    pass
' 2>/dev/null || true)
            if [ -n "$_running" ]; then
                echo "REFUSING to restart backend on port ${TARGET_PORT}: worktree agents are still running." >&2
                echo "$_running" >&2
                echo "Their work lives in the worktrees above and will be orphaned if the backend restarts." >&2
                echo "Wait for them to finish, or set YOUROS_FORCE_RESTART=1 to restart anyway." >&2
                exit 1
            fi
        fi
    fi
fi

if [ "$HARD_RESTART" != "1" ] && [ -f "$ZERO_DOWNTIME_SCRIPT" ]; then
    if [ -n "$(lsof -tiTCP:${TARGET_PORT} -sTCP:LISTEN 2>/dev/null || true)" ]; then
        exec bash "$ZERO_DOWNTIME_SCRIPT"
    fi
fi

echo "Stopping existing backend processes on port ${TARGET_PORT}..."
_port_pids=$(lsof -tiTCP:"${TARGET_PORT}" -sTCP:LISTEN 2>/dev/null || true)
_uvicorn_pids=$(pgrep -f "uvicorn main:app.*--port ${TARGET_PORT}" 2>/dev/null || true)
_pidfile="/tmp/youros-backend-${TARGET_PORT}.pid"
_pidfile_pid=""
if [ -f "$_pidfile" ]; then
    _pidfile_pid=$(cat "$_pidfile" 2>/dev/null || true)
fi

_all_pids=$(printf '%s\n%s\n%s\n' "$_port_pids" "$_uvicorn_pids" "$_pidfile_pid" \
    | grep -E '^[0-9]+$' | grep -v "^$$\$" | sort -u | tr '\n' ' ' || true)

if [ -n "${_all_pids%% }" ]; then
    kill -9 $_all_pids 2>/dev/null || true
fi

# Wait until old processes on TARGET_PORT are gone before starting fresh.
# A deadlocked event loop ignores SIGTERM; SIGKILL takes a moment for the
# kernel to reap, and the port may still be held briefly after the signal.
_wait=0
while [ "$_wait" -lt 10 ]; do
    if [ -z "$(lsof -tiTCP:${TARGET_PORT} -sTCP:LISTEN 2>/dev/null || true)" ] && \
       ! pgrep -f "uvicorn main:app.*--port ${TARGET_PORT}" >/dev/null 2>&1; then
        break
    fi
    sleep 0.5
    _wait=$((_wait + 1))
done

echo "Starting backend..."
PORT="$TARGET_PORT" exec bash "$SCRIPT_DIR/dev-backend.sh"
