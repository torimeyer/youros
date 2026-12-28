#!/usr/bin/env bash
# Build and package the native yourOS macOS Apple Silicon desktop application.
#
# Tiers (--mode):
#   dev             Development bundle (com.getyouros.desktop.dev), isolated on port 18765.
#   internal        Internal QA / clean-VM bundle (com.getyouros.desktop), local/dev signing.
#   public-release  Public notarized release (com.getyouros.desktop), hard-gated on ostk
#                   redistribution approval, Developer ID Application signing, and notarization.
#
# Usage:
#   bash scripts/build-mac-app.sh [options]

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
MODE="internal"
OSTK_MODE="bundle"
OUT_DIR="/tmp/youros-mac-build"
APP_VERSION=""
BUILD_NUMBER=""
SIGN_IDENTITY="${APPLE_SIGN_IDENTITY:--}"
ALLOW_ADHOC=0
NOTARY_PROFILE="${APPLE_NOTARY_PROFILE:-}"
SKIP_FRONTEND_BUILD=0
SKIP_DMG=0
REUSE_RUNTIME=""
INCLUDE_VERTEX=0

print_usage() {
  cat <<'USAGE'
Usage: bash scripts/build-mac-app.sh [options]

Options:
  --mode dev|internal|public-release         Build tier (default: internal)
  --ostk-mode bundle|first-launch-download|external
                                             ostk packaging strategy (default: bundle)
  --out <dir>                                Output directory for yourOS.app and yourOS.dmg
  --version <semver>                         Marketing version (default: latest git tag or 0.1.0)
  --build-number <number>                    CFBundleVersion build number (default: git rev count)
  --sign-identity <id>                       Codesign identity (default: APPLE_SIGN_IDENTITY or "-")
  --allow-adhoc                              Permit ad-hoc "-" signing in dev/internal mode (skips Hardened Runtime so bundled Python loads)
  --notary-profile <profile>                 Keychain profile for xcrun notarytool
  --skip-frontend-build                      Reuse existing app/dist without running npm run build
  --skip-dmg                                 Assemble and sign yourOS.app without creating yourOS.dmg
  --reuse-runtime <dir>                      Copy pre-assembled standalone runtime directory
  --with-vertex                              Include optional google-cloud-aiplatform Vertex packages
  -h, --help                                 Show this help text
USAGE
}

while [ $# -gt 0 ]; do
  case "$1" in
    --mode)
      [ $# -ge 2 ] || { echo "ERROR: --mode requires an argument." >&2; exit 1; }
      MODE="$2"
      shift 2
      ;;
    --ostk-mode)
      [ $# -ge 2 ] || { echo "ERROR: --ostk-mode requires an argument." >&2; exit 1; }
      OSTK_MODE="$2"
      shift 2
      ;;
    --out)
      [ $# -ge 2 ] || { echo "ERROR: --out requires a directory path." >&2; exit 1; }
      OUT_DIR="$2"
      shift 2
      ;;
    --version)
      [ $# -ge 2 ] || { echo "ERROR: --version requires a semantic version string." >&2; exit 1; }
      APP_VERSION="$2"
      shift 2
      ;;
    --build-number)
      [ $# -ge 2 ] || { echo "ERROR: --build-number requires a build identifier." >&2; exit 1; }
      BUILD_NUMBER="$2"
      shift 2
      ;;
    --sign-identity)
      [ $# -ge 2 ] || { echo "ERROR: --sign-identity requires a signing identity." >&2; exit 1; }
      SIGN_IDENTITY="$2"
      shift 2
      ;;
    --allow-adhoc)
      ALLOW_ADHOC=1
      shift
      ;;
    --notary-profile)
      [ $# -ge 2 ] || { echo "ERROR: --notary-profile requires a notarytool profile name." >&2; exit 1; }
      NOTARY_PROFILE="$2"
      shift 2
      ;;
    --skip-frontend-build)
      SKIP_FRONTEND_BUILD=1
      shift
      ;;
    --skip-dmg)
      SKIP_DMG=1
      shift
      ;;
    --reuse-runtime)
      [ $# -ge 2 ] || { echo "ERROR: --reuse-runtime requires a path." >&2; exit 1; }
      REUSE_RUNTIME="$2"
      shift 2
      ;;
    --with-vertex)
      INCLUDE_VERTEX=1
      shift
      ;;
    --without-vertex)
      INCLUDE_VERTEX=0
      shift
      ;;
    -h|--help)
      print_usage
      exit 0
      ;;
    *)
      echo "ERROR: Unknown option: $1" >&2
      print_usage >&2
      exit 1
      ;;
  esac
done

case "$MODE" in
  dev|internal|public-release) ;;
  *)
    echo "ERROR: Invalid --mode '$MODE'. Expected dev, internal, or public-release." >&2
    exit 1
    ;;
esac

case "$OSTK_MODE" in
  bundle|first-launch-download|external) ;;
  *)
    echo "ERROR: Invalid --ostk-mode '$OSTK_MODE'. Expected bundle, first-launch-download, or external." >&2
    exit 1
    ;;
esac

ARCH="$(uname -m)"

