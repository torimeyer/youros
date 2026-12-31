#!/bin/bash
# Start yourOS
# Usage: ./start.sh

set -e

DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$DIR"

# Data dir honors YOUROS_HOME so `YOUROS_HOME=/tmp/... ./start.sh` runs a
# fully throwaway profile. Defaults to ~/.youros. (The .myos->.youros
# migration block below is owned by a private downstream overlay.)
YDATA="${YOUROS_HOME:-$HOME/.youros}"

# Colors
GREEN='\033[0;32m'
BLUE='\033[0;34m'
NC='\033[0m'

YELLOW='\033[1;33m'

echo -e "${BLUE}Starting yourOS...${NC}"

# Migration: legacy ~/.myos -> $YDATA (one-time, only if $YDATA does not exist yet)
if [ -d "$HOME/.myos" ] && [ ! -d "$YDATA" ]; then
    echo -e "${YELLOW}Migrating configuration from ~/.myos to $YDATA...${NC}"
    mkdir -p "$YDATA"
    rsync -a --ignore-existing "$HOME/.myos/" "$YDATA/"
    echo -e "${GREEN}Migration complete.${NC}"
fi

# Check for updates
# Detect whether launchd is managing the backend (macOS after install).
# When YOUROS_HOME is explicitly set, run an isolated profile instead of
# kickstarting the user's real launchd service.
LAUNCHD_MANAGED=0
if [ "$(uname)" = "Darwin" ] && [ -z "${YOUROS_HOME:-}" ]; then
    _uid=$(id -u)
    if [ -f "$HOME/Library/LaunchAgents/com.youros.backend.plist" ]; then
        LAUNCHD_MANAGED=1
    fi
fi

if [ "$LAUNCHD_MANAGED" = "0" ]; then
    echo "Checking for updates..."
    CURRENT=$(git rev-parse HEAD 2>/dev/null)
    git fetch --quiet origin main 2>/dev/null || true
    LATEST=$(git rev-parse origin/main 2>/dev/null || echo "$CURRENT")

    if [ "$CURRENT" != "$LATEST" ]; then
        if [ -n "$(git status --porcelain 2>/dev/null)" ]; then
            echo -e "${YELLOW}Local edits detected; skipping auto-update to protect your saved changes.${NC}"
        else
            echo -e "${YELLOW}Update available. Updating...${NC}"
            if git pull --ff-only 2>/dev/null; then
                UPDATE_INSTALL_OK=1
                PYTHON_DEPS_UPGRADED=0
                # Reinstall backend deps if requirements changed (explicit && chain
                # so Bash never ignores a failed step inside an if condition).
                if ! (
                    cd "$DIR/api" \
                    && source .venv/bin/activate \
                    && pip install -q --upgrade pip \
                    && pip install -q -r requirements.txt \
                    && { deactivate 2>/dev/null || true; }
                ); then
                    UPDATE_INSTALL_OK=0
                else
                    PYTHON_DEPS_UPGRADED=1
                fi

                # Rebuild frontend only when backend dependency refresh succeeded.
                if [ "$UPDATE_INSTALL_OK" = "1" ]; then
                    if ! (
                        cd "$DIR/app" \
                        && npm install --silent \
                        && npm run build
                    ); then
                        UPDATE_INSTALL_OK=0
                    fi
                fi

                if [ "$UPDATE_INSTALL_OK" = "1" ]; then
                    cd "$DIR"
                    echo -e "${GREEN}Updated to latest version.${NC}"
                else
                    cd "$DIR"
                    if git reset --merge "$CURRENT" 2>/dev/null; then
                        if [ "$PYTHON_DEPS_UPGRADED" = "1" ]; then
                            if ! (
                                cd "$DIR/api" \
                                && source .venv/bin/activate \
                                && pip install -q -r requirements.txt \
                                && { deactivate 2>/dev/null || true; }
                            ); then
                                echo -e "${YELLOW}Warning: could not re-sync Python dependencies for rolled-back version ($CURRENT).${NC}"
                            fi
                        fi
                        echo -e "${YELLOW}Auto-update failed during install/build. Rolled back to previous version ($CURRENT).${NC}"
                    else
                        echo -e "${YELLOW}Auto-update failed during install/build and could not roll back automatically.${NC}"
                    fi
                fi
            else
                echo -e "${YELLOW}Could not auto-update. Continuing with current version ($CURRENT).${NC}"
            fi
        fi
    else
        echo -e "${GREEN}Already up to date.${NC}"
    fi
else
    echo "Updates are handled by 'youros-update'. Skipping auto pull."
fi

