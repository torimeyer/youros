#!/bin/bash
# yourOS safe updater.
# Usage: ./update.sh (from inside the repo)
#
# This script updates yourOS without ever touching your settings, chat
# history, labels, or tasks. Your data lives in ~/.youros/ and the update
# process never writes there. See the project README for the full story.

set -e

# Colors
RED='\033[0;31m'
GREEN='\033[0;32m'
BLUE='\033[0;34m'
YELLOW='\033[1;33m'
NC='\033[0m'

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$SCRIPT_DIR"

echo ""
echo -e "${BLUE}=== yourOS Safe Update ===${NC}"
echo ""

# --- Make sure we are in a yourOS repo ---

if [ ! -f "$SCRIPT_DIR/install.sh" ] || [ ! -d "$SCRIPT_DIR/api" ] || [ ! -d "$SCRIPT_DIR/app" ]; then
    echo -e "${RED}This does not look like a yourOS folder.${NC}"
    echo "Run ./update.sh from inside your yourOS folder (usually ~/youros)."
    exit 1
fi

# --- Show what the user already has in ~/.youros/ so they can compare ---

if [ -d "$HOME/.youros" ]; then
    echo "Your personal data lives here and will NOT be touched:"
    echo ""
    ls -la "$HOME/.youros/" 2>/dev/null | tail -n +2 | sed 's/^/  /'
    echo ""
fi

# --- Check the current state of the repo ---

echo "Checking for new updates..."
git fetch 2>/dev/null || {
    echo -e "${YELLOW}Could not reach GitHub. Check your internet connection and try again.${NC}"
    exit 1
}

LOCAL=$(git rev-parse HEAD 2>/dev/null)
# Preserve the pre-pull commit so rollback on smoke failure returns to the
# version that was actually running before this update.
LOCAL_BEFORE="$LOCAL"
REMOTE=$(git rev-parse @{u} 2>/dev/null || echo "")

if [ -z "$REMOTE" ]; then
    echo -e "${YELLOW}Could not compare with the remote. Skipping the update step.${NC}"
    echo "You can still re-run the installer if you want:"
    echo "  ./install.sh"
    exit 0
fi

if [ "$LOCAL" = "$REMOTE" ]; then
    echo -e "${GREEN}Already up to date.${NC}"
    NEED_PULL=0
else
    # Show what is new.
    echo ""
    echo -e "${BLUE}New changes since your last update:${NC}"
    echo ""
    git log --oneline --no-decorate "$LOCAL..$REMOTE" | head -20 | sed 's/^/  /'
    echo ""
    NEED_PULL=1
fi

# --- Handle any uncommitted changes on this computer ---

STASHED=0
STASH_SHA=""
if [ -n "$(git status --porcelain 2>/dev/null)" ]; then
    echo -e "${YELLOW}You have unsaved code changes on this computer.${NC}"
    echo ""
    echo "The updater will tuck them into a safe pocket so the update can"
    echo "run cleanly, then put them back automatically when the update is done."
    echo ""
    read -p "Is that OK? [y/N] " -n 1 -r
    echo ""
    if [[ ! $REPLY =~ ^[Yy]$ ]]; then
        echo "Update cancelled. Your files are unchanged."
        exit 0
    fi
    PRE_STASH_SHA="$(git rev-parse -q --verify refs/stash 2>/dev/null || true)"
    STASH_MSG="youros safe-update auto stash $(date +%Y-%m-%d_%H:%M:%S)"
    if ! git stash push -u -m "$STASH_MSG" 2>&1; then
        echo -e "${RED}Could not tuck away your changes. Update cancelled.${NC}"
        exit 1
    fi
    STASH_SHA="$(git rev-parse -q --verify refs/stash 2>/dev/null || true)"
    if [ -n "$STASH_SHA" ] && [ "$STASH_SHA" != "$PRE_STASH_SHA" ]; then
        STASHED=1
        echo -e "${GREEN}Your changes are safely tucked away.${NC}"
        echo ""
    fi
fi