# ---------------------------------------------------------------------------
# Hard Public-Release Gates (exit code 2 on ANY unmet public-release requirement)
# ---------------------------------------------------------------------------
if [ "$MODE" = "public-release" ]; then
  GATE_FAILED=0

  if [ "$ARCH" != "arm64" ]; then
    echo "PUBLIC RELEASE GATE FAILED: Public macOS builds require an Apple Silicon (arm64) host, detected '$ARCH'." >&2
    GATE_FAILED=1
  fi

  if [ "${YOUROS_OSTK_REDISTRIBUTION_APPROVED:-}" != "1" ]; then
    echo "PUBLIC RELEASE GATE FAILED: YOUROS_OSTK_REDISTRIBUTION_APPROVED=1 must be set for all public-release builds (required for both bundled and first-launch-download ostk modes)." >&2
    GATE_FAILED=1
  fi

  # Never publish whatever ostk happens to be installed on the build Mac: it can
  # be a local test build. Require the official one, matched by fingerprint.
  if [ "$OSTK_MODE" = "bundle" ]; then
    if [ ! -x "${YOUROS_OSTK_BIN:-}" ]; then
      echo "PUBLIC RELEASE GATE FAILED: YOUROS_OSTK_BIN must point to the ostk binary from the official ostk release." >&2
      GATE_FAILED=1
    elif [ "$(shasum -a 256 "$YOUROS_OSTK_BIN" | cut -d' ' -f1)" != "${YOUROS_OSTK_SHA256:-}" ]; then
      echo "PUBLIC RELEASE GATE FAILED: YOUROS_OSTK_SHA256 does not match the fingerprint of $YOUROS_OSTK_BIN." >&2
      GATE_FAILED=1
    fi
  fi

  if [ "$OSTK_MODE" = "first-launch-download" ]; then
    OSTK_DL_URL="${YOUROS_OSTK_DOWNLOAD_URL:-}"
    OSTK_DL_SHA="${YOUROS_OSTK_SHA256:-}"
    case "$OSTK_DL_URL" in
      https://?*) ;;
      *)
        echo "PUBLIC RELEASE GATE FAILED: --ostk-mode first-launch-download requires an https:// YOUROS_OSTK_DOWNLOAD_URL." >&2
        GATE_FAILED=1
        ;;
    esac
    if ! printf '%s' "$OSTK_DL_SHA" | grep -qE '^[0-9a-fA-F]{64}$'; then
      echo "PUBLIC RELEASE GATE FAILED: --ostk-mode first-launch-download requires a 64-character hex YOUROS_OSTK_SHA256." >&2
      GATE_FAILED=1
    fi
  fi

  case "$SIGN_IDENTITY" in
    "Developer ID Application:"*)
      if ! security find-identity -v -p codesigning 2>/dev/null | grep -Fq "$SIGN_IDENTITY"; then
        echo "PUBLIC RELEASE GATE FAILED: Signing identity '$SIGN_IDENTITY' was not found in your local codesigning keychain." >&2
        GATE_FAILED=1
      fi
      ;;
    *)
      echo "PUBLIC RELEASE GATE FAILED: --sign-identity must start with 'Developer ID Application:' for public releases (ad-hoc '-' and 'Apple Development:' certificates are rejected; got '$SIGN_IDENTITY')." >&2
      GATE_FAILED=1
      ;;
  esac

  if [ -z "$NOTARY_PROFILE" ]; then
    echo "PUBLIC RELEASE GATE FAILED: --notary-profile (or APPLE_NOTARY_PROFILE) is required for Apple notarization." >&2
    GATE_FAILED=1
  fi

  if ! xcrun --find notarytool >/dev/null 2>&1; then
    echo "PUBLIC RELEASE GATE FAILED: xcrun notarytool is not available on this machine." >&2
    GATE_FAILED=1
  fi

  if ! xcrun --find stapler >/dev/null 2>&1; then
    echo "PUBLIC RELEASE GATE FAILED: xcrun stapler is not available on this machine." >&2
    GATE_FAILED=1
  fi

  if [ "$GATE_FAILED" -ne 0 ]; then
    echo "Aborting public-release build (exit code 2) because one or more mandatory release gates failed." >&2
    exit 2
  fi
fi

# Ad-hoc signing ("-") has no TeamIdentifier, so macOS Hardened Runtime
# library validation rejects loading bundled Python .dylib/.so modules.
# Require a real signing identity unless the caller explicitly opts into
# ad-hoc local builds (which skip --options runtime).
if [ "$SIGN_IDENTITY" = "-" ] && [ "$ALLOW_ADHOC" -eq 0 ]; then
  echo "ERROR: Refusing ad-hoc signing ('-') in --mode $MODE because Hardened Runtime rejects bundled Python binaries without a TeamIdentifier." >&2
  echo "  Pass --sign-identity \"Apple Development: ...\" (or set APPLE_SIGN_IDENTITY) for a signed Hardened Runtime build," >&2
  echo "  or pass --allow-adhoc explicitly for a local ad-hoc build without Hardened Runtime." >&2
  exit 1
fi

if [ "$ARCH" != "arm64" ]; then
  echo "ERROR: Native macOS packaging targets Apple Silicon (arm64); detected '$ARCH'." >&2
  exit 1
fi

if [ -z "$APP_VERSION" ]; then
  RAW_TAG="$(git -C "$REPO_ROOT" describe --tags --abbrev=0 2>/dev/null || true)"
  CANDIDATE_VER="${RAW_TAG#v}"
  if printf '%s' "$CANDIDATE_VER" | grep -qE '^[0-9]+\.[0-9]+\.[0-9]+([.-][0-9A-Za-z.-]+)?$'; then
    APP_VERSION="$CANDIDATE_VER"
  else
    APP_VERSION="0.1.0"
  fi
fi

if ! printf '%s' "$APP_VERSION" | grep -qE '^[0-9]+\.[0-9]+\.[0-9]+([.-][0-9A-Za-z.-]+)?$'; then
  echo "ERROR: Invalid --version '$APP_VERSION' (expected semantic version such as 0.2.0)." >&2
  exit 1
fi

