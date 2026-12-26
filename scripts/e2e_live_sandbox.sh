#!/usr/bin/env bash
# Start a private copy of yourOS and run a command against it.
#
# The live checks create, rename, clear and delete things. They must never do
# that to the app you actually use, so this script gives them their own:
#   - code:  a copy of the working files (saved or not) in a temp folder
#   - data:  an empty home folder, so no chats, settings, tasks, Google
#            sign-in or saved keys are within reach
#   - port:  a free one, so the app on port 8000 is left alone
#   - chat:  practice replies (YOUROS_MOCK_LLM), so no real AI usage
# Everything is stopped and removed at the end, pass or fail.
#
# Usage: scripts/e2e_live_sandbox.sh <command> [args...]
#   The command runs inside the copy with API_PORT, FRONTEND_PORT, HOME,
#   YOUROS_HOME and YOUROS_SMOKE_SANDBOX set.
#   KEEP_SANDBOX=1 leaves the folder behind for a look around.

set -euo pipefail

if [ $# -eq 0 ]; then
    echo "usage: $0 <command> [args...]" >&2
    exit 2
fi

SOURCE_DIR="$(cd "$(dirname "$0")/.." && pwd)"
VENV="$(cd "$SOURCE_DIR/api/.venv" 2>/dev/null && pwd -P)" || {
    echo "api/.venv is missing. Run install.sh first." >&2; exit 1; }
MODULES="$(cd "$SOURCE_DIR/app/node_modules" 2>/dev/null && pwd -P)" || {
    echo "app/node_modules is missing. Run npm install in app/ first." >&2; exit 1; }

BOX="$(mktemp -d "/tmp/youros-sandbox.XXXXXX")"
BOX="$(cd "$BOX" && pwd -P)"
REPO="$BOX/repo"
BOX_HOME="$BOX/home"
SERVER_LOG="$BOX/server.log"
SERVER_PID=""

cleanup() {
    local rc=$?
    trap - EXIT INT TERM HUP
    if [ -n "$SERVER_PID" ]; then
        kill "$SERVER_PID" 2>/dev/null || true
        wait "$SERVER_PID" 2>/dev/null || true
    fi
    # Anything the app started carries this one-off folder name in its command.
    pkill -TERM -f "$BOX" 2>/dev/null || true
    sleep 1
    pkill -KILL -f "$BOX" 2>/dev/null || true
    if [ "${KEEP_SANDBOX:-0}" = "1" ]; then
        echo "Sandbox kept at $BOX"
    else
        rm -rf "$BOX" 2>/dev/null || { sleep 1; rm -rf "$BOX" 2>/dev/null || true; }
    fi
    exit "$rc"
}
trap cleanup EXIT
trap 'exit 130' INT TERM HUP

# --- Code -------------------------------------------------------------------
mkdir -p "$REPO" "$BOX_HOME/.youros" "$BOX/bin"
(
    cd "$SOURCE_DIR"
    git ls-files -z --cached --others --exclude-standard \
        | while IFS= read -r -d '' f; do
            case "$f" in .agents/*|.codex/*|test-results/*|.env|*/.env) continue ;; esac
            if [ -f "$f" ] && [ ! -L "$f" ]; then printf '%s\0' "$f"; fi
          done \
        | tar --null -T - -cf -
) | tar -xf - -C "$REPO"
ln -s "$VENV" "$REPO/api/.venv"
ln -s "$MODULES" "$REPO/app/node_modules"

# Verify the copied repo and disposable home contain zero symlinks into ~/.youros or personal data.
"$VENV/bin/python" - "$REPO" "$BOX_HOME" "$BOX" "$VENV" "$MODULES" <<'PY'
import os
import sys
from pathlib import Path

repo = Path(sys.argv[1]).resolve()
box_home = Path(sys.argv[2]).resolve()
box = Path(sys.argv[3]).resolve()
allowed = {Path(sys.argv[4]).resolve(), Path(sys.argv[5]).resolve()}
real_youros = (Path(os.path.expanduser("~")) / ".youros").resolve()

bad = []
for root in (repo, box_home):
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        for name in dirnames + filenames:
            p = Path(dirpath) / name
            if p.is_symlink():
                target = p.resolve()
                if target in allowed:
                    continue
                if target == box or box in target.parents:
                    continue
                if target == real_youros or real_youros in target.parents:
                    bad.append(f"{p} -> {target} (points into ~/.youros)")
                else:
                    bad.append(f"{p} -> {target} (unexpected external symlink)")
if bad:
    print("Sandbox isolation check failed; found external symlinks:\n" + "\n".join(bad), file=sys.stderr)
    sys.exit(1)
PY

