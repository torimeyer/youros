#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
APP_DIR="$ROOT_DIR/app"
IOS_PROJECT="$ROOT_DIR/ios/App/App.xcodeproj"
DERIVED_DATA="$ROOT_DIR/ios/DerivedData"
MODE="simulator"

for arg in "$@"; do
  case "$arg" in
    --archive)
      MODE="archive"
      ;;
    --simulator)
      MODE="simulator"
      ;;
    -h|--help)
      echo "Usage: scripts/build-ios-app.sh [--simulator | --archive]"
      echo "  --simulator  Build Debug app for iOS Simulator (default)"
      echo "  --archive    Build Release archive for App Store / TestFlight"
      exit 0
      ;;
    *)
      echo "Unknown option: $arg" >&2
      exit 1
      ;;
  esac
done

echo "[ios] Building clean web bundle into app/dist-ios (leaving app/dist untouched)..."
rm -rf "$APP_DIR/dist-ios"
(
  cd "$APP_DIR"
  npx vite build --outDir dist-ios --emptyOutDir
  echo "[ios] Syncing Capacitor iOS project..."
  npx cap sync ios
)

if [ "$MODE" = "archive" ]; then
  ARCHIVE_PATH="$DERIVED_DATA/yourOS.xcarchive"
  echo "[ios] Building Release archive at $ARCHIVE_PATH..."
  xcodebuild \
    -project "$IOS_PROJECT" \
    -scheme App \
    -configuration Release \
    -destination "generic/platform=iOS" \
    -derivedDataPath "$DERIVED_DATA" \
    -archivePath "$ARCHIVE_PATH" \
    -allowProvisioningUpdates \
    archive
  echo "[ios] Archive complete: $ARCHIVE_PATH"
else
  echo "[ios] Building Debug app for iOS Simulator..."
  xcodebuild \
    -project "$IOS_PROJECT" \
    -scheme App \
    -configuration Debug \
    -sdk iphonesimulator \
    -derivedDataPath "$DERIVED_DATA" \
    build
  echo "[ios] Simulator build complete: $DERIVED_DATA/Build/Products/Debug-iphonesimulator/App.app"
fi