if [ -z "$BUILD_NUMBER" ]; then
  BUILD_NUMBER="$(git -C "$REPO_ROOT" rev-list --count HEAD 2>/dev/null || echo "1")"
fi

if [ "$MODE" = "dev" ]; then
  BUNDLE_ID="com.getyouros.desktop.dev"
else
  BUNDLE_ID="com.getyouros.desktop"
fi

STAGE_WORK="$(mktemp -d /tmp/youros_mac_build.XXXXXX)"
cleanup_stage() {
  rm -rf "$STAGE_WORK"
}
trap cleanup_stage EXIT

echo "=== Building yourOS.app (mode=$MODE, ostk-mode=$OSTK_MODE, version=$APP_VERSION, build=$BUILD_NUMBER) ==="

# ---------------------------------------------------------------------------
# 1. Frontend dist
# ---------------------------------------------------------------------------
if [ "$SKIP_FRONTEND_BUILD" -eq 0 ]; then
  echo "[1/8] Building frontend bundle (app/dist)..."
  (cd "$REPO_ROOT/app" && npm run build >/dev/null)
else
  echo "[1/8] Skipping frontend build (--skip-frontend-build)."
fi

if [ ! -f "$REPO_ROOT/app/dist/index.html" ]; then
  echo "ERROR: Missing built frontend at $REPO_ROOT/app/dist/index.html." >&2
  exit 1
fi

mkdir -p "$OUT_DIR"
OUT_DIR="$(cd "$OUT_DIR" && pwd)"
APP_BUNDLE="$OUT_DIR/yourOS.app"
CONTENTS="$APP_BUNDLE/Contents"
MACOS_DIR="$CONTENTS/MacOS"
RESOURCES="$CONTENTS/Resources"
RUNTIME_DIR="$RESOURCES/runtime"

rm -rf "$APP_BUNDLE"
mkdir -p "$MACOS_DIR" "$RUNTIME_DIR" "$RUNTIME_DIR/bin" "$RESOURCES/api" "$RESOURCES/dist" "$RESOURCES/assets"

# ---------------------------------------------------------------------------
# 2. Swift native macOS shell executable
# ---------------------------------------------------------------------------
echo "[2/8] Compiling native Swift macOS app shell..."
BUILT_SWIFT_BIN=""

if [ -d "$REPO_ROOT/macos/yourOS.xcodeproj" ]; then
  XCODE_DERIVED="$STAGE_WORK/DerivedData"
  if xcodebuild \
      -project "$REPO_ROOT/macos/yourOS.xcodeproj" \
      -scheme yourOS \
      -configuration Release \
      -derivedDataPath "$XCODE_DERIVED" \
      CODE_SIGNING_ALLOWED=NO \
      CODE_SIGNING_REQUIRED=NO \
      CODE_SIGN_IDENTITY="" \
      ARCHS=arm64 \
      ONLY_ACTIVE_ARCH=YES \
      MACOSX_DEPLOYMENT_TARGET=14.0 \
      build >/dev/null; then
    if [ -f "$XCODE_DERIVED/Build/Products/Release/yourOS.app/Contents/MacOS/yourOS" ]; then
      BUILT_SWIFT_BIN="$XCODE_DERIVED/Build/Products/Release/yourOS.app/Contents/MacOS/yourOS"
      if [ -d "$XCODE_DERIVED/Build/Products/Release/yourOS.app/Contents/Frameworks" ]; then
        mkdir -p "$CONTENTS/Frameworks"
        ditto "$XCODE_DERIVED/Build/Products/Release/yourOS.app/Contents/Frameworks" "$CONTENTS/Frameworks"
      fi
    elif [ -f "$XCODE_DERIVED/Build/Products/Release/yourOS" ]; then
      BUILT_SWIFT_BIN="$XCODE_DERIVED/Build/Products/Release/yourOS"
    fi
  fi
fi

