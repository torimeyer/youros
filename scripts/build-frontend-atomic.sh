#!/usr/bin/env bash
# build-frontend-atomic.sh
#
# Builds the frontend static bundle into an isolated staging directory on the
# same filesystem as app/dist, retains recent hashed asset chunks so open
# browser tabs can still lazy-load routes prior to refresh, validates the
# staged index.html, and atomically swaps app/dist in place (task ->3111).
#
# Configurable environment variables:
#   APP_DIR                  Frontend app directory (default: <repo>/app)
#   DIST_DIR                 Target static bundle directory (default: $APP_DIR/dist)
#   BUILD_CMD                Optional override command that populates $STAGE_DIR
#   CHUNK_RETENTION_MINUTES  Minutes to retain prior hashed chunks (default: 1440)

set -euo pipefail

APP_DIR="${APP_DIR:-$(cd "$(dirname "$0")/../app" && pwd)}"
DIST_DIR="${DIST_DIR:-$APP_DIR/dist}"
BUILD_CMD="${BUILD_CMD:-}"
CHUNK_RETENTION_MINUTES="${CHUNK_RETENTION_MINUTES:-1440}"

DIST_PARENT="$(dirname "$DIST_DIR")"
mkdir -p "$DIST_PARENT"
DIST_DIR="$(cd "$DIST_PARENT" && pwd)/$(basename "$DIST_DIR")"

STAGE_DIR="${DIST_DIR}.next.$$"
PREV_DIR="${DIST_DIR}.prev.$$"
LOCK_DIR="${DIST_DIR}.swap.lock"
LOCK_HELD=0

cleanup() {
  local rc=$?
  trap - EXIT INT TERM
  if [ ! -e "$DIST_DIR" ] && [ -d "$PREV_DIR" ]; then
    mv "$PREV_DIR" "$DIST_DIR" 2>/dev/null || true
  fi
  if [ "$LOCK_HELD" -eq 1 ]; then
    rm -rf "$LOCK_DIR" 2>/dev/null || true
    LOCK_HELD=0
  fi
  rm -rf "$STAGE_DIR" "$PREV_DIR" 2>/dev/null || true
  exit "$rc"
}

on_signal() {
  exit 130
}

trap cleanup EXIT
trap on_signal INT TERM

file_mtime_epoch() {
  local path="$1"
  stat -f '%m' "$path" 2>/dev/null || stat -c '%Y' "$path" 2>/dev/null || true
}

write_build_manifest() {
  local stage_dir="$1"
  local manifest_path="$stage_dir/.build-manifest"
  : > "$manifest_path"
  if [ -d "$stage_dir/assets" ]; then
    while IFS= read -r -d '' f; do
      printf '%s\n' "${f##*/}"
    done < <(find "$stage_dir/assets" -maxdepth 1 -type f -print0) | LC_ALL=C sort > "$manifest_path"
  fi
}

acquire_swap_lock() {
  local attempts=0
  local max_attempts=600
  local missing_pid_attempts=0
  local missing_pid_limit=20
  local missing_pid_stale_seconds=2
  while true; do
    if mkdir "$LOCK_DIR" 2>/dev/null; then
      LOCK_HELD=1
      break
    fi
    if [ -f "$LOCK_DIR/pid" ]; then
      local holder_pid
      holder_pid="$(cat "$LOCK_DIR/pid" 2>/dev/null || true)"
      if [ -n "$holder_pid" ]; then
        missing_pid_attempts=0
        if ! kill -0 "$holder_pid" 2>/dev/null; then
          rm -rf "$LOCK_DIR" 2>/dev/null || true
          continue
        fi
      else
        missing_pid_attempts=$((missing_pid_attempts + 1))
      fi
    else
      missing_pid_attempts=$((missing_pid_attempts + 1))
    fi

    if [ "$missing_pid_attempts" -gt 0 ]; then
      local lock_mtime now_epoch lock_age
      lock_mtime="$(file_mtime_epoch "$LOCK_DIR")"
      now_epoch="$(date +%s)"
      lock_age=0
      if [ -n "$lock_mtime" ] && [ "$now_epoch" -ge "$lock_mtime" ]; then
        lock_age=$((now_epoch - lock_mtime))
      fi
      if [ "$lock_age" -ge "$missing_pid_stale_seconds" ] || [ "$missing_pid_attempts" -ge "$missing_pid_limit" ]; then
        if [ ! -s "$LOCK_DIR/pid" ]; then
          rm -rf "$LOCK_DIR" 2>/dev/null || true
          missing_pid_attempts=0
          continue
        fi
      fi
    fi

    attempts=$((attempts + 1))
    if [ "$attempts" -ge "$max_attempts" ]; then
      echo "build-frontend-atomic: timed out waiting for swap lock $LOCK_DIR" >&2
      exit 1
    fi
    sleep 0.05
  done
  printf '%s\n' "$$" > "$LOCK_DIR/pid.$$"
  mv -f "$LOCK_DIR/pid.$$" "$LOCK_DIR/pid"
}

release_swap_lock() {
  if [ "$LOCK_HELD" -eq 1 ]; then
    rm -rf "$LOCK_DIR" 2>/dev/null || true
    LOCK_HELD=0
  fi
}

