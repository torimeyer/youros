#!/usr/bin/env bash
# Forwards to build-frontend-atomic.mjs, which documents the environment
# variables and holds the one implementation shared by macOS, Linux, and
# Windows. Kept so existing callers of this path keep working.
set -euo pipefail
exec node "$(cd "$(dirname "$0")" && pwd)/build-frontend-atomic.mjs" "$@"