restore_stash_safely() {
    local STASH_REF=""
    if [ -n "$STASH_SHA" ]; then
        STASH_REF=$(git stash list --format='%H %gd' 2>/dev/null | awk -v sha="$STASH_SHA" '$1 == sha { print $2; exit }')
    fi
    if [ -z "$STASH_REF" ]; then
        local CURRENT_STASH_SHA
        CURRENT_STASH_SHA="$(git rev-parse -q --verify refs/stash 2>/dev/null || true)"
        echo -e "${YELLOW}Expected git stash entry was not found (expected ${STASH_SHA:-none}, top is ${CURRENT_STASH_SHA:-none}).${NC}"
        echo "Leaving your git stash untouched. Inspect with: git stash list"
        return 0
    fi

    echo "Restoring your tucked-away changes..."
    if git stash pop "$STASH_REF" 2>/dev/null; then
        echo -e "${GREEN}Your changes have been restored.${NC}"
        return 0
    fi

    # The pop conflicted (for example, the update changed or added a file that
    # overlaps with your stashed changes or untracked files). Save a patch first,
    # clear ONLY the unmerged conflicted files (never wiping newer uncommitted
    # edits in other files), and ALWAYS keep the stash intact so saved edits are
    # never dropped.
    local BACKUP UNTRACKED_IN_STASH UNMERGED_FILES conflict_file
    BACKUP="$HOME/youros-stash-backup-$(date +%Y-%m-%d_%H:%M:%S).patch"
    git stash show -p --include-untracked "$STASH_REF" > "$BACKUP" 2>/dev/null || git stash show -p "$STASH_REF" > "$BACKUP" 2>/dev/null || true
    UNTRACKED_IN_STASH=$(git ls-tree -r --name-only "${STASH_REF}^3" 2>/dev/null || true)
    UNMERGED_FILES=$(git diff --name-only --diff-filter=U 2>/dev/null || true)
    if [ -n "$UNMERGED_FILES" ]; then
        while IFS= read -r conflict_file; do
            [ -n "$conflict_file" ] || continue
            git reset -q HEAD -- "$conflict_file" 2>/dev/null || true
            if git cat-file -e "HEAD:$conflict_file" 2>/dev/null; then
                git checkout HEAD -- "$conflict_file" 2>/dev/null || true
            else
                rm -f -- "$conflict_file" 2>/dev/null || true
            fi
        done <<< "$UNMERGED_FILES"
    fi

    echo -e "${YELLOW}Your tucked-away changes could not be restored cleanly${NC}"
    echo "because some of them overlap with files the update changed or added."
    echo ""
    echo "Your stash was kept intact (not dropped) so none of your saved edits were lost."
    if [ -n "$UNTRACKED_IN_STASH" ]; then
        echo "Untracked files in your stash:"
        echo "$UNTRACKED_IN_STASH" | sed 's/^/  /'
        echo ""
    fi
    echo "A patch copy was also saved to:"
    echo "  $BACKUP"
    echo ""
    echo "To inspect or recover your files:"
    echo "  git stash list"
    echo "  git stash show -p --include-untracked"
    if [ -n "$UNTRACKED_IN_STASH" ]; then
        echo "  git checkout '${STASH_REF}^3' -- <file>"
    fi
    echo "  git stash apply"
}

