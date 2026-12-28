#!/usr/bin/env bash
# Regression test for scripts/verify-mac-bundle-static.sh and build-mac-app.sh:
# Proves routine static checks never run `open` or launch a quarantined/unapproved .app.

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
STATIC_SCRIPT="$REPO_ROOT/scripts/verify-mac-bundle-static.sh"
BUILD_SCRIPT="$REPO_ROOT/scripts/build-mac-app.sh"

# 1. Tracked Mac scripts must never invoke /usr/bin/open or bare `open` on .app/.dmg
if grep -En '(^|[;&|[:space:]])(/usr/bin/)?open[[:space:]]' "$STATIC_SCRIPT" "$BUILD_SCRIPT" | grep -v 'spctl -a -t open'; then
  echo "FAIL: Found interactive 'open' invocation in Mac packaging/verification script." >&2
  exit 1
fi

TMP_DIR="$(mktemp -d /tmp/youros-static-guard-test.XXXXXX)"
trap 'rm -rf "$TMP_DIR"' EXIT

# 2. Build a minimal ad-hoc signed .app fixture and tag it with com.apple.quarantine
FAKE_APP="$TMP_DIR/yourOS.app"
mkdir -p "$FAKE_APP/Contents/MacOS" "$FAKE_APP/Contents/Resources"
cat > "$FAKE_APP/Contents/Info.plist" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleIdentifier</key>
  <string>com.getyouros.desktop</string>
  <key>CFBundleExecutable</key>
  <string>yourOS</string>
  <key>CFBundlePackageType</key>
  <string>APPL</string>
  <key>CFBundleShortVersionString</key>
  <string>0.1.0</string>
</dict>
</plist>
PLIST

LAUNCH_MARKER="$TMP_DIR/app-was-launched.marker"
cat > "$FAKE_APP/Contents/MacOS/yourOS" <<EOF
#!/bin/sh
touch "$LAUNCH_MARKER"
exit 0
EOF
chmod 755 "$FAKE_APP/Contents/MacOS/yourOS"

codesign --force --sign - "$FAKE_APP/Contents/MacOS/yourOS" >/dev/null 2>&1
codesign --force --sign - "$FAKE_APP" >/dev/null 2>&1
xattr -w com.apple.quarantine "0081;694f1234;Safari;" "$FAKE_APP"

# 3. Run routine internal check twice: must report quarantine and NOT launch the app
for run in 1 2; do
  OUT="$(bash "$STATIC_SCRIPT" --mode internal "$FAKE_APP" 2>&1)"
  printf '%s\n' "$OUT" | grep -q "QUARANTINE: PRESENT" || { echo "FAIL run $run: missing QUARANTINE notice"; exit 1; }
  printf '%s\n' "$OUT" | grep -q "NOT_ELIGIBLE_FOR_PUBLIC_DISTRIBUTION" || { echo "FAIL run $run: missing distribution notice"; exit 1; }
  if [ -e "$LAUNCH_MARKER" ]; then
    echo "FAIL run $run: static check launched the quarantined .app!" >&2
    exit 1
  fi
done

# 4. Run public-release check on the quarantined ad-hoc bundle: must stop non-zero (exit 2) without launching
set +e
PUB_OUT="$(bash "$STATIC_SCRIPT" --mode public-release "$FAKE_APP" 2>&1)"
PUB_RC=$?
set -e
if [ "$PUB_RC" -ne 2 ]; then
  echo "FAIL: expected public-release static check to exit 2 on quarantined bundle, got $PUB_RC ($PUB_OUT)" >&2
  exit 1
fi
if [ -e "$LAUNCH_MARKER" ]; then
  echo "FAIL: public-release static check launched the quarantined .app!" >&2
  exit 1
fi

# 5. A bundle missing files the engine needs must fail, even for internal builds
mkdir -p "$FAKE_APP/Contents/Resources/runtime"
set +e
MISSING_OUT="$(bash "$STATIC_SCRIPT" --mode internal "$FAKE_APP" 2>&1)"
MISSING_RC=$?
set -e
if [ "$MISSING_RC" -ne 2 ] || ! printf '%s\n' "$MISSING_OUT" | grep -q "runtime/site-packages/uvicorn"; then
  echo "FAIL: expected missing engine files to exit 2, got $MISSING_RC ($MISSING_OUT)" >&2
  exit 1
fi

# 6. Public builds must refuse an ostk that is not the pinned official one
set +e
OSTK_OUT="$(YOUROS_OSTK_REDISTRIBUTION_APPROVED=1 YOUROS_OSTK_BIN=/usr/bin/true YOUROS_OSTK_SHA256=wrong \
  bash "$BUILD_SCRIPT" --mode public-release --ostk-mode bundle --out "$TMP_DIR/out" 2>&1)"
OSTK_RC=$?
set -e
if [ "$OSTK_RC" -ne 2 ] || ! printf '%s\n' "$OSTK_OUT" | grep -q "YOUROS_OSTK_SHA256 does not match"; then
  echo "FAIL: public build accepted an unpinned ostk (exit $OSTK_RC)" >&2
  exit 1
fi

echo "PASS: static Mac bundle checks inspect quarantine & signatures without launching (2 repeat checks + public gate)."