# --- Tools ------------------------------------------------------------------
# A clean environment: none of your keys or settings are passed along.
# The browser helper keeps its downloaded browser in your real home folder, and
# touches nothing else there, so it alone is pointed back at it.
TOKEN="$("$VENV/bin/python" -c 'import secrets; print(secrets.token_hex(16))')"
mkdir "$BOX/tmp"
if BROWSER="$(command -v agent-browser)"; then
    ln -s "$BROWSER" "$BOX/bin/agent-browser"
fi
cat > "$BOX/bin/claude" <<'STUB'
#!/bin/sh
# Stand-in used by the live checks: a run takes a while, anything else
# (version, sign-in status) answers "not set up" straight away.
case " $* " in
    *" -p "*|*" --print "*) exec sleep 20 ;;
    *) exit 1 ;;
esac
STUB
chmod +x "$BOX/bin/claude"

PORT="$("$VENV/bin/python" -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1])')"
OSTK_DIR="$(dirname "$(command -v ostk 2>/dev/null || echo /usr/bin/env)")"
NODE_DIR="$(dirname "$(command -v node)")"
BOX_ENV=(
    env -i
    "HOME=$BOX_HOME" "YOUROS_HOME=$BOX_HOME/.youros" "YOUROS_BIN_DIR=$BOX/bin"
    "PATH=$BOX/bin:$VENV/bin:$OSTK_DIR:$NODE_DIR:/usr/bin:/bin:/usr/sbin:/sbin"
    "TMPDIR=$BOX/tmp" "YOUROS_SMOKE_TOKEN=$TOKEN"
    "AGENT_BROWSER_EXECUTABLE_PATH=${AGENT_BROWSER_EXECUTABLE_PATH:-/Applications/Google Chrome.app/Contents/MacOS/Google Chrome}" "LANG=${LANG:-en_US.UTF-8}" "TERM=${TERM:-dumb}" "USER=${USER:-youros}"
    "GIT_AUTHOR_NAME=yourOS check" "GIT_AUTHOR_EMAIL=check@example.com"
    "GIT_COMMITTER_NAME=yourOS check" "GIT_COMMITTER_EMAIL=check@example.com"
    "API_PORT=$PORT" "FRONTEND_PORT=$PORT" "FRONTEND_URL=http://localhost:$PORT"
    "CORS_ALLOWED_ORIGINS=http://localhost:$PORT,http://127.0.0.1:$PORT"
    "RELEASE_MODE=1" "YOUROS_MOCK_LLM=1" "YOUROS_NO_WATCHDOG=1" "MYOS_NO_SWEEP=1" "MYOS_REAPER_ENABLED=0"
    "YOUROS_SMOKE_SANDBOX=$BOX"
)

cd "$REPO"
echo '{"onboarded": true, "os_name": "smoke-check"}' > "$BOX_HOME/.youros/settings.json"
"${BOX_ENV[@]}" sh -c '
    set -e
    git init -q -b main .
    git add -A
    git commit -q --no-verify -m "copy for the live checks"
    if command -v ostk >/dev/null; then ostk init </dev/null; fi
' > "$BOX/setup.log" 2>&1 || { cat "$BOX/setup.log" >&2; exit 1; }

# --- App --------------------------------------------------------------------
# The built pages are what people get from start.sh, so check those.
(cd app && "${BOX_ENV[@]}" node node_modules/vite/bin/vite.js build) > "$BOX/build.log" 2>&1 || {
    echo "The app build failed:" >&2; tail -40 "$BOX/build.log" >&2; exit 1; }

echo "$TOKEN" > app/dist/smoke-identity.txt
(cd api && exec "${BOX_ENV[@]}" "$VENV/bin/python" -m uvicorn main:app \
    --host 127.0.0.1 --port "$PORT" --no-access-log) > "$SERVER_LOG" 2>&1 < /dev/null &
SERVER_PID=$!

ready=0
for _ in $(seq 1 60); do
    if curl -fsS --connect-timeout 1 -m 3 "http://127.0.0.1:$PORT/api/settings" > /dev/null 2>&1; then
        ready=1; break
    fi
    kill -0 "$SERVER_PID" 2>/dev/null || break
    sleep 0.5
done
if [ "$ready" != "1" ]; then
    echo "The sandboxed app never started. Last lines of its log:" >&2
    tail -40 "$SERVER_LOG" >&2
    exit 1
fi
echo "Private copy running on port $PORT. Your own data is not touched."

rc=0
"${BOX_ENV[@]}" "$@" || rc=$?
if [ "$rc" -ne 0 ]; then
    echo "Last lines of the sandboxed app's log:"
    tail -15 "$SERVER_LOG"
fi
exit "$rc"