if [ -z "$BUILT_SWIFT_BIN" ] && [ -f "$REPO_ROOT/macos/Package.swift" ]; then
  SWIFT_SCRATCH="$STAGE_WORK/swift-pkg"
  swift build -c release --package-path "$REPO_ROOT/macos" --scratch-path "$SWIFT_SCRATCH" >/dev/null
  SWIFT_BIN_DIR="$(swift build -c release --package-path "$REPO_ROOT/macos" --scratch-path "$SWIFT_SCRATCH" --show-bin-path)"
  if [ -f "$SWIFT_BIN_DIR/yourOS" ] && [ -x "$SWIFT_BIN_DIR/yourOS" ]; then
    BUILT_SWIFT_BIN="$SWIFT_BIN_DIR/yourOS"
  elif [ -d "$REPO_ROOT/macos/App" ] && [ -d "$REPO_ROOT/macos/Sources/YourOSCore" ]; then
    CORE_LIB_DIR="$STAGE_WORK/swiftc-core"
    mkdir -p "$CORE_LIB_DIR"
    xcrun swiftc -O -target arm64-apple-macos14.0 \
      -emit-library -static -emit-module \
      -module-name YourOSCore \
      -emit-module-path "$CORE_LIB_DIR/YourOSCore.swiftmodule" \
      -o "$CORE_LIB_DIR/libYourOSCore.a" \
      "$REPO_ROOT"/macos/Sources/YourOSCore/*.swift
    xcrun swiftc -O -target arm64-apple-macos14.0 \
      -module-name yourOS \
      -I "$CORE_LIB_DIR" \
      "$CORE_LIB_DIR/libYourOSCore.a" \
      -framework AppKit -framework SwiftUI -framework WebKit -framework Carbon -framework UserNotifications -framework Security \
      -o "$STAGE_WORK/yourOS" \
      "$REPO_ROOT"/macos/App/*.swift
    BUILT_SWIFT_BIN="$STAGE_WORK/yourOS"
  fi
fi

if [ -z "$BUILT_SWIFT_BIN" ] || [ ! -f "$BUILT_SWIFT_BIN" ]; then
  echo "ERROR: Could not locate compiled Swift executable for yourOS (checked macos/yourOS.xcodeproj and macos/Package.swift)." >&2
  exit 1
fi

xcrun clang -Os -Wall -Werror -arch arm64 -mmacosx-version-min=14.0 \
  -o "$MACOS_DIR/yourOS-background" "$REPO_ROOT/macos/Helper/background.c"

cp "$BUILT_SWIFT_BIN" "$MACOS_DIR/yourOS"
chmod 755 "$MACOS_DIR/yourOS"

# ---------------------------------------------------------------------------
# 3. Info.plist and youros-engine standalone launcher
# ---------------------------------------------------------------------------
echo "[3/8] Writing Info.plist ($BUNDLE_ID) and youros-engine launcher..."

OSTK_PLIST_EXTRAS=""
if [ "$OSTK_MODE" = "first-launch-download" ] && [ -n "${YOUROS_OSTK_DOWNLOAD_URL:-}" ]; then
  OSTK_PLIST_EXTRAS="  <key>YOUROSOstkDownloadURL</key>
  <string>${YOUROS_OSTK_DOWNLOAD_URL}</string>
  <key>YOUROSOstkSHA256</key>
  <string>${YOUROS_OSTK_SHA256:-}</string>"
fi

cat > "$CONTENTS/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleDevelopmentRegion</key>
  <string>en</string>
  <key>CFBundleDisplayName</key>
  <string>yourOS</string>
  <key>CFBundleExecutable</key>
  <string>yourOS</string>
  <key>CFBundleIconFile</key>
  <string>AppIcon</string>
  <key>CFBundleIdentifier</key>
  <string>${BUNDLE_ID}</string>
  <key>CFBundleInfoDictionaryVersion</key>
  <string>6.0</string>
  <key>CFBundleName</key>
  <string>yourOS</string>
  <key>CFBundlePackageType</key>
  <string>APPL</string>
  <key>CFBundleShortVersionString</key>
  <string>${APP_VERSION}</string>
  <key>CFBundleVersion</key>
  <string>${BUILD_NUMBER}</string>
  <key>LSMinimumSystemVersion</key>
  <string>14.0</string>
  <key>LSUIElement</key>
  <false/>
  <key>NSHighResolutionCapable</key>
  <true/>
  <key>NSMicrophoneUsageDescription</key>
  <string>yourOS uses your microphone only when you press the voice capture button in Quick Capture or Chat.</string>
  <key>NSSpeechRecognitionUsageDescription</key>
  <string>yourOS turns your speech into text when you use voice Quick Capture.</string>
  <key>YOUROSBuildMode</key>
  <string>${MODE}</string>
  <key>YOUROSOstkMode</key>
  <string>${OSTK_MODE}</string>
${OSTK_PLIST_EXTRAS}
  <key>CFBundleURLTypes</key>
  <array>
    <dict>
      <key>CFBundleTypeRole</key>
      <string>Viewer</string>
      <key>CFBundleURLName</key>
      <string>com.getyouros.url</string>
      <key>CFBundleURLSchemes</key>
      <array>
        <string>youros</string>
      </array>
    </dict>
  </array>
</dict>
</plist>
PLIST

plutil -lint "$CONTENTS/Info.plist" >/dev/null
printf 'APPL????' > "$CONTENTS/PkgInfo"

cat > "$MACOS_DIR/youros-engine" <<'LAUNCHER'
#!/bin/sh
set -eu

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
CONTENTS_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
BUNDLE_PATH="$(cd "$CONTENTS_DIR/.." && pwd)"
RESOURCES_DIR="$CONTENTS_DIR/Resources"

export MYOS_ENV="${MYOS_ENV:-production}"
export YOUROS_BUNDLE_MODE=1
export YOUROS_INSTALL_METHOD="${YOUROS_INSTALL_METHOD:-mac_app}"
export YOUROS_BUNDLE_PATH="${YOUROS_BUNDLE_PATH:-$BUNDLE_PATH}"
export YOUROS_DIST_DIR="${YOUROS_DIST_DIR:-$RESOURCES_DIR/dist}"
export YOUROS_APP_ASSETS_DIR="${YOUROS_APP_ASSETS_DIR:-$RESOURCES_DIR/assets}"
export YOUROS_MIGRATIONS_DIR="${YOUROS_MIGRATIONS_DIR:-$RESOURCES_DIR/assets/migrations}"
export YOUROS_BIN_DIR="${YOUROS_BIN_DIR:-$RESOURCES_DIR/runtime/bin}"

PORT="${YOUROS_PORT:-${PORT:-8000}}"
export PORT
export YOUROS_PORT="$PORT"

if [ "$PORT" != "8000" ] && [ -z "${CORS_ALLOWED_ORIGINS:-}" ]; then
  export CORS_ALLOWED_ORIGINS="http://127.0.0.1:${PORT},http://localhost:${PORT},https://127.0.0.1:${PORT},https://localhost:${PORT}"
fi

export PYTHONPATH="$RESOURCES_DIR/api:$RESOURCES_DIR/runtime/site-packages${PYTHONPATH:+:$PYTHONPATH}"
export PYTHONDONTWRITEBYTECODE=1

if [ -n "${YOUROS_HOME:-}" ]; then
  mkdir -p "$YOUROS_HOME/logs" 2>/dev/null || true
fi

exec "$RESOURCES_DIR/runtime/python/bin/python3.13" \
  -m uvicorn main:app \
  --host 127.0.0.1 \
  --port "$PORT" \
  --no-access-log
LAUNCHER
chmod 755 "$MACOS_DIR/youros-engine"

# ---------------------------------------------------------------------------
# 4. Standalone Relocatable Python 3.13 + site-packages + ostk
# ---------------------------------------------------------------------------
echo "[4/8] Assembling standalone Python 3.13 runtime and site-packages..."

if [ -n "$REUSE_RUNTIME" ]; then
  RESOLVED_REUSE=""
  for cand in \
      "$REUSE_RUNTIME" \
      "$REUSE_RUNTIME/Contents/Resources/runtime" \
      "$REUSE_RUNTIME/yourOS.app/Contents/Resources/runtime"; do
    if [ -x "$cand/python/bin/python3.13" ] && [ -d "$cand/site-packages" ]; then
      RESOLVED_REUSE="$cand"
      break
    fi
  done
  if [ -z "$RESOLVED_REUSE" ]; then
    echo "ERROR: --reuse-runtime '$REUSE_RUNTIME' does not contain python/bin/python3.13 and site-packages." >&2
    exit 1
  fi
  echo "  Reusing runtime from: $RESOLVED_REUSE"
  ditto "$RESOLVED_REUSE/python" "$RUNTIME_DIR/python"
  ditto "$RESOLVED_REUSE/site-packages" "$RUNTIME_DIR/site-packages"
else
  if ! command -v uv >/dev/null 2>&1; then
    echo "ERROR: 'uv' is required to provision the standalone relocatable Python 3.13 runtime." >&2
    exit 1
  fi

  MANAGED_PY="$(uv python find --managed-python 3.13 2>/dev/null || true)"
  if [ -z "$MANAGED_PY" ]; then
    uv python install 3.13
    MANAGED_PY="$(uv python find --managed-python 3.13)"
  fi
  MANAGED_PY_REAL="$(python3 -c 'import os,sys; print(os.path.realpath(sys.argv[1]))' "$MANAGED_PY")"
  PY_HOME="$(cd "$(dirname "$MANAGED_PY_REAL")/.." && pwd)"

  ditto "$PY_HOME" "$RUNTIME_DIR/python"
  rm -rf \
    "$RUNTIME_DIR/python/lib/python3.13/test" \
    "$RUNTIME_DIR/python/lib/python3.13/idlelib" \
    "$RUNTIME_DIR/python/lib/python3.13/turtledemo" \
    "$RUNTIME_DIR/python/share" || true
  find "$RUNTIME_DIR/python" -type d -name "__pycache__" -exec rm -rf {} + 2>/dev/null || true

  REQ_FILTERED="$STAGE_WORK/requirements-runtime.txt"
  grep -Ev '^\s*(#|$|pytest)' "$REPO_ROOT/api/requirements.txt" > "$REQ_FILTERED"
  if [ "$INCLUDE_VERTEX" -eq 0 ]; then
    grep -Ev 'google-cloud-aiplatform' "$REQ_FILTERED" > "${REQ_FILTERED}.tmp"
    mv "${REQ_FILTERED}.tmp" "$REQ_FILTERED"
  fi

  uv pip install \
    --python "$RUNTIME_DIR/python/bin/python3.13" \
    --target "$RUNTIME_DIR/site-packages" \
    --no-compile \
    -r "$REQ_FILTERED"
fi

find "$RUNTIME_DIR/python" "$RUNTIME_DIR/site-packages" -type d -name "__pycache__" -exec rm -rf {} + 2>/dev/null || true

if [ -f "$RUNTIME_DIR/python/lib/libpython3.13.dylib" ]; then
  chmod u+w "$RUNTIME_DIR/python/lib/libpython3.13.dylib"
  install_name_tool -id "@rpath/libpython3.13.dylib" "$RUNTIME_DIR/python/lib/libpython3.13.dylib"
fi

mkdir -p "$RUNTIME_DIR/no-git"
cp "$REPO_ROOT/macos/Helper/no-git.sh" "$RUNTIME_DIR/no-git/git"
chmod 755 "$RUNTIME_DIR/no-git/git"

rm -f "$RUNTIME_DIR/bin/ostk"
if [ "$OSTK_MODE" = "bundle" ]; then
  FOUND_OSTK=""
  for cand in \
      "${YOUROS_OSTK_BIN:-}" \
      "$(command -v ostk 2>/dev/null || true)" \
      "$HOME/.local/bin/ostk" \
      "/opt/homebrew/bin/ostk" \
      "/usr/local/bin/ostk"; do
    if [ -n "$cand" ] && [ -f "$cand" ] && [ -x "$cand" ]; then
      FOUND_OSTK="$cand"
      break
    fi
  done

  if [ -n "$FOUND_OSTK" ]; then
    cp "$FOUND_OSTK" "$RUNTIME_DIR/bin/ostk"
    chmod 755 "$RUNTIME_DIR/bin/ostk"
    echo "  Bundled ostk binary into Contents/Resources/runtime/bin/ostk"
  elif [ "$MODE" = "public-release" ]; then
    echo "ERROR: --ostk-mode bundle in public-release requires an ostk binary on the build host." >&2
    exit 2
  else
    echo "  WARN: ostk binary not found on host; skipping bundled ostk for $MODE build." >&2
  fi
fi

echo "  Auditing dynamic library dependencies for non-relocatable paths..."
BAD_LINKS="$(
  find "$APP_BUNDLE/Contents" -type f \( -name '*.so' -o -name '*.dylib' -o -perm -111 \) -print0 \
    | while IFS= read -r -d '' f; do
        if file "$f" | grep -q 'Mach-O'; then
          otool -L "$f" 2>/dev/null || true
        fi
      done \
    | grep -E '/opt/homebrew|/Users/|/usr/local/Cellar|/usr/local/opt|/usr/local/lib' || true
)"
if [ -n "$BAD_LINKS" ]; then
  echo "ERROR: Found non-relocatable Homebrew, /usr/local, or personal dynamic library links inside bundle:" >&2
  echo "$BAD_LINKS" >&2
  exit 1
fi

# ---------------------------------------------------------------------------
# 5. Tracked backend source, read-only assets, dist, and secret-file gate
# ---------------------------------------------------------------------------
echo "[5/8] Copying git-tracked backend source, frontend dist, and read-only assets..."

git -C "$REPO_ROOT" ls-files -z -- api | while IFS= read -r -d '' relpath; do
  case "$relpath" in
    api/tests/*|api/.venv/*|api/.pytest_cache/*) continue ;;
    # Developer setup sample; the app never reads it and the secret gate below
    # rejects every .env* file on purpose.
    api/.env.example) continue ;;
  esac
  src="$REPO_ROOT/$relpath"
  [ -f "$src" ] || continue
  dst="$RESOURCES/$relpath"
  mkdir -p "$(dirname "$dst")"
  cp "$src" "$dst"
done

copy_tracked_into_assets() {
  local pathspec="$1"
  local strip_prefix="${2:-}"
  git -C "$REPO_ROOT" ls-files -z -- "$pathspec" 2>/dev/null | while IFS= read -r -d '' relpath; do
    local src="$REPO_ROOT/$relpath"
    [ -f "$src" ] || continue
    local sub="$relpath"
    if [ -n "$strip_prefix" ]; then
      sub="${relpath#"$strip_prefix"}"
    fi
    local dst="$RESOURCES/assets/$sub"
    mkdir -p "$(dirname "$dst")"
    cp "$src" "$dst"
  done
}

copy_tracked_into_assets "agents"
copy_tracked_into_assets "api/migrations" "api/"
copy_tracked_into_assets ".claude/hooks/lib/default-rules.json"
copy_tracked_into_assets ".gemini/policies"
copy_tracked_into_assets "docs/primitives"
copy_tracked_into_assets "config/custom_verbs.jsonl"
copy_tracked_into_assets "youros-track.sh"
copy_tracked_into_assets "scripts/backend_watchdog.sh"
copy_tracked_into_assets "scripts/worktree-reaper.sh"
copy_tracked_into_assets "ops/com.youros.mac-backend.plist.template"
copy_tracked_into_assets "ops/com.youros.mac-watchdog.plist.template"

# Ensure the two Mac launchd plist templates are included even before git staging.
for tpl in "ops/com.youros.mac-backend.plist.template" "ops/com.youros.mac-watchdog.plist.template"; do
  if [ -f "$REPO_ROOT/$tpl" ] && [ ! -f "$RESOURCES/assets/$tpl" ]; then
    mkdir -p "$(dirname "$RESOURCES/assets/$tpl")"
    cp "$REPO_ROOT/$tpl" "$RESOURCES/assets/$tpl"
  fi
done

[ -f "$RESOURCES/assets/youros-track.sh" ] && chmod 755 "$RESOURCES/assets/youros-track.sh"
[ -f "$RESOURCES/assets/scripts/backend_watchdog.sh" ] && chmod 755 "$RESOURCES/assets/scripts/backend_watchdog.sh"

cp -R "$REPO_ROOT/app/dist/." "$RESOURCES/dist/"

# The engine reports this version. If it reads older than the app, the app
# thinks an update is pending and restarts the engine on every open.
printf '%s\n' "$APP_VERSION" > "$RESOURCES/assets/VERSION"

# Hard forbidden-secret-file gate across bundled app code/assets (excluding Python certifi root CA pem).
FORBIDDEN_BUNDLE_FILES="$(
  {
    find "$RESOURCES/api" "$RESOURCES/assets" "$RESOURCES/dist" "$MACOS_DIR" \
      \( -name '.env' -o -name '.env.*' -o -name '.ostk' -o -name '.coverage' -o -name '*.key' -o -name '*.crt' -o -name '*.pem' \) \
      2>/dev/null || true
    find "$RUNTIME_DIR" \
      \( -name '.env' -o -name '.env.*' -o -name '.ostk' -o -name '.coverage' -o -name '*.key' \) \
      2>/dev/null || true
  } | sed '/^$/d'
)"
if [ -n "$FORBIDDEN_BUNDLE_FILES" ]; then
  echo "ERROR: Forbidden secret, certificate, or local state files found inside bundle:" >&2
  echo "$FORBIDDEN_BUNDLE_FILES" >&2
  exit 1
fi

# ---------------------------------------------------------------------------
# 6. AppIcon.icns generation
# ---------------------------------------------------------------------------
echo "[6/8] Installing AppIcon.icns..."

if [ -f "$REPO_ROOT/macos/Resources/AppIcon.icns" ]; then
  cp "$REPO_ROOT/macos/Resources/AppIcon.icns" "$RESOURCES/AppIcon.icns"
else
  ICONSET_DIR="$STAGE_WORK/AppIcon.iconset"
  mkdir -p "$ICONSET_DIR"
  PYTHONPATH="$RUNTIME_DIR/site-packages" "$RUNTIME_DIR/python/bin/python3.13" - "$ICONSET_DIR" <<'PYICON'
import pathlib
import struct
import sys
import zlib

iconset = pathlib.Path(sys.argv[1])
sizes = [
    ("icon_16x16.png", 16),
    ("icon_16x16@2x.png", 32),
    ("icon_32x32.png", 32),
    ("icon_32x32@2x.png", 64),
    ("icon_128x128.png", 128),
    ("icon_128x128@2x.png", 256),
    ("icon_256x256.png", 256),
    ("icon_256x256@2x.png", 512),
    ("icon_512x512.png", 512),
    ("icon_512x512@2x.png", 1024),
]

try:
    from PIL import Image, ImageDraw

    master = Image.new("RGBA", (1024, 1024), (0, 0, 0, 0))
    draw = ImageDraw.Draw(master)
    draw.rounded_rectangle(
        [(64, 64), (960, 960)],
        radius=210,
        fill=(15, 23, 42, 255),
        outline=(56, 189, 248, 255),
        width=20,
    )
    draw.rounded_rectangle(
        [(220, 260), (804, 764)],
        radius=96,
        fill=(30, 41, 59, 255),
        outline=(125, 211, 252, 220),
        width=14,
    )
    draw.ellipse([(330, 420), (470, 560)], fill=(56, 189, 248, 255))
    draw.rounded_rectangle([(520, 445), (715, 485)], radius=20, fill=(226, 232, 240, 255))
    draw.rounded_rectangle([(520, 515), (665, 555)], radius=20, fill=(148, 163, 184, 255))

    for filename, px in sizes:
        resized = master.resize((px, px), Image.Resampling.LANCZOS)
        resized.save(iconset / filename, format="PNG")
except Exception:
    def write_solid_png(dest: pathlib.Path, px: int) -> None:
        row = b"\x00" + (b"\x0f\x17\x2a\xff" * px)
        raw = row * px
        def chunk(tag: bytes, payload: bytes) -> bytes:
            return (
                struct.pack(">I", len(payload))
                + tag
                + payload
                + struct.pack(">I", zlib.crc32(tag + payload) & 0xFFFFFFFF)
            )
        ihdr = struct.pack(">IIBBBBB", px, px, 8, 6, 0, 0, 0)
        png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b"")
        dest.write_bytes(png)

    for filename, px in sizes:
        write_solid_png(iconset / filename, px)
PYICON
  iconutil -c icns "$ICONSET_DIR" -o "$RESOURCES/AppIcon.icns"
fi

if [ ! -s "$RESOURCES/AppIcon.icns" ]; then
  echo "ERROR: Failed to produce Contents/Resources/AppIcon.icns." >&2
  exit 1
fi

# ---------------------------------------------------------------------------
# 7. Uniform Hardened Runtime Codesigning + TeamIdentifier Parity Check
# ---------------------------------------------------------------------------
echo "[7/8] Signing all embedded Mach-O binaries, helpers, and bundle (identity: $SIGN_IDENTITY)..."

if [ "$MODE" = "public-release" ] || [ -n "$NOTARY_PROFILE" ]; then
  TS_FLAG="--timestamp"
else
  TS_FLAG="--timestamp=none"
fi

# Hardened Runtime enforces Library Validation, which requires every loaded
# Python .dylib/.so to share a TeamIdentifier. Ad-hoc signatures ("-") have no
# TeamIdentifier, so only apply --options runtime with a real signing identity.
CODESIGN_OPTS=(--force "$TS_FLAG")
if [ "$SIGN_IDENTITY" != "-" ]; then
  CODESIGN_OPTS+=(--options runtime)
else
  echo "  Ad-hoc signing (--allow-adhoc): skipping Hardened Runtime (--options runtime) so bundled Python libraries can load."
fi

find "$RUNTIME_DIR" -type f \( -name '*.so' -o -name '*.dylib' -o -perm -111 \) -print0 | while IFS= read -r -d '' bin; do
  if file "$bin" | grep -q 'Mach-O'; then
    if [ "$bin" = "$RUNTIME_DIR/bin/ostk" ]; then
      # The official ostk ships with permissions it needs to run; keep them.
      codesign "${CODESIGN_OPTS[@]}" --preserve-metadata=entitlements --sign "$SIGN_IDENTITY" "$bin"
      continue
    fi
    codesign "${CODESIGN_OPTS[@]}" --sign "$SIGN_IDENTITY" "$bin"
  fi
done

if [ -d "$CONTENTS/Frameworks" ]; then
  find "$CONTENTS/Frameworks" -type f \( -name '*.so' -o -name '*.dylib' -o -perm -111 \) -print0 | while IFS= read -r -d '' bin; do
    if file "$bin" | grep -q 'Mach-O'; then
      codesign "${CODESIGN_OPTS[@]}" --sign "$SIGN_IDENTITY" "$bin"
    fi
  done
  find "$CONTENTS/Frameworks" -maxdepth 2 -name '*.framework' -print0 | while IFS= read -r -d '' fw; do
    codesign "${CODESIGN_OPTS[@]}" --sign "$SIGN_IDENTITY" "$fw"
  done
fi

for helper in "$MACOS_DIR"/*; do
  [ -e "$helper" ] || continue
  [ "$(basename "$helper")" = "yourOS" ] && continue
  codesign "${CODESIGN_OPTS[@]}" --sign "$SIGN_IDENTITY" "$helper"
done

# Hardened Runtime silently denies the microphone unless the main app is signed
# with the audio-input entitlement, so voice capture needs this file.
APP_ENTITLEMENTS="$REPO_ROOT/macos/Resources/yourOS.entitlements"
codesign "${CODESIGN_OPTS[@]}" --entitlements "$APP_ENTITLEMENTS" --sign "$SIGN_IDENTITY" "$MACOS_DIR/yourOS"
codesign "${CODESIGN_OPTS[@]}" --entitlements "$APP_ENTITLEMENTS" --sign "$SIGN_IDENTITY" "$APP_BUNDLE"
codesign --verify --deep --strict "$APP_BUNDLE"
SIGNED_ENTITLEMENTS="$(codesign -d --entitlements - --xml "$APP_BUNDLE" 2>/dev/null || true)"
case "$SIGNED_ENTITLEMENTS" in
  *com.apple.security.device.audio-input*) ;;
  *)
    echo "ERROR: Signed yourOS.app is missing the microphone entitlement, so voice capture would not work." >&2
    exit 1
    ;;
esac

if [ "$SIGN_IDENTITY" != "-" ]; then
  OUTER_TEAM_ID="$(codesign -dv "$APP_BUNDLE" 2>&1 | awk -F= '/^TeamIdentifier=/{print $2; exit}')"
  if [ -z "$OUTER_TEAM_ID" ] || [ "$OUTER_TEAM_ID" = "not set" ]; then
    echo "ERROR: Outer bundle '$APP_BUNDLE' has no TeamIdentifier under non-adhoc identity '$SIGN_IDENTITY'." >&2
    exit 1
  fi

  TEAM_MISMATCH=0
  while IFS= read -r -d '' bin; do
    if file "$bin" | grep -q 'Mach-O'; then
      INNER_TEAM_ID="$(codesign -dv "$bin" 2>&1 | awk -F= '/^TeamIdentifier=/{print $2; exit}')"
      if [ "$INNER_TEAM_ID" != "$OUTER_TEAM_ID" ]; then
        echo "ERROR: TeamIdentifier mismatch on '$bin': found '${INNER_TEAM_ID:-none}', expected '$OUTER_TEAM_ID'." >&2
        TEAM_MISMATCH=1
      fi
    fi
  done < <(find "$APP_BUNDLE/Contents" -type f \( -name '*.so' -o -name '*.dylib' -o -perm -111 \) -print0)

  if [ "$TEAM_MISMATCH" -ne 0 ]; then
    echo "ERROR: Aborting build due to Hardened Runtime TeamIdentifier mismatch inside yourOS.app." >&2
    exit 1
  fi
  echo "  Verified uniform TeamIdentifier ($OUTER_TEAM_ID) across all embedded Mach-O binaries."
fi

# ---------------------------------------------------------------------------
# 8. DMG Packaging, Signing, Notarization, Stapling, and Gatekeeper Check
# ---------------------------------------------------------------------------
DMG_PATH="$OUT_DIR/yourOS.dmg"
if [ "$SKIP_DMG" -eq 0 ]; then
  echo "[8/8] Packaging $DMG_PATH..."

  # Approve the app itself first and attach Apple's ticket to it, so the copy a
  # person drags to Applications still opens on a Mac that is offline.
  if [ -n "$NOTARY_PROFILE" ]; then
    APP_ZIP="$STAGE_WORK/yourOS-notarize.zip"
    ditto -c -k --keepParent "$APP_BUNDLE" "$APP_ZIP"
    echo "  Submitting yourOS.app for Apple notarization (profile: $NOTARY_PROFILE)..."
    xcrun notarytool submit "$APP_ZIP" --keychain-profile "$NOTARY_PROFILE" --wait
    xcrun stapler staple "$APP_BUNDLE"
    xcrun stapler validate "$APP_BUNDLE"
    rm -f "$APP_ZIP"
  fi

  bash "$REPO_ROOT/scripts/make-mac-dmg.sh" "$APP_BUNDLE" "$DMG_PATH"

  if [ "$SIGN_IDENTITY" != "-" ]; then
    codesign --force "$TS_FLAG" --sign "$SIGN_IDENTITY" "$DMG_PATH"
    codesign --verify "$DMG_PATH"
  fi

  if [ -n "$NOTARY_PROFILE" ]; then
    echo "  Submitting $DMG_PATH for Apple notarization (profile: $NOTARY_PROFILE)..."
    xcrun notarytool submit "$DMG_PATH" --keychain-profile "$NOTARY_PROFILE" --wait
    xcrun stapler staple "$DMG_PATH"
    xcrun stapler validate "$DMG_PATH"
    spctl -a -t open --context context:primary-signature -v "$DMG_PATH"

    VERIFY_MNT="$STAGE_WORK/verify-mnt"
    mkdir -p "$VERIFY_MNT"
    if hdiutil attach "$DMG_PATH" -readonly -nobrowse -mountpoint "$VERIFY_MNT" >/dev/null; then
      spctl -a -t exec -vv "$VERIFY_MNT/yourOS.app"
      hdiutil detach "$VERIFY_MNT" -quiet || true
    fi
  fi
else
  echo "[8/8] Skipping DMG creation (--skip-dmg)."
fi

echo "--- Artifact Summary (Static Only, Bundle Never Launched) ---"
du -sh "$RUNTIME_DIR/python" "$RUNTIME_DIR/site-packages" "$RESOURCES/api" "$RESOURCES/dist" "$APP_BUNDLE"
if [ "$SKIP_DMG" -eq 0 ] && [ -f "$DMG_PATH" ]; then
  du -sh "$DMG_PATH"
fi
if [ -x "$REPO_ROOT/scripts/verify-mac-bundle-static.sh" ]; then
  if [ "$MODE" = "public-release" ]; then
    bash "$REPO_ROOT/scripts/verify-mac-bundle-static.sh" --mode public-release "$APP_BUNDLE"
  else
    bash "$REPO_ROOT/scripts/verify-mac-bundle-static.sh" --mode "$MODE" "$APP_BUNDLE"
  fi
fi
echo "Successfully built native macOS bundle at: $APP_BUNDLE"