# Update ostk if a newer version is available (never downgrade a newer local binary)
if [ -f "$DIR/scripts/lib/install-ostk.sh" ]; then
    # shellcheck disable=SC1091
    . "$DIR/scripts/lib/install-ostk.sh"
fi
if command -v ostk &> /dev/null; then
    echo "Checking ostk..."
    OSTK_CURRENT=$(ostk --version 2>/dev/null | awk '{print $2}' | sed 's/^v//' || echo "unknown")
    OSTK_REPO="os-tack/ostk.ai"
    OSTK_LATEST=$(curl --connect-timeout 5 -m 30 -fsSL "https://api.github.com/repos/${OSTK_REPO}/releases/latest" 2>/dev/null \
        | grep '"tag_name"' | head -1 | cut -d'"' -f4 || echo "")
    OSTK_LATEST_NUM="${OSTK_LATEST#v}"
    if [ -n "$OSTK_LATEST_NUM" ] && ostk_version_lt "$OSTK_CURRENT" "$OSTK_LATEST_NUM"; then
        echo -e "${YELLOW}Updating ostk to ${OSTK_LATEST}...${NC}"
        ARCH=$(uname -m); case "$ARCH" in arm64) ARCH="aarch64" ;; esac
        OS_TAG=$(uname -s); case "$OS_TAG" in Linux) OS_TAG="unknown-linux-musl" ;; Darwin) OS_TAG="apple-darwin" ;; esac
        OSTK_TMP=$(mktemp -d)
        TARBALL="ostk-${OSTK_LATEST_NUM}-${ARCH}-${OS_TAG}.tar.gz"
        if curl --connect-timeout 5 -m 30 -fsSL "https://github.com/${OSTK_REPO}/releases/download/${OSTK_LATEST}/${TARBALL}" \
            -o "$OSTK_TMP/$TARBALL" 2>/dev/null; then
            # Validate the download is actually a gzip file (not an HTML error page)
            if ! ostk_verify_gzip_tarball "$OSTK_TMP/$TARBALL"; then
                echo -e "${YELLOW}Downloaded file is not a valid tarball. Skipping update.${NC}"
            else
                tar -xzf "$OSTK_TMP/$TARBALL" -C "$OSTK_TMP"
                [ -f "$OSTK_TMP/ostk" ] && install -m 755 "$OSTK_TMP/ostk" "$(which ostk)" 2>/dev/null \
                    && echo -e "${GREEN}ostk updated to ${OSTK_LATEST}.${NC}" \
                    || echo -e "${YELLOW}Could not update ostk binary. Continuing.${NC}"
            fi
        else
            echo -e "${YELLOW}Could not download ostk update. Continuing.${NC}"
        fi
        rm -rf "$OSTK_TMP"
    else
        echo -e "${GREEN}ostk is up to date.${NC}"
    fi
    ostk boot 2>/dev/null || true

    # Migrate needles to ~/.youros/needles so tasks survive git pull.
    # If needles is a real directory (not already a symlink), move it
    # outside the repo and replace with a symlink.
    NEEDLES_DIR="$DIR/.ostk/needles"
    SAFE_NEEDLES="$YDATA/needles"
    if [ -d "$NEEDLES_DIR" ] && [ ! -L "$NEEDLES_DIR" ]; then
        mkdir -p "$YDATA"
        if [ -d "$SAFE_NEEDLES" ]; then
            # Merge: copy any files not already in the safe location
            cp -n "$NEEDLES_DIR"/* "$SAFE_NEEDLES/" 2>/dev/null || true
        else
            cp -a "$NEEDLES_DIR" "$SAFE_NEEDLES"
        fi
        rm -rf "$NEEDLES_DIR"
        ln -s "$SAFE_NEEDLES" "$NEEDLES_DIR"
        echo -e "${GREEN}Migrated tasks to ~/.youros/needles (safe from git pull).${NC}"
    elif [ ! -e "$NEEDLES_DIR" ] && [ ! -L "$NEEDLES_DIR" ]; then
        # Fresh install: create the safe dir and symlink
        mkdir -p "$SAFE_NEEDLES"
        ln -s "$SAFE_NEEDLES" "$NEEDLES_DIR"
    fi
else
    echo "ostk not installed. Skipping."
fi

# Run a command with a wall-clock timeout (seconds) portably across Linux and stock macOS.
_run_with_timeout() {
    local secs="$1"
    shift
    if command -v timeout >/dev/null 2>&1; then
        timeout "$secs" "$@"
    elif command -v gtimeout >/dev/null 2>&1; then
        gtimeout "$secs" "$@"
    elif command -v python3 >/dev/null 2>&1; then
        python3 -c '
import subprocess, sys
secs = float(sys.argv[1])
try:
    sys.exit(subprocess.call(sys.argv[2:], timeout=secs))
except subprocess.TimeoutExpired:
    sys.exit(124)
' "$secs" "$@"
    else
        "$@"
    fi
}

# Update Claude Code if a newer version is available (best-effort, 15s timeout)
if command -v claude &> /dev/null; then
    echo "Checking Claude Code..."
    _run_with_timeout 15 npm update -g @anthropic-ai/claude-code --silent 2>/dev/null \
        && echo -e "${GREEN}Claude Code is up to date.${NC}" \
        || echo -e "${YELLOW}Could not check Claude Code updates. Continuing.${NC}"
else
    echo "Claude Code not installed. Skipping."
fi

# Update Gemini CLI if a newer version is available (best-effort, 15s timeout)
if command -v gemini &> /dev/null; then
    echo "Checking Gemini CLI..."
    _run_with_timeout 15 npm update -g @google/gemini-cli --silent 2>/dev/null \
        && echo -e "${GREEN}Gemini CLI is up to date.${NC}" \
        || echo -e "${YELLOW}Could not check Gemini CLI updates. Continuing.${NC}"
else
    echo "Gemini CLI not installed. Skipping."
fi

# Check if frontend is built
if [ ! -f "$DIR/app/dist/index.html" ]; then
    echo "Building the frontend (first time only)..."
    cd "$DIR/app"
    npm run build
    cd "$DIR"
fi

# Start the API server (serves both API and frontend)
cd "$DIR/api"
if [ ! -f .venv/bin/activate ]; then
    echo "Python environment not found. Run install.sh first."
    exit 1
fi
source .venv/bin/activate

# Auto-detect scheme (same logic as scripts/api-probe.sh →1338)
if [ -f "$YDATA/localhost.key" ] && [ -f "$YDATA/localhost.crt" ]; then
    LAUNCH_URL="https://localhost:8000"
else
    LAUNCH_URL="http://localhost:8000"
fi

echo -e "${GREEN}yourOS is starting at ${LAUNCH_URL}${NC}"

if [ "$LAUNCHD_MANAGED" = "1" ]; then
    # launchd owns the backend. Kickstart both agents so they come up
    # immediately without waiting for the next login, then open the browser.
    echo "Backend is managed by launchd (auto-restart on crash)."
    _uid=$(id -u)
    for label in com.youros.backend com.youros.watchdog; do
        plist="$HOME/Library/LaunchAgents/${label}.plist"
        if ! launchctl print "gui/${_uid}/${label}" >/dev/null 2>&1; then
            launchctl bootstrap "gui/${_uid}" "$plist" 2>/dev/null || true
        else
            launchctl kickstart -k "gui/${_uid}/${label}" 2>/dev/null || \
                launchctl start "$label" 2>/dev/null || true
        fi
    done

    # Give uvicorn a moment to bind before opening the browser.
    sleep 2
    open "${LAUNCH_URL}" 2>/dev/null || xdg-open "${LAUNCH_URL}" 2>/dev/null || true
    echo "Browser opened. yourOS is running. Use 'youros-update' to update."
    exit 0
fi

echo "Keep this window open while using yourOS. Press Ctrl+C to stop."

# Open the browser after a brief delay
if [[ "$(uname)" == "Darwin" ]]; then
    (sleep 2 && open "${LAUNCH_URL}") &
else
    (sleep 2 && xdg-open "${LAUNCH_URL}" 2>/dev/null) &
fi

# Load local env overrides (e.g. GOOGLE_CLIENT_ID for OAuth) if present.
if [ -f "$YDATA/.env" ]; then
    set -a
    source "$YDATA/.env"
    set +a
fi

export MYOS_ENV="${MYOS_ENV:-production}"

# Production server runs without --reload so macOS indexers, test runs, and
# background agent edits never restart the live process mid-request. For dev
# hot-reload, use scripts/dev-backend.sh.

# Pass SSL args to uvicorn when self-signed certs are present, so the
# https://localhost:8000 launch URL above actually serves TLS. Mirrors
# scripts/dev-backend.sh so the two launchers do not drift again.
SSL_KEY="$YDATA/localhost.key"
SSL_CERT="$YDATA/localhost.crt"
SSL_ARGS=""
if [ -f "$SSL_KEY" ] && [ -f "$SSL_CERT" ]; then
    SSL_ARGS="--ssl-keyfile $SSL_KEY --ssl-certfile $SSL_CERT"
    echo "SSL enabled (self-signed cert at $SSL_CERT)"
fi
exec uvicorn main:app \
    --host 127.0.0.1 \
    --port 8000 \
    --workers 1 \
    --no-access-log \
    $SSL_ARGS
