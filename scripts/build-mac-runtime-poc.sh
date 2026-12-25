#!/usr/bin/env bash
# Track 0 Proof of Concept: assemble a relocatable Apple Silicon standalone
# Python + yourOS backend + built UI inside a temporary macOS .app bundle,
# verify zero Homebrew/user-path dynamic links, sign with Hardened Runtime,
# and report exact size measurements.
#
# Usage:
#   bash scripts/build-mac-runtime-poc.sh [--out /tmp/youros-poc] [--without-vertex] [--sign-identity "-"]

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
OUT_DIR="/tmp/youros-mac-poc"
INCLUDE_VERTEX=1
SIGN_IDENTITY="${APPLE_SIGN_IDENTITY:--}"
SKIP_FRONTEND_BUILD=0

while [ $# -gt 0 ]; do
  case "$1" in
    --out)
      OUT_DIR="$2"
      shift 2
      ;;
    --without-vertex)
      INCLUDE_VERTEX=0
      shift
      ;;
    --sign-identity)
      SIGN_IDENTITY="$2"
      shift 2
      ;;
    --skip-frontend-build)
      SKIP_FRONTEND_BUILD=1
      shift
      ;;
    *)
      echo "Unknown option: $1" >&2
      exit 1
      ;;
  esac
done

ARCH="$(uname -m)"
if [ "$ARCH" != "arm64" ]; then
  echo "This Track 0 PoC targets Apple Silicon (arm64); detected $ARCH" >&2
  exit 1
fi

if ! command -v uv >/dev/null 2>&1; then
  echo "uv is required to locate the standalone relocatable Python runtime." >&2
  exit 1
fi

MANAGED_PY="$(uv python find --managed-python 3.13 2>/dev/null || true)"
if [ -z "$MANAGED_PY" ]; then
  uv python install 3.13
  MANAGED_PY="$(uv python find --managed-python 3.13)"
fi
MANAGED_PY_REAL="$(python3 -c 'import os,sys; print(os.path.realpath(sys.argv[1]))' "$MANAGED_PY")"
PY_HOME="$(cd "$(dirname "$MANAGED_PY_REAL")/.." && pwd)"

echo "Using standalone Python root: $PY_HOME"

if [ "$SKIP_FRONTEND_BUILD" -eq 0 ]; then
  echo "Building frontend bundle (app/dist)..."
  (cd "$REPO_ROOT/app" && npm run build >/dev/null)
fi

if [ ! -f "$REPO_ROOT/app/dist/index.html" ]; then
  echo "Missing built frontend at $REPO_ROOT/app/dist/index.html" >&2
  exit 1
fi

APP_BUNDLE="$OUT_DIR/yourOS.app"
CONTENTS="$APP_BUNDLE/Contents"
MACOS_DIR="$CONTENTS/MacOS"
RESOURCES="$CONTENTS/Resources"
RUNTIME_DIR="$RESOURCES/runtime"

rm -rf "$APP_BUNDLE"
mkdir -p "$MACOS_DIR" "$RUNTIME_DIR" "$RESOURCES/api" "$RESOURCES/dist" "$RESOURCES/assets"

echo "Copying standalone relocatable Python runtime..."
cp -R "$PY_HOME" "$RUNTIME_DIR/python"
# Strip test suites, idle, tkinter docs, and __pycache__ from bundled stdlib to keep bundle lean.
rm -rf \
  "$RUNTIME_DIR/python/lib/python3.13/test" \
  "$RUNTIME_DIR/python/lib/python3.13/idlelib" \
  "$RUNTIME_DIR/python/lib/python3.13/turtledemo" \
  "$RUNTIME_DIR/python/share" || true
find "$RUNTIME_DIR/python" -type d -name "__pycache__" -exec rm -rf {} + 2>/dev/null || true

REQ_FILTERED="$(mktemp /tmp/youros_poc_req.XXXXXX.txt)"
trap 'rm -f "$REQ_FILTERED"' EXIT
grep -Ev '^\s*(#|$|pytest)' "$REPO_ROOT/api/requirements.txt" > "$REQ_FILTERED"
if [ "$INCLUDE_VERTEX" -eq 0 ]; then
  grep -Ev 'google-cloud-aiplatform' "$REQ_FILTERED" > "${REQ_FILTERED}.tmp"
  mv "${REQ_FILTERED}.tmp" "$REQ_FILTERED"
fi

echo "Installing runtime Python packages into relocatable site-packages..."
uv pip install \
  --python "$RUNTIME_DIR/python/bin/python3.13" \
  --target "$RUNTIME_DIR/site-packages" \
  --no-compile \
  -r "$REQ_FILTERED"

find "$RUNTIME_DIR/site-packages" -type d -name "__pycache__" -exec rm -rf {} + 2>/dev/null || true

