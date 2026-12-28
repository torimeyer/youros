#!/usr/bin/env bash
# Builds a tiny stand-in yourOS.app into a disk image with scripts/make-mac-dmg.sh
# and checks the drag-to-Applications window a person would see: app on the left,
# Applications on the right, our background, our icon, and an untouched signature.

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
if [ "$(uname -s)" != "Darwin" ]; then
  echo "SKIP: disk images can only be built on macOS."
  exit 0
fi
if ! command -v uv >/dev/null 2>&1; then
  echo "SKIP: uv is not installed."
  exit 0
fi

TMP_DIR="$(mktemp -d /tmp/youros-dmg-layout-test.XXXXXX)"
MNT="$TMP_DIR/mnt"
cleanup() {
  hdiutil detach "$MNT" -quiet >/dev/null 2>&1 || true
  rm -rf "$TMP_DIR"
}
trap cleanup EXIT
fail() { echo "FAIL: $*" >&2; exit 1; }

APP="$TMP_DIR/yourOS.app"
mkdir -p "$APP/Contents/MacOS"
cp /usr/bin/true "$APP/Contents/MacOS/yourOS"
cat > "$APP/Contents/Info.plist" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>CFBundleIdentifier</key><string>com.getyouros.desktop.layouttest</string>
  <key>CFBundleExecutable</key><string>yourOS</string>
  <key>CFBundlePackageType</key><string>APPL</string>
</dict></plist>
PLIST
codesign --force --sign - "$APP" >/dev/null 2>&1

bash "$REPO_ROOT/scripts/make-mac-dmg.sh" "$APP" "$TMP_DIR/yourOS.dmg" >/dev/null
[ -s "$TMP_DIR/yourOS.dmg" ] || fail "no disk image was written"

mkdir -p "$MNT"
hdiutil attach "$TMP_DIR/yourOS.dmg" -readonly -nobrowse -noautoopen -mountpoint "$MNT" >/dev/null

[ "$(readlink "$MNT/Applications")" = "/Applications" ] || fail "Applications shortcut is missing"
codesign --verify --deep --strict "$MNT/yourOS.app" || fail "packaging changed the app's signature"
[ -s "$MNT/.VolumeIcon.icns" ] || fail "disk image has no yourOS icon"

VISIBLE="$(ls "$MNT" | sort | tr '\n' ' ')"
[ "$VISIBLE" = "Applications yourOS.app " ] || fail "unexpected visible items: $VISIBLE"

uv run --quiet --no-project --with 'ds_store==1.3.4' python - "$MNT/.DS_Store" <<'PY' || fail "window layout is wrong"
import sys
from ds_store import DSStore

with DSStore.open(sys.argv[1], "r") as store:
    app = store["yourOS.app"]["Iloc"]
    apps = store["Applications"]["Iloc"]
    view = store["."]["icvp"]
    window = store["."]["bwsp"]

assert app[1] == apps[1], f"icons are not level: {app} {apps}"
assert app[0] < apps[0], f"yourOS must sit left of Applications: {app} {apps}"
assert view["backgroundType"] == 2, f"no background picture: {view['backgroundType']}"
assert view["iconSize"] >= 112, f"icons too small: {view['iconSize']}"
assert not window["ShowSidebar"] and not window["ShowToolbar"], window
PY

echo "PASS: disk image opens as a drag-to-Applications window with the app signature intact."
