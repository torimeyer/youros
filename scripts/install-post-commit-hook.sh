#!/usr/bin/env bash
# Install the ostk passive-claim post-commit hook (->1427) into a git repo.
#
# Checks core.hooksPath first (resolving relative paths against the repo root)
# and falls back to the repo's common .git/hooks/post-commit when unset.
# Never mutates git-tracked .githooks/post-commit (which invokes
# ostk_post_commit_hook.sh natively).
# Accepts an optional target repo path as $1 (defaults to the repo containing
# this script). Safe to run multiple times (idempotent).

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
HOOK_SRC="${SCRIPT_DIR}/ostk_post_commit_hook.sh"
DEFAULT_REPO="$(git -C "${SCRIPT_DIR}" rev-parse --show-toplevel 2>/dev/null || (cd "${SCRIPT_DIR}/.." && pwd))"
TARGET_REPO="${1:-${DEFAULT_REPO}}"

if [[ ! -d "$TARGET_REPO" ]]; then
    echo "[install-post-commit-hook] Target path does not exist ($TARGET_REPO), skipping." >&2
    exit 0
fi

REPO_ROOT=$(git -C "${TARGET_REPO}" rev-parse --show-toplevel 2>/dev/null || true)
if [[ -z "$REPO_ROOT" ]]; then
    echo "[install-post-commit-hook] Not inside a git repo ($TARGET_REPO), skipping." >&2
    exit 0
fi

CONFIGURED_HOOKS_PATH=$(git -C "${TARGET_REPO}" config --get core.hooksPath 2>/dev/null || true)
if [[ -n "$CONFIGURED_HOOKS_PATH" ]]; then
    CONFIGURED_HOOKS_PATH="${CONFIGURED_HOOKS_PATH/#\~/$HOME}"
    if [[ "$CONFIGURED_HOOKS_PATH" = /* ]]; then
        HOOKS_DIR="$CONFIGURED_HOOKS_PATH"
    else
        HOOKS_DIR="${REPO_ROOT}/${CONFIGURED_HOOKS_PATH}"
    fi
else
    GIT_COMMON_DIR=$(git -C "${TARGET_REPO}" rev-parse --path-format=absolute --git-common-dir 2>/dev/null || true)
    if [[ -n "$GIT_COMMON_DIR" ]]; then
        HOOKS_DIR="${GIT_COMMON_DIR}/hooks"
    else
        HOOKS_DIR="${REPO_ROOT}/.git/hooks"
    fi
fi

DEST="${HOOKS_DIR}/post-commit"

chmod +x "$HOOK_SRC" 2>/dev/null || true

# Never mutate a git-tracked hook file (such as .githooks/post-commit).
TRACKED_HOOK_PATH="${REPO_ROOT}/.githooks/post-commit"
if [[ -f "$DEST" && ! -L "$DEST" ]]; then
    if grep -q "ostk_post_commit_hook" "$DEST" 2>/dev/null; then
        echo "[install-post-commit-hook] Already invokes ostk_post_commit_hook.sh in $DEST, no-op."
        exit 0
    fi
    if [[ "$DEST" -ef "$TRACKED_HOOK_PATH" ]] || git -C "${REPO_ROOT}" ls-files --error-unmatch "$DEST" >/dev/null 2>&1; then
        echo "[install-post-commit-hook] Refusing to modify git-tracked hook $DEST, no-op."
        exit 0
    fi
fi

mkdir -p "$HOOKS_DIR"

if [[ -f "$DEST" && ! -L "$DEST" ]]; then
    {
        echo ""
        echo "# ostk passive-claim hook (->1427)"
        echo "\"${HOOK_SRC}\" || true"
    } >> "$DEST"
    chmod +x "$DEST"
    echo "[install-post-commit-hook] Chained into existing $DEST"
elif [[ -L "$DEST" ]]; then
    CURRENT_TARGET=$(readlink "$DEST" 2>/dev/null || true)
    if [[ "$CURRENT_TARGET" == "$HOOK_SRC" ]]; then
        echo "[install-post-commit-hook] Already symlinked at $DEST, no-op."
    else
        ln -sf "$HOOK_SRC" "$DEST"
        echo "[install-post-commit-hook] Updated symlink $HOOK_SRC -> $DEST"
    fi
else
    ln -sf "$HOOK_SRC" "$DEST"
    echo "[install-post-commit-hook] Symlinked $HOOK_SRC -> $DEST"
fi