rollback_failed_update() {
    local REASON="$1"
    local REINSTALL="${2:-1}"
    local ROLLBACK_OK=1

    echo -e "${RED}${REASON}.${NC}"
    if [ -n "$LOCAL_BEFORE" ] && [ "$(git rev-parse HEAD 2>/dev/null || true)" != "$LOCAL_BEFORE" ]; then
        echo -e "${YELLOW}Rolling back to previous version ($LOCAL_BEFORE)...${NC}"
        # Never run git reset --hard over uncommitted tracked or untracked edits:
        # preserve any working-tree changes in a safety stash first.
        if [ -n "$(git status --porcelain 2>/dev/null)" ]; then
            local PRE_RB_STASH_SHA RB_STASH_SHA RB_STASH_MSG
            PRE_RB_STASH_SHA="$(git rev-parse -q --verify refs/stash 2>/dev/null || true)"
            RB_STASH_MSG="youros-rollback-safety-$(date +%Y-%m-%d_%H:%M:%S)"
            if git stash push -u -m "$RB_STASH_MSG" 2>&1; then
                RB_STASH_SHA="$(git rev-parse -q --verify refs/stash 2>/dev/null || true)"
                if [ -n "$RB_STASH_SHA" ] && [ "$RB_STASH_SHA" != "$PRE_RB_STASH_SHA" ]; then
                    echo -e "${YELLOW}Saved uncommitted working-tree changes to git stash ($RB_STASH_MSG) before rollback.${NC}"
                fi
            else
                echo -e "${RED}Could not safely stash uncommitted changes before rollback. Skipping git reset to protect your edits.${NC}"
                ROLLBACK_OK=0
            fi
        fi

        if [ "$ROLLBACK_OK" -eq 1 ]; then
            if git reset --hard "$LOCAL_BEFORE" 2>&1; then
                if [ "$REINSTALL" -eq 1 ]; then
                    echo "Reinstalling previous version..."
                    if ! bash "$SCRIPT_DIR/install.sh"; then
                        echo -e "${YELLOW}Warning: reinstalling the previous version reported an error.${NC}"
                        ROLLBACK_OK=0
                    fi
                fi
                # Restart launchd agents so they pick up the rolled-back code (skip isolated profiles).
                if [ "$(uname)" = "Darwin" ] && [ -z "${YOUROS_HOME:-}" ]; then
                    _uid=$(id -u)
                    for label in com.youros.backend com.youros.watchdog; do
                        launchctl kickstart -k "gui/${_uid}/${label}" 2>/dev/null || true
                    done
                fi
            else
                echo -e "${RED}Rollback to $LOCAL_BEFORE failed. Run 'git status' to inspect your repo.${NC}"
                ROLLBACK_OK=0
            fi
        fi
    fi

    if [ "$STASHED" -eq 1 ]; then
        echo ""
        restore_stash_safely
    fi

    if [ "$ROLLBACK_OK" -eq 1 ]; then
        echo -e "${RED}Update failed and was rolled back to $LOCAL_BEFORE. Your data is safe in ~/.youros/.${NC}"
    else
        echo -e "${RED}Update failed and rollback needs attention. Your data is safe in ~/.youros/.${NC}"
    fi
}

# --- Pull the latest version ---

if [ "$NEED_PULL" -eq 1 ]; then
    read -p "Pull these changes now? [Y/n] " -n 1 -r
    echo ""
    if [[ $REPLY =~ ^[Nn]$ ]]; then
        echo "Update cancelled. Your files are unchanged."
        if [ "$STASHED" -eq 1 ]; then
            restore_stash_safely
        fi
        exit 0
    fi

    echo ""
    echo "Pulling..."
    if ! git pull --ff-only 2>&1; then
        echo -e "${RED}Could not pull cleanly.${NC}"
        echo "See the project README for what to do next."
        if [ "$STASHED" -eq 1 ]; then
            echo ""
            restore_stash_safely
        fi
        exit 1
    fi
    echo -e "${GREEN}Latest version downloaded.${NC}"
    echo ""
fi

# --- Shared ostk helpers and portable timeout runner ---

if [ -f "$SCRIPT_DIR/scripts/lib/install-ostk.sh" ]; then
    # shellcheck disable=SC1091
    . "$SCRIPT_DIR/scripts/lib/install-ostk.sh"
fi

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

# --- Upgrade ostk binary if a newer version is available ---

