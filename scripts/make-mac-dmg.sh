#!/usr/bin/env bash
# Package a finished yourOS.app into a disk image that opens as a
# drag-to-Applications window. Does not sign or notarize the image itself;
# scripts/build-mac-app.sh does that for releases.
#
# Usage: bash scripts/make-mac-dmg.sh <path/to/yourOS.app> <path/to/output.dmg>

set -euo pipefail

if [ $# -ne 2 ] || [ ! -d "$1" ]; then
  echo "Usage: bash scripts/make-mac-dmg.sh <path/to/yourOS.app> <path/to/output.dmg>" >&2
  exit 1
fi
if ! command -v uv >/dev/null 2>&1; then
  echo "ERROR: 'uv' is required to lay out the disk image window." >&2
  exit 1
fi

REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
APP_PATH="$(cd "$1" && pwd)"
DMG_PATH="$2"

rm -f "$DMG_PATH"
uv run --quiet --no-project \
  --with 'dmgbuild==2.0.0' --with 'ds_store==1.3.4' --with 'mac_alias==2.2.4' \
  dmgbuild \
  -s "$REPO_ROOT/scripts/mac-dmg-settings.py" \
  -D app="$APP_PATH" \
  -D art="$REPO_ROOT/macos/Resources" \
  "yourOS" "$DMG_PATH"

[ -s "$DMG_PATH" ] || { echo "ERROR: No disk image was written to $DMG_PATH." >&2; exit 1; }