echo "Copying git-tracked backend source, built frontend, and read-only assets..."
# Copy ONLY git-tracked files under api/ (excluding tests) so untracked secrets
# like api/.env, api/.ostk/, and api/.coverage can NEVER enter the app bundle.
git -C "$REPO_ROOT" ls-files -z -- api | while IFS= read -r -d '' relpath; do
  case "$relpath" in
    api/tests/*|api/.venv/*|api/.pytest_cache/*) continue ;;
  esac
  src="$REPO_ROOT/$relpath"
  [ -f "$src" ] || continue
  dst="$RESOURCES/$relpath"
  mkdir -p "$(dirname "$dst")"
  cp "$src" "$dst"
done

# Hard fail if any secret, env, coverage, or runtime state file entered the bundle.
FORBIDDEN_BUNDLE_FILES="$(find "$RESOURCES/api" \( -name '.env' -o -name '.env.*' -o -name '.ostk' -o -name '.coverage' -o -name '*.key' -o -name '*.crt' -o -name '*.pem' \) 2>/dev/null || true)"
if [ -n "$FORBIDDEN_BUNDLE_FILES" ]; then
  echo "ERROR: Forbidden secret or runtime files found inside bundle:" >&2
  echo "$FORBIDDEN_BUNDLE_FILES" >&2
  exit 1
fi

cp -R "$REPO_ROOT/app/dist/." "$RESOURCES/dist/"
if [ -d "$REPO_ROOT/agents" ]; then
  git -C "$REPO_ROOT" ls-files -z -- agents | while IFS= read -r -d '' relpath; do
    src="$REPO_ROOT/$relpath"
    [ -f "$src" ] || continue
    dst="$RESOURCES/assets/$relpath"
    mkdir -p "$(dirname "$dst")"
    cp "$src" "$dst"
  done
fi
if [ -d "$REPO_ROOT/api/migrations" ]; then
  git -C "$REPO_ROOT" ls-files -z -- api/migrations | while IFS= read -r -d '' relpath; do
    src="$REPO_ROOT/$relpath"
    [ -f "$src" ] || continue
    subpath="${relpath#api/}"
    dst="$RESOURCES/assets/$subpath"
    mkdir -p "$(dirname "$dst")"
    cp "$src" "$dst"
  done
fi

cat > "$CONTENTS/Info.plist" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleDevelopmentRegion</key>
  <string>en</string>
  <key>CFBundleExecutable</key>
  <string>youros-backend-poc</string>
  <key>CFBundleIdentifier</key>
  <string>com.getyouros.poc</string>
  <key>CFBundleInfoDictionaryVersion</key>
  <string>6.0</string>
  <key>CFBundleName</key>
  <string>yourOS</string>
  <key>CFBundlePackageType</key>
  <string>APPL</string>
  <key>CFBundleShortVersionString</key>
  <string>0.1.0</string>
  <key>CFBundleVersion</key>
  <string>1</string>
  <key>LSMinimumSystemVersion</key>
  <string>14.0</string>
</dict>
</plist>
PLIST

cat > "$MACOS_DIR/youros-backend-poc" <<'LAUNCHER'
#!/bin/sh
set -eu
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
RESOURCES_DIR="$(cd "$SCRIPT_DIR/../Resources" && pwd)"
export MYOS_ENV="${MYOS_ENV:-production}"
export YOUROS_DIST_DIR="$RESOURCES_DIR/dist"
export YOUROS_APP_ASSETS_DIR="$RESOURCES_DIR/assets"
export YOUROS_MIGRATIONS_DIR="$RESOURCES_DIR/assets/migrations"
export PYTHONPATH="$RESOURCES_DIR/api:$RESOURCES_DIR/runtime/site-packages"
export PYTHONDONTWRITEBYTECODE=1
PORT="${PORT:-18765}"
exec "$RESOURCES_DIR/runtime/python/bin/python3.13" -m uvicorn main:app --host 127.0.0.1 --port "$PORT" --no-access-log
LAUNCHER
chmod +x "$MACOS_DIR/youros-backend-poc"

echo "Rewriting libpython install_name for clean relocation..."
if [ -f "$RUNTIME_DIR/python/lib/libpython3.13.dylib" ]; then
  chmod u+w "$RUNTIME_DIR/python/lib/libpython3.13.dylib"
  install_name_tool -id "@rpath/libpython3.13.dylib" "$RUNTIME_DIR/python/lib/libpython3.13.dylib"
fi

echo "Checking dynamic library dependencies for Homebrew or personal paths..."
BAD_LINKS="$(find "$RUNTIME_DIR" -type f \( -name '*.so' -o -name '*.dylib' \) -print0 | xargs -0 otool -L 2>/dev/null | grep -E '/opt/homebrew|/Users/|/usr/local/Cellar' || true)"
if [ -n "$BAD_LINKS" ]; then
  echo "ERROR: Found non-relocatable dynamic library links:" >&2
  echo "$BAD_LINKS" >&2
  exit 1
fi
echo "PASS: Zero /opt/homebrew or /Users dynamic library links."

echo "Signing embedded binaries and bundle with Hardened Runtime (identity: $SIGN_IDENTITY)..."
find "$RUNTIME_DIR" -type f \( -name '*.so' -o -name '*.dylib' -o -perm -111 \) -print0 | while IFS= read -r -d '' bin; do
  if file "$bin" | grep -q 'Mach-O'; then
    codesign --force --options runtime --sign "$SIGN_IDENTITY" "$bin"
  fi
done
codesign --force --options runtime --sign "$SIGN_IDENTITY" "$APP_BUNDLE"
codesign --verify --deep --strict "$APP_BUNDLE"
echo "PASS: codesign --verify --deep --strict succeeded."

echo "--- Bundle Size Breakdown ---"
du -sh "$RUNTIME_DIR/python" "$RUNTIME_DIR/site-packages" "$RESOURCES/api" "$RESOURCES/dist" "$APP_BUNDLE"
echo "Built PoC bundle at: $APP_BUNDLE"
