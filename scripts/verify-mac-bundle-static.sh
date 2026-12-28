#!/usr/bin/env bash
# Non-launching static inspection for yourOS.app (and optional .dmg).
# Never calls `open` and never executes any binary inside the bundle.
# Reports quarantine status, code signature, nested TeamIdentifier parity,
# machine-specific dylib links, and Gatekeeper distribution eligibility.

set -euo pipefail

MODE="internal"
APP_BUNDLE=""
DMG_PATH=""

print_usage() {
  cat <<'USAGE'
Usage: bash scripts/verify-mac-bundle-static.sh [--mode dev|internal|public-release] [--dmg <path>] <path/to/yourOS.app>
USAGE
}

while [ $# -gt 0 ]; do
  case "$1" in
    --mode)
      [ $# -ge 2 ] || { echo "ERROR: --mode requires an argument." >&2; exit 1; }
      MODE="$2"
      shift 2
      ;;
    --dmg)
      [ $# -ge 2 ] || { echo "ERROR: --dmg requires a path." >&2; exit 1; }
      DMG_PATH="$2"
      shift 2
      ;;
    -h|--help)
      print_usage
      exit 0
      ;;
    *)
      if [ -z "$APP_BUNDLE" ]; then
        APP_BUNDLE="$1"
        shift
      else
        echo "ERROR: Unexpected argument: $1" >&2
        exit 1
      fi
      ;;
  esac
done

if [ -z "$APP_BUNDLE" ] || [ ! -d "$APP_BUNDLE" ]; then
  echo "ERROR: App bundle directory not found: ${APP_BUNDLE:-<none>}" >&2
  exit 1
fi

case "$MODE" in
  dev|internal|public-release) ;;
  *)
    echo "ERROR: Invalid --mode '$MODE'. Expected dev, internal, or public-release." >&2
    exit 1
    ;;
esac

echo "=== Static Mac Bundle Check (non-launching, mode=$MODE) ==="
echo "Bundle: $APP_BUNDLE"

# 1. Quarantine attribute check (never clear or launch a quarantined artifact)
QUARANTINE_ATTR="$(xattr -p com.apple.quarantine "$APP_BUNDLE" 2>/dev/null || true)"
if [ -n "$QUARANTINE_ATTR" ]; then
  echo "QUARANTINE: PRESENT ($QUARANTINE_ATTR) - routine check will NOT launch this build."
  if [ "$MODE" = "public-release" ]; then
    echo "ERROR: Quarantined bundle is not approved for public release verification." >&2
    exit 2
  fi
else
  echo "QUARANTINE: none"
fi

# 1b. Files the background engine needs at launch. These must match the paths in
# macos/Sources/YourOSCore/TrampolineInstaller.swift, or yourOS opens but never starts.
if [ -d "$APP_BUNDLE/Contents/Resources/runtime" ] || [ "$MODE" = "public-release" ]; then
  MISSING_ENGINE_FILES=0
  for needed in \
      runtime/python/bin/python3.13 \
      runtime/site-packages/uvicorn \
      runtime/bin/ostk \
      runtime/no-git/git \
      assets/scripts/worktree-reaper.sh \
      api/main.py \
      dist/index.html \
      assets/migrations \
      assets/scripts/backend_watchdog.sh; do
    if [ ! -e "$APP_BUNDLE/Contents/Resources/$needed" ]; then
      [ "$needed" = "runtime/bin/ostk" ] && [ "$MODE" != "public-release" ] && continue
      echo "ERROR: Missing from the app, so yourOS could not start: Contents/Resources/$needed" >&2
      MISSING_ENGINE_FILES=1
    fi
  done
  if [ ! -x "$APP_BUNDLE/Contents/MacOS/yourOS-background" ]; then
    echo "ERROR: Missing from the app: Contents/MacOS/yourOS-background" >&2
    MISSING_ENGINE_FILES=1
  fi
  APP_VERSION="$(/usr/libexec/PlistBuddy -c 'Print CFBundleShortVersionString' "$APP_BUNDLE/Contents/Info.plist" 2>/dev/null || true)"
  ENGINE_VERSION="$(cat "$APP_BUNDLE/Contents/Resources/assets/VERSION" 2>/dev/null || true)"
  if [ "$ENGINE_VERSION" != "$APP_VERSION" ]; then
    echo "ERROR: The app says version '$APP_VERSION' but its engine says '${ENGINE_VERSION:-nothing}'." >&2
    MISSING_ENGINE_FILES=1
  fi
  [ "$MISSING_ENGINE_FILES" -eq 0 ] || exit 2
  echo "ENGINE_FILES: PASS"