upgrade_ostk() {
    if ! command -v ostk &> /dev/null; then
        echo "ostk is not installed. Run ./install.sh to set it up."
        return 0
    fi

    CURRENT_VERSION=$(ostk --version 2>/dev/null | awk '{print $2}' | sed 's/^v//')
    if [ -z "$CURRENT_VERSION" ]; then
        echo -e "${YELLOW}Could not read installed ostk version. Skipping upgrade check.${NC}"
        return 0
    fi

    echo "Checking for ostk upgrades (installed: $CURRENT_VERSION)..."

    LATEST_TAG=$(curl --connect-timeout 5 -m 30 -fsSL "https://api.github.com/repos/os-tack/ostk.ai/releases/latest" \
        2>/dev/null | grep '"tag_name"' | head -1 | cut -d'"' -f4 || true)

    if [ -z "$LATEST_TAG" ]; then
        echo -e "${YELLOW}Could not reach GitHub to check for ostk updates. Skipping.${NC}"
        return 0
    fi

    LATEST_VERSION=$(echo "$LATEST_TAG" | sed 's/^v//')

    if [ "$CURRENT_VERSION" = "$LATEST_VERSION" ]; then
        echo -e "${GREEN}ostk is already on the latest version ($CURRENT_VERSION).${NC}"
        return 0
    fi

    if ! ostk_version_lt "$CURRENT_VERSION" "$LATEST_VERSION"; then
        echo -e "${GREEN}ostk is up to date ($CURRENT_VERSION).${NC}"
        return 0
    fi

    echo -e "${BLUE}Upgrading ostk from $CURRENT_VERSION to $LATEST_VERSION...${NC}"

    OSTK_BIN_DIR="$HOME/.local/bin"
    mkdir -p "$OSTK_BIN_DIR"

    ARCH=$(uname -m)
    case "$ARCH" in
        arm64) ARCH="aarch64" ;;
    esac

    OS_TAG=$(uname -s)
    case "$OS_TAG" in
        Linux)  OS_TAG="unknown-linux-musl" ;;
        Darwin) OS_TAG="apple-darwin" ;;
        *)
            echo -e "${YELLOW}Unsupported OS for ostk upgrade. Skipping.${NC}"
            return 0
            ;;
    esac

    PLATFORM="${ARCH}-${OS_TAG}"
    OSTK_REPO="os-tack/ostk.ai"
    TARBALL="ostk-${LATEST_VERSION}-${PLATFORM}.tar.gz"
    OSTK_URL="https://github.com/${OSTK_REPO}/releases/download/${LATEST_TAG}/${TARBALL}"
    OSTK_TMP=$(mktemp -d)

    if curl --connect-timeout 5 -m 30 -fsSL "$OSTK_URL" -o "$OSTK_TMP/$TARBALL" 2>/dev/null; then
        if ! ostk_verify_gzip_tarball "$OSTK_TMP/$TARBALL"; then
            echo -e "${YELLOW}Downloaded ostk archive is not a valid gzip tarball. Skipping upgrade.${NC}"
        else
            tar -xzf "$OSTK_TMP/$TARBALL" -C "$OSTK_TMP"
            if [ -f "$OSTK_TMP/ostk" ]; then
                OSTK_CURRENT_PATH=$(command -v ostk)
                install -m 755 "$OSTK_TMP/ostk" "$OSTK_CURRENT_PATH"
                echo -e "${GREEN}ostk upgraded to $LATEST_VERSION.${NC}"
            else
                echo -e "${YELLOW}Could not find ostk binary in the downloaded archive. Skipping upgrade.${NC}"
            fi
        fi
    else
        echo -e "${YELLOW}Could not download the new ostk release. Skipping upgrade.${NC}"
    fi

    rm -rf "$OSTK_TMP"
}

upgrade_ostk
echo ""

# --- Upgrade Gemini CLI ---

upgrade_gemini() {
    if ! command -v gemini &> /dev/null; then
        echo "Gemini CLI is not installed. Skipping upgrade check."
        return 0
    fi

    echo "Checking for Gemini CLI upgrades..."
    if _run_with_timeout 60 npm update -g @google/gemini-cli --silent 2>/dev/null; then
        echo -e "${GREEN}Gemini CLI updated to latest version.${NC}"
    else
        echo -e "${YELLOW}Could not update Gemini CLI. Continuing.${NC}"
    fi
}

upgrade_gemini
echo ""

# --- Re-run the installer to refresh dependencies ---

echo "Refreshing the program (this will not touch your settings)..."
echo ""
if bash "$SCRIPT_DIR/install.sh"; then
    echo -e "${GREEN}Install step complete.${NC}"
else
    rollback_failed_update "The installer reported an error" 1
    exit 1
fi

# --- Run smoke test (skipped unless RELEASE_MODE=1 or e2e_smoke.sh exists) ---

if [ "${RELEASE_MODE:-0}" = "1" ] && [ -x "$SCRIPT_DIR/scripts/e2e_smoke.sh" ]; then
    echo ""
    echo "Running smoke test..."
    if RELEASE_MODE=1 bash "$SCRIPT_DIR/scripts/e2e_smoke.sh"; then
        echo -e "${GREEN}Smoke test passed.${NC}"
    else
        rollback_failed_update "Smoke test failed" 1
        exit 1
    fi
fi

echo -e "${GREEN}=== Update complete! ===${NC}"

# --- Restore the stash, handling conflicts cleanly ---

if [ "$STASHED" -eq 1 ]; then
    echo ""
    restore_stash_safely
fi

# --- Confirm the user's data is still there ---

echo ""
if [ -d "$HOME/.youros" ]; then
    echo "Your personal data is still here (unchanged):"
    echo ""
    ls -la "$HOME/.youros/" 2>/dev/null | tail -n +2 | sed 's/^/  /'
    echo ""
fi

echo "Open a new Terminal window and type 'youros' to start."
echo ""