# Kernel-level single-syscall directory exchange where available (APFS/HFS+
# renamex_np RENAME_SWAP on macOS; renameat2 RENAME_EXCHANGE on Linux). Falls
# back to POSIX two-step mv with rollback when unsupported.
atomic_exchange_dirs() {
  local src="$1"
  local dst="$2"
  if [ "${FORCE_POSIX_SWAP:-0}" = "1" ]; then
    return 1
  fi
  command -v python3 >/dev/null 2>&1 || return 1
  python3 - "$src" "$dst" <<'PY' 2>/dev/null
import ctypes, os, sys
src = os.fsencode(sys.argv[1])
dst = os.fsencode(sys.argv[2])
libc = ctypes.CDLL(None, use_errno=True)
if hasattr(libc, "renamex_np"):
    fn = libc.renamex_np
    fn.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint]
    fn.restype = ctypes.c_int
    sys.exit(0 if fn(src, dst, 0x00000002) == 0 else 1)
if hasattr(libc, "renameat2"):
    fn = libc.renameat2
    fn.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    fn.restype = ctypes.c_int
    sys.exit(0 if fn(-100, src, -100, dst, 2) == 0 else 1)
sys.exit(1)
PY
}

rm -rf "$STAGE_DIR"
mkdir -p "$STAGE_DIR"
export APP_DIR DIST_DIR STAGE_DIR CHUNK_RETENTION_MINUTES

if [ -n "$BUILD_CMD" ]; then
  if [ -d "$APP_DIR" ]; then
    (cd "$APP_DIR" && eval "$BUILD_CMD")
  else
    eval "$BUILD_CMD"
  fi
else
  (cd "$APP_DIR" && npx tsc -b && npx vite build --outDir "$STAGE_DIR" --emptyOutDir)
fi

if [ ! -s "$STAGE_DIR/index.html" ]; then
  echo "build-frontend-atomic: staged index.html is missing or empty at $STAGE_DIR/index.html" >&2
  exit 1
fi

# Record ONLY the assets produced by this build before carrying over prior chunks.
write_build_manifest "$STAGE_DIR"

acquire_swap_lock

if [ -d "$DIST_DIR/assets" ]; then
  mkdir -p "$STAGE_DIR/assets"
  if [ -f "$DIST_DIR/.build-manifest" ]; then
    # Always retain 100% of the immediately preceding build's manifest assets regardless of age.
    while IFS= read -r base || [ -n "$base" ]; do
      [ -n "$base" ] || continue
      case "$base" in
        */*|.|..) continue ;;
      esac
      if [ -f "$DIST_DIR/assets/$base" ] && [ ! -e "$STAGE_DIR/assets/$base" ]; then
        cp -p "$DIST_DIR/assets/$base" "$STAGE_DIR/assets/$base"
      fi
    done < "$DIST_DIR/.build-manifest"
  elif [ -f "$DIST_DIR/index.html" ]; then
    # Upgrading an unmanifested legacy dist/: retain all assets in index.html's mtime cohort
    # regardless of age so lazy route chunks from the previous build are not dropped.
    index_mtime="$(file_mtime_epoch "$DIST_DIR/index.html")"
    if [ -n "$index_mtime" ]; then
      cohort_window="${LEGACY_COHORT_WINDOW_SECONDS:-120}"
      while IFS= read -r -d '' f; do
        f_mtime="$(file_mtime_epoch "$f")"
        [ -n "$f_mtime" ] || continue
        diff=$((f_mtime - index_mtime))
        if [ "$diff" -lt 0 ]; then
          diff=$((-diff))
        fi
        if [ "$diff" -le "$cohort_window" ]; then
          base="${f##*/}"
          [ -e "$STAGE_DIR/assets/$base" ] || cp -p "$f" "$STAGE_DIR/assets/$base"
        fi
      done < <(find "$DIST_DIR/assets" -maxdepth 1 -type f -print0)
    fi
  fi

  # Retain older non-manifest chunks only within CHUNK_RETENTION_MINUTES (default 24h).
  if [ "${CHUNK_RETENTION_MINUTES:-0}" -gt 0 ]; then
    while IFS= read -r -d '' f; do
      base="${f##*/}"
      [ -e "$STAGE_DIR/assets/$base" ] || cp -p "$f" "$STAGE_DIR/assets/$base"
    done < <(find "$DIST_DIR/assets" -maxdepth 1 -type f -mmin "-$CHUNK_RETENTION_MINUTES" -print0)
  fi
fi

if [ -e "$DIST_DIR" ]; then
  if atomic_exchange_dirs "$STAGE_DIR" "$DIST_DIR"; then
    mv "$STAGE_DIR" "$PREV_DIR" 2>/dev/null && rm -rf "$PREV_DIR" || rm -rf "$STAGE_DIR"
  else
    mv "$DIST_DIR" "$PREV_DIR"
    if ! mv "$STAGE_DIR" "$DIST_DIR"; then
      mv "$PREV_DIR" "$DIST_DIR" || true
      echo "build-frontend-atomic: failed to move staged build into $DIST_DIR; rolled back" >&2
      exit 1
    fi
    rm -rf "$PREV_DIR"
  fi
else
  mv "$STAGE_DIR" "$DIST_DIR"
fi

release_swap_lock
