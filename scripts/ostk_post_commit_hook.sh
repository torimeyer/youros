#!/usr/bin/env bash
# ostk post-commit hook (→1427): passive spec-claim detection.
#
# Reads the latest commit message (subject and body), matches spec slugs
# (file stems under ~/.youros/specs/*.md), and POSTs a passive claim to the
# yourOS backend for each match.
#
# Install: run scripts/install-post-commit-hook.sh (respects core.hooksPath
# and falls back to .git/hooks/post-commit).
#
# Silent on failure. Logs to ${YOUROS_POST_COMMIT_LOG:-/tmp/ostk-post-commit.log}.

set -euo pipefail

LOG="${YOUROS_POST_COMMIT_LOG:-/tmp/ostk-post-commit.log}"
SPECS_DIR="${YOUROS_USER_SPECS_DIR:-${YOUROS_HOME:-${HOME}/.youros}/specs}"

# Resolve the live backend URL.
# If YOUROS_BACKEND_URL is explicitly set, probe it and use it if healthy.
# Otherwise probe plain HTTP first, then HTTPS, and exit silently if offline.
BACKEND=""
if [[ -n "${YOUROS_BACKEND_URL:-}" ]]; then
    candidate="${YOUROS_BACKEND_URL%/}"
    if curl --connect-timeout 1 -m 2 -skf "${candidate}/api/health" >/dev/null 2>&1; then
        BACKEND="$candidate"
    fi
else
    for candidate in "http://127.0.0.1:8000" "https://127.0.0.1:8000"; do
        if curl --connect-timeout 1 -m 2 -skf "${candidate}/api/health" >/dev/null 2>&1; then
            BACKEND="$candidate"
            break
        fi
    done
fi

if [[ -z "$BACKEND" ]]; then
    exit 0
fi

# Grab the full latest commit message (subject and body) and author.
COMMIT_MSG=$(git log -1 --pretty=%B 2>/dev/null || true)
COMMIT_AUTHOR=$(git log -1 --pretty=%an 2>/dev/null || true)

if [[ -z "$COMMIT_MSG" ]]; then
    exit 0
fi

log() { echo "$(date -u +%Y-%m-%dT%H:%M:%SZ) $*" >> "$LOG" 2>/dev/null || true; }

claim() {
    local spec_path="$1"
    local author="$2"
    # Resolve absolute path so _validate_doc_path resolves it correctly, and
    # URL-encode special characters while preserving slashes so
    # ${BACKEND}/api/specs/${encoded_path}/claim keeps the double slash.
    local abs_path
    abs_path=$(python3 -c 'import os, sys; print(os.path.realpath(sys.argv[1]))' "$spec_path" 2>/dev/null || printf '%s' "$spec_path")
    local encoded_path
    encoded_path=$(python3 -c 'import sys, urllib.parse; print(urllib.parse.quote(sys.argv[1], safe="/"))' "$abs_path" 2>/dev/null || printf '%s' "$abs_path")
    local payload
    payload=$(python3 -c 'import json, sys; print(json.dumps({"agent": "passive/" + sys.argv[1], "source": "passive"}))' "$author" 2>/dev/null || printf '{"agent": "passive/%s", "source": "passive"}' "$author")
    log "claiming spec $abs_path for author $author"
    curl --connect-timeout 2 -m 4 -sk \
        -X POST "${BACKEND}/api/specs/${encoded_path}/claim" \
        -H "Content-Type: application/json" \
        -d "$payload" \
        >> "$LOG" 2>&1 || true
    echo "" >> "$LOG" 2>/dev/null || true
}

# --- Slug matching ---
if [[ -d "$SPECS_DIR" ]]; then
    for spec_file in "$SPECS_DIR"/*.md; do
        [[ -f "$spec_file" ]] || continue
        slug=$(basename "$spec_file" .md)
        escaped_slug=$(printf '%s' "$slug" | sed 's/[][\.^$*+?(){}|]/\\&/g')
        # Whole-word case-insensitive match across full commit message.
        if printf '%s\n' "$COMMIT_MSG" | grep -iqE "(^|[^a-zA-Z0-9_-])${escaped_slug}([^a-zA-Z0-9_-]|$)"; then
            claim "$spec_file" "$COMMIT_AUTHOR"
        fi
    done
fi

# --- Task ID matching (→NNNN or ->NNNN) ---
# For task IDs we rely on the backend's _spec_task_origin map; the HTTP claim
# endpoint accepts any spec path the server knows about, so we pass the task
# reference as a query param hint via the backend's lookup.  Since the hook
# can't easily reverse-map task IDs to spec paths without the in-process map,
# we skip this path in the hook and let the 60s cron scanner handle it.

exit 0