fi

# 2. Deep strict signature verification (static)
codesign --verify --deep --strict "$APP_BUNDLE"
echo "CODESIGN_VERIFY: PASS (deep strict)"

# 3. Signature metadata (Authority, TeamIdentifier, Identifier)
CODESIGN_INFO="$(codesign -dvvv "$APP_BUNDLE" 2>&1 || true)"
echo "$CODESIGN_INFO" | grep -E '^(Identifier|Format|Signature|Authority|TeamIdentifier|Timestamp)=' || true

OUTER_TEAM_ID="$(printf '%s\n' "$CODESIGN_INFO" | awk -F= '/^TeamIdentifier=/{print $2; exit}')"
HAS_DEV_ID=0
if printf '%s\n' "$CODESIGN_INFO" | grep -q '^Authority=Developer ID Application:'; then
  HAS_DEV_ID=1
fi

# 4. Nested Mach-O TeamIdentifier parity & machine-specific dylib check
TEAM_MISMATCH=0
BAD_DYLIBS=""
while IFS= read -r -d '' bin; do
  if file "$bin" | grep -q 'Mach-O'; then
    if [ -n "$OUTER_TEAM_ID" ] && [ "$OUTER_TEAM_ID" != "not set" ]; then
      INNER_TEAM_ID="$(codesign -dv "$bin" 2>&1 | awk -F= '/^TeamIdentifier=/{print $2; exit}')"
      if [ "$INNER_TEAM_ID" != "$OUTER_TEAM_ID" ]; then
        echo "ERROR: TeamIdentifier mismatch on '$bin': found '${INNER_TEAM_ID:-none}', expected '$OUTER_TEAM_ID'." >&2
        TEAM_MISMATCH=1
      fi
    fi
    LINKS="$(otool -L "$bin" 2>/dev/null | grep -E '/opt/homebrew|/Users/|/usr/local/Cellar|/usr/local/opt|/usr/local/lib' || true)"
    if [ -n "$LINKS" ]; then
      BAD_DYLIBS="${BAD_DYLIBS}${bin}: ${LINKS}"$'\n'
    fi
  fi
done < <(find "$APP_BUNDLE/Contents" -type f \( -name '*.so' -o -name '*.dylib' -o -perm -111 \) -print0)

if [ "$TEAM_MISMATCH" -ne 0 ]; then
  exit 1
fi
if [ -n "$BAD_DYLIBS" ]; then
  echo "ERROR: Machine-specific or Homebrew dynamic library links found:" >&2
  echo "$BAD_DYLIBS" >&2
  exit 1
fi
echo "DYLIB_AUDIT: PASS (zero /opt/homebrew, /Users/, or /usr/local links)"

# 5. Distribution eligibility assessment (static spctl policy check, never opens app)
SPCTL_OUT="$(spctl -a -t exec -vv "$APP_BUNDLE" 2>&1 || true)"
SPCTL_STATUS=$?
if printf '%s\n' "$SPCTL_OUT" | grep -qi 'accepted' && [ "$HAS_DEV_ID" -eq 1 ] && [ -z "$QUARANTINE_ATTR" ]; then
  echo "DISTRIBUTION_ELIGIBILITY: ACCEPTED"
  printf '%s\n' "$SPCTL_OUT"
else
  echo "DISTRIBUTION_ELIGIBILITY: NOT_ELIGIBLE_FOR_PUBLIC_DISTRIBUTION (internal/ad-hoc or unnotarized)"
  printf '%s\n' "$SPCTL_OUT"
  if [ "$MODE" = "public-release" ]; then
    echo "ERROR: Bundle is not eligible for public distribution (requires Developer ID Application + notarization)." >&2
    exit 2
  fi
fi

if [ -n "$DMG_PATH" ] && [ -f "$DMG_PATH" ]; then
  codesign --verify "$DMG_PATH" 2>/dev/null || echo "DMG_CODESIGN: unsigned/ad-hoc ($DMG_PATH)"
  DMG_SPCTL="$(spctl -a -t open --context context:primary-signature -v "$DMG_PATH" 2>&1 || true)"
  echo "DMG_ASSESSMENT: $DMG_SPCTL"
fi
