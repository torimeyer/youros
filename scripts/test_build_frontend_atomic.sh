#!/usr/bin/env bash
# test_build_frontend_atomic.sh
#
# Hermetic + end-to-end tests for scripts/build-frontend-atomic.sh (task ->3111).
#
# Scenarios tested:
#   1. Concurrent reader loop checking [ -s "$DIST_DIR/index.html" ] during a
#      slow simulated build (sleep 0.4 inside BUILD_CMD): 0 missing reads across
#      the entire build and atomic swap.
#   2. Failed build (BUILD_CMD exits 1 or fails to produce non-empty index.html):
#      existing $DIST_DIR/index.html stays intact and staging dir is cleaned up.
#   3. Prior hashed chunk retention: recent hashed asset in $DIST_DIR/assets is
#      preserved alongside newly built assets without overwriting rebuilt files,
#      while expired chunks older than CHUNK_RETENTION_MINUTES (24h default) are
#      pruned.
#   4. Real end-to-end `npm run build` in app/ with DIST_DIR redirected to a
#      temp directory succeeds (exit 0) via build-frontend-atomic.mjs, produces
#      valid index.html + assets/ + .build-manifest, and leaves live app/dist
#      completely untouched.
#   5. Manifest-based chunk retention: previous build's lazy chunks older than
#      24h are retained via .build-manifest, .build-manifest lists only newly
#      built chunks, and >24h chunks from 2+ builds ago are pruned.
#   6. Unmanifested legacy dist/ upgrade retains lazy chunks in index.html's
#      mtime cohort regardless of age while pruning older non-cohort chunks.
#   7. Swap lock hardening: missing-PID stale lock recovers in ~1-2s instead of
#      hanging 30s, while live PID lock holders are respected without racing.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
BUILD_SCRIPT="$SCRIPT_DIR/build-frontend-atomic.sh"

PASS=0
FAIL=0
FAILURES=()

pass() {
  echo "[PASS] $1"
  PASS=$((PASS + 1))
}

fail() {
  echo "[FAIL] $1"
  FAIL=$((FAIL + 1))
  FAILURES+=("$1")
}

TMP_ROOT="$(mktemp -d)"
READER_PID=""

cleanup() {
  if [ -n "$READER_PID" ] && kill -0 "$READER_PID" 2>/dev/null; then
    kill "$READER_PID" 2>/dev/null || true
    wait "$READER_PID" 2>/dev/null || true
  fi
  rm -rf "$TMP_ROOT"
}
trap cleanup EXIT INT TERM

path_mtime_sig() {
  local target="$1"
  python3 - "$target" <<'PY'
import os, sys
p = sys.argv[1]
if not os.path.exists(p):
    print("missing")
else:
    st = os.stat(p)
    print(f"{st.st_ino}:{st.st_mtime_ns}")
PY
}

monotonic_ms() {
  python3 -c 'import time; print(int(time.monotonic() * 1000))'
}

assert_no_swap_leftovers() {
  local parent_dir="$1"
  local base_name="$2"
  local label="$3"
  local leftovers
  leftovers="$(find "$parent_dir" -maxdepth 1 \( -name "${base_name}.next.*" -o -name "${base_name}.prev.*" -o -name "${base_name}.swap.lock" \) 2>/dev/null || true)"
  if [ -z "$leftovers" ]; then
    pass "$label: no staging/prev/lock leftovers"
  else
    fail "$label: unexpected leftovers found: $leftovers"
  fi
}

echo "=== Test 0: Script existence and permissions ==="
if [ -x "$BUILD_SCRIPT" ]; then
  pass "scripts/build-frontend-atomic.sh exists and is executable"
else
  fail "scripts/build-frontend-atomic.sh is missing or not executable"
fi

# ---------------------------------------------------------------------------
# Scenario 1: Zero missing reads during slow build + atomic swap
# ---------------------------------------------------------------------------
echo "=== Scenario 1: Concurrent reader loop during slow simulated build ==="
CASE1_DIR="$TMP_ROOT/case1"
CASE1_DIST="$CASE1_DIR/dist"
mkdir -p "$CASE1_DIST/assets"
printf '<html>initial-v1</html>\n' > "$CASE1_DIST/index.html"
printf 'console.log("v1");\n' > "$CASE1_DIST/assets/Init-111.js"

STOP_FILE="$CASE1_DIR/stop_reader"
READY_FILE="$CASE1_DIR/reader_ready"
STATS_FILE="$CASE1_DIR/reader_stats"

(
  reads=0
  missing=0
  touch "$READY_FILE"
  while [ ! -f "$STOP_FILE" ]; do
    reads=$((reads + 1))
    if [ ! -s "$CASE1_DIST/index.html" ]; then
      missing=$((missing + 1))
    fi
  done
  printf '%s %s\n' "$reads" "$missing" > "$STATS_FILE"
) &
READER_PID=$!

while [ ! -f "$READY_FILE" ]; do
  sleep 0.01
done
sleep 0.05

set +e
DIST_DIR="$CASE1_DIST" \
  BUILD_CMD='sleep 0.4 && mkdir -p "$STAGE_DIR/assets" && printf "<html>swapped-v2</html>\n" > "$STAGE_DIR/index.html" && printf "console.log(\"v2\");\n" > "$STAGE_DIR/assets/Next-222.js"' \
  bash "$BUILD_SCRIPT"
CASE1_RC=$?
set -e

sleep 0.05
touch "$STOP_FILE"
wait "$READER_PID"
READER_PID=""

read -r TOTAL_READS MISSING_READS < "$STATS_FILE"

if [ "$CASE1_RC" -eq 0 ]; then
  pass "Scenario 1: slow simulated build exited 0"
else
  fail "Scenario 1: slow simulated build exited $CASE1_RC"
fi

if [ "$TOTAL_READS" -gt 50 ] && [ "$MISSING_READS" -eq 0 ]; then
  pass "Scenario 1: 0 missing reads across $TOTAL_READS concurrent checks"
else
  fail "Scenario 1: expected >50 reads and 0 missing reads, got reads=$TOTAL_READS missing=$MISSING_READS"
fi

if [ -f "$CASE1_DIST/index.html" ] && grep -q "swapped-v2" "$CASE1_DIST/index.html"; then
  pass "Scenario 1: $CASE1_DIST/index.html atomically updated to v2"
else
  fail "Scenario 1: $CASE1_DIST/index.html was not updated to v2"
fi

assert_no_swap_leftovers "$CASE1_DIR" "dist" "Scenario 1"

# ---------------------------------------------------------------------------
# Scenario 2: Failed build leaves existing dist intact and cleans staging dir
# ---------------------------------------------------------------------------
echo "=== Scenario 2: Failed build rollback and cleanup ==="
CASE2_DIR="$TMP_ROOT/case2"
CASE2_DIST="$CASE2_DIR/dist"
mkdir -p "$CASE2_DIST/assets"
printf '<html>known-good-prod</html>\n' > "$CASE2_DIST/index.html"
printf 'console.log("good");\n' > "$CASE2_DIST/assets/Good-aaa.js"

set +e
DIST_DIR="$CASE2_DIST" \
  BUILD_CMD='mkdir -p "$STAGE_DIR/assets" && printf "broken" > "$STAGE_DIR/assets/Broken-zzz.js" && exit 1' \
  bash "$BUILD_SCRIPT" >/dev/null 2>&1
CASE2A_RC=$?
set -e

if [ "$CASE2A_RC" -ne 0 ] && [ -x "$BUILD_SCRIPT" ]; then
  pass "Scenario 2a: failing BUILD_CMD returns non-zero ($CASE2A_RC)"
else
  fail "Scenario 2a: expected executable build script to return non-zero on BUILD_CMD failure (rc=$CASE2A_RC)"
fi

if grep -q "known-good-prod" "$CASE2_DIST/index.html" && [ -f "$CASE2_DIST/assets/Good-aaa.js" ] && [ ! -e "$CASE2_DIST/assets/Broken-zzz.js" ]; then
  pass "Scenario 2a: existing dist stayed intact after non-zero BUILD_CMD"
else
  fail "Scenario 2a: existing dist was modified on failed build"
fi

assert_no_swap_leftovers "$CASE2_DIR" "dist" "Scenario 2a"

set +e
DIST_DIR="$CASE2_DIST" \
  BUILD_CMD='mkdir -p "$STAGE_DIR/assets" && : > "$STAGE_DIR/index.html"' \
  bash "$BUILD_SCRIPT" >/dev/null 2>&1
CASE2B_RC=$?
set -e

if [ "$CASE2B_RC" -ne 0 ] && [ -x "$BUILD_SCRIPT" ]; then
  pass "Scenario 2b: empty index.html rejected before swap (rc=$CASE2B_RC)"
else
  fail "Scenario 2b: expected empty staged index.html to fail validation (rc=$CASE2B_RC)"
fi

if grep -q "known-good-prod" "$CASE2_DIST/index.html"; then
  pass "Scenario 2b: existing dist stayed intact when index.html was empty"
else
  fail "Scenario 2b: existing dist was corrupted when staged index.html was empty"
fi

assert_no_swap_leftovers "$CASE2_DIR" "dist" "Scenario 2b"

# ---------------------------------------------------------------------------
# Scenario 3: Prior hashed chunk retention and >24h pruning
# ---------------------------------------------------------------------------
echo "=== Scenario 3: Prior chunk retention and expired chunk pruning ==="
CASE3_DIR="$TMP_ROOT/case3"
CASE3_DIST="$CASE3_DIR/dist"
mkdir -p "$CASE3_DIST/assets"
printf '<html>old-bundle</html>\n' > "$CASE3_DIST/index.html"
printf 'console.log("old-route");\n' > "$CASE3_DIST/assets/OldRoute-abc123.js"
printf 'console.log("shared-v1");\n' > "$CASE3_DIST/assets/Shared-777.js"
printf 'console.log("ancient-route");\n' > "$CASE3_DIST/assets/AncientRoute-000.js"
# Mark AncientRoute-000.js well past the 24h (1440m) retention window.
touch -t 202001010000 "$CASE3_DIST/assets/AncientRoute-000.js"

set +e
DIST_DIR="$CASE3_DIST" \
  BUILD_CMD='mkdir -p "$STAGE_DIR/assets" && printf "<html>new-bundle</html>\n" > "$STAGE_DIR/index.html" && printf "console.log(\"new-route\");\n" > "$STAGE_DIR/assets/NewRoute-def456.js" && printf "console.log(\"shared-v2\");\n" > "$STAGE_DIR/assets/Shared-777.js"' \
  bash "$BUILD_SCRIPT"
CASE3_RC=$?
set -e

if [ "$CASE3_RC" -eq 0 ]; then
  pass "Scenario 3: retention build exited 0"
else
  fail "Scenario 3: retention build exited $CASE3_RC"
fi

if [ -f "$CASE3_DIST/assets/OldRoute-abc123.js" ] && grep -q 'old-route' "$CASE3_DIST/assets/OldRoute-abc123.js"; then
  pass "Scenario 3: recent prior chunk OldRoute-abc123.js retained"
else
  fail "Scenario 3: recent prior chunk OldRoute-abc123.js missing after swap"
fi

if [ -f "$CASE3_DIST/assets/NewRoute-def456.js" ] && grep -q 'new-route' "$CASE3_DIST/assets/NewRoute-def456.js"; then
  pass "Scenario 3: newly built chunk NewRoute-def456.js present"
else
  fail "Scenario 3: newly built chunk NewRoute-def456.js missing after swap"
fi

if [ -f "$CASE3_DIST/assets/Shared-777.js" ] && grep -q 'shared-v2' "$CASE3_DIST/assets/Shared-777.js"; then
  pass "Scenario 3: newly built file Shared-777.js was not overwritten by prior copy"
else
  fail "Scenario 3: Shared-777.js did not keep newly built contents"
fi

if [ ! -e "$CASE3_DIST/assets/AncientRoute-000.js" ]; then
  pass "Scenario 3: expired chunk AncientRoute-000.js (>24h old) pruned"
else
  fail "Scenario 3: expired chunk AncientRoute-000.js was NOT pruned"
fi

assert_no_swap_leftovers "$CASE3_DIR" "dist" "Scenario 3"

set +e
FORCE_POSIX_SWAP=1 DIST_DIR="$CASE3_DIST" \
  BUILD_CMD='mkdir -p "$STAGE_DIR/assets" && printf "<html>posix-bundle</html>\n" > "$STAGE_DIR/index.html" && printf "console.log(\"third-route\");\n" > "$STAGE_DIR/assets/ThirdRoute-999.js"' \
  bash "$BUILD_SCRIPT"
CASE3B_RC=$?
set -e

if [ "$CASE3B_RC" -eq 0 ] && grep -q "posix-bundle" "$CASE3_DIST/index.html" && [ -f "$CASE3_DIST/assets/OldRoute-abc123.js" ] && [ -f "$CASE3_DIST/assets/NewRoute-def456.js" ] && [ -f "$CASE3_DIST/assets/ThirdRoute-999.js" ]; then
  pass "Scenario 3b: POSIX mv fallback swap retains prior chunks cleanly"
else
  fail "Scenario 3b: POSIX mv fallback swap failed (rc=$CASE3B_RC)"
fi

assert_no_swap_leftovers "$CASE3_DIR" "dist" "Scenario 3b"

# ---------------------------------------------------------------------------
# Scenario 4: Real end-to-end `npm run build` in app/ isolated via DIST_DIR
# ---------------------------------------------------------------------------
echo "=== Scenario 4: Real end-to-end npm run build in app/ (isolated DIST_DIR) ==="
if grep -q 'build-frontend-atomic\.mjs' "$REPO_ROOT/app/package.json"; then
  pass "Scenario 4: app/package.json wires build script to build-frontend-atomic.mjs"
  CASE4_DIR="$TMP_ROOT/case4"
  CASE4_DIST="$CASE4_DIR/dist"
  mkdir -p "$CASE4_DIR"

  LIVE_DIST_BEFORE="$(path_mtime_sig "$REPO_ROOT/app/dist")"
  LIVE_INDEX_BEFORE="$(path_mtime_sig "$REPO_ROOT/app/dist/index.html")"

  set +e
  (cd "$REPO_ROOT/app" && DIST_DIR="$CASE4_DIST" npm run build)
  CASE4_RC=$?
  set -e
  if [ "$CASE4_RC" -eq 0 ]; then
    pass "Scenario 4: npm run build exited 0"
  else
    fail "Scenario 4: npm run build failed with exit code $CASE4_RC"
  fi

  if [ -s "$CASE4_DIST/index.html" ]; then
    pass "Scenario 4: temp DIST_DIR/index.html exists and is non-empty"
  else
    fail "Scenario 4: temp DIST_DIR/index.html missing or empty"
  fi

  ASSET_COUNT="$(find "$CASE4_DIST/assets" -maxdepth 1 -type f 2>/dev/null | wc -l | tr -d ' ')"
  if [ "${ASSET_COUNT:-0}" -gt 0 ]; then
    pass "Scenario 4: temp DIST_DIR/assets contains $ASSET_COUNT built asset(s)"
  else
    fail "Scenario 4: temp DIST_DIR/assets has no built files"
  fi

  if [ -s "$CASE4_DIST/.build-manifest" ]; then
    MANIFEST_COUNT="$(wc -l < "$CASE4_DIST/.build-manifest" | tr -d ' ')"
    if [ "${MANIFEST_COUNT:-0}" -eq "$ASSET_COUNT" ]; then
      pass "Scenario 4: temp DIST_DIR/.build-manifest lists all $MANIFEST_COUNT built asset(s)"
    else
      fail "Scenario 4: temp DIST_DIR/.build-manifest count ($MANIFEST_COUNT) != asset count ($ASSET_COUNT)"
    fi
  else
    fail "Scenario 4: temp DIST_DIR/.build-manifest missing or empty"
  fi

  LIVE_DIST_AFTER="$(path_mtime_sig "$REPO_ROOT/app/dist")"
  LIVE_INDEX_AFTER="$(path_mtime_sig "$REPO_ROOT/app/dist/index.html")"
  if [ "$LIVE_DIST_BEFORE" = "$LIVE_DIST_AFTER" ] && [ "$LIVE_INDEX_BEFORE" = "$LIVE_INDEX_AFTER" ]; then
    pass "Scenario 4: live app/dist and app/dist/index.html mtimes are completely untouched"
  else
    fail "Scenario 4: live app/dist was modified (dist: $LIVE_DIST_BEFORE -> $LIVE_DIST_AFTER, index: $LIVE_INDEX_BEFORE -> $LIVE_INDEX_AFTER)"
  fi

  assert_no_swap_leftovers "$CASE4_DIR" "dist" "Scenario 4"
else
  fail "Scenario 4: app/package.json build script does not invoke build-frontend-atomic.mjs"
fi

# ---------------------------------------------------------------------------
# Scenario 5: Manifest retention for >24h previous build's lazy chunks
# ---------------------------------------------------------------------------
echo "=== Scenario 5: Manifest retention for >24h old previous build chunks ==="
CASE5_DIR="$TMP_ROOT/case5"
CASE5_DIST="$CASE5_DIR/dist"
mkdir -p "$CASE5_DIR"

# Build 1: produces EntryV1 (referenced by index.html) and LazyV1 (dynamic import, NOT in index.html).
set +e
DIST_DIR="$CASE5_DIST" \
  BUILD_CMD='mkdir -p "$STAGE_DIR/assets" && printf "<html><script src=\"/assets/EntryV1-111.js\"></script></html>\n" > "$STAGE_DIR/index.html" && printf "console.log(\"entry-v1\");\n" > "$STAGE_DIR/assets/EntryV1-111.js" && printf "console.log(\"lazy-v1\");\n" > "$STAGE_DIR/assets/LazyV1-222.js"' \
  bash "$BUILD_SCRIPT"
CASE5A_RC=$?
set -e

if [ "$CASE5A_RC" -eq 0 ] && [ -s "$CASE5_DIST/.build-manifest" ] && grep -qx 'EntryV1-111.js' "$CASE5_DIST/.build-manifest" && grep -qx 'LazyV1-222.js' "$CASE5_DIST/.build-manifest"; then
  pass "Scenario 5a: Build 1 wrote .build-manifest with both entry and lazy chunks"
else
  fail "Scenario 5a: Build 1 failed or .build-manifest missing expected chunks (rc=$CASE5A_RC)"
fi

# Age Build 1 artifacts past 24h (>1440m) and add an older unmanifested chunk from 2+ builds ago.
touch -t 202001010000 "$CASE5_DIST/index.html" "$CASE5_DIST/assets/EntryV1-111.js" "$CASE5_DIST/assets/LazyV1-222.js"
[ -f "$CASE5_DIST/.build-manifest" ] && touch -t 202001010000 "$CASE5_DIST/.build-manifest"
printf 'console.log("very-old");\n' > "$CASE5_DIST/assets/VeryOld-000.js"
touch -t 201901010000 "$CASE5_DIST/assets/VeryOld-000.js"

# Build 2: produces EntryV2 and LazyV2.
set +e
DIST_DIR="$CASE5_DIST" \
  BUILD_CMD='mkdir -p "$STAGE_DIR/assets" && printf "<html><script src=\"/assets/EntryV2-333.js\"></script></html>\n" > "$STAGE_DIR/index.html" && printf "console.log(\"entry-v2\");\n" > "$STAGE_DIR/assets/EntryV2-333.js" && printf "console.log(\"lazy-v2\");\n" > "$STAGE_DIR/assets/LazyV2-444.js"' \
  bash "$BUILD_SCRIPT"
CASE5B_RC=$?
set -e

if [ "$CASE5B_RC" -eq 0 ] && [ -f "$CASE5_DIST/assets/EntryV1-111.js" ] && [ -f "$CASE5_DIST/assets/LazyV1-222.js" ]; then
  pass "Scenario 5b: previous build's >24h entry and lazy chunks retained via .build-manifest"
else
  fail "Scenario 5b: previous build's >24h chunks were dropped (rc=$CASE5B_RC)"
fi

if [ ! -e "$CASE5_DIST/assets/VeryOld-000.js" ]; then
  pass "Scenario 5b: >24h chunk not in previous .build-manifest was pruned"
else
  fail "Scenario 5b: >24h unmanifested chunk VeryOld-000.js was NOT pruned"
fi

if [ -s "$CASE5_DIST/.build-manifest" ] \
  && grep -qx 'EntryV2-333.js' "$CASE5_DIST/.build-manifest" \
  && grep -qx 'LazyV2-444.js' "$CASE5_DIST/.build-manifest" \
  && ! grep -qx 'EntryV1-111.js' "$CASE5_DIST/.build-manifest" \
  && ! grep -qx 'LazyV1-222.js' "$CASE5_DIST/.build-manifest"; then
  pass "Scenario 5b: Build 2 .build-manifest records only newly built chunks (not carried-over v1 chunks)"
else
  fail "Scenario 5b: Build 2 .build-manifest did not match newly built chunks only"
fi

# Age Build 2 artifacts past 24h too; Build 3 must still keep Build 2's manifest chunks
# while pruning Build 1's >24h chunks from 2 builds ago (which are not in Build 2's manifest).
touch -t 202101010000 "$CASE5_DIST/index.html" "$CASE5_DIST/assets/EntryV2-333.js" "$CASE5_DIST/assets/LazyV2-444.js"
[ -f "$CASE5_DIST/.build-manifest" ] && touch -t 202101010000 "$CASE5_DIST/.build-manifest"

set +e
DIST_DIR="$CASE5_DIST" \
  BUILD_CMD='mkdir -p "$STAGE_DIR/assets" && printf "<html><script src=\"/assets/EntryV3-555.js\"></script></html>\n" > "$STAGE_DIR/index.html" && printf "console.log(\"entry-v3\");\n" > "$STAGE_DIR/assets/EntryV3-555.js"' \
  bash "$BUILD_SCRIPT"
CASE5C_RC=$?
set -e

if [ "$CASE5C_RC" -eq 0 ] \
  && [ -f "$CASE5_DIST/assets/EntryV2-333.js" ] \
  && [ -f "$CASE5_DIST/assets/LazyV2-444.js" ] \
  && [ ! -e "$CASE5_DIST/assets/EntryV1-111.js" ] \
  && [ ! -e "$CASE5_DIST/assets/LazyV1-222.js" ]; then
  pass "Scenario 5c: Build 3 keeps Build 2 manifest chunks and prunes >24h Build 1 chunks from 2 builds ago"
else
  fail "Scenario 5c: Build 3 did not properly prune aged Build 1 chunks or keep Build 2 chunks (rc=$CASE5C_RC)"
fi

assert_no_swap_leftovers "$CASE5_DIR" "dist" "Scenario 5"

# ---------------------------------------------------------------------------
# Scenario 6: Unmanifested legacy dist/ upgrade retains index.html mtime cohort
# ---------------------------------------------------------------------------
echo "=== Scenario 6: Unmanifested legacy dist/ mtime cohort retention ==="
CASE6_DIR="$TMP_ROOT/case6"
CASE6_DIST="$CASE6_DIR/dist"
mkdir -p "$CASE6_DIST/assets"
printf '<html><script src="/assets/LegacyEntry-111.js"></script></html>\n' > "$CASE6_DIST/index.html"
printf 'console.log("legacy-entry");\n' > "$CASE6_DIST/assets/LegacyEntry-111.js"
printf 'console.log("legacy-lazy");\n' > "$CASE6_DIST/assets/LegacyLazy-222.js"
printf 'console.log("legacy-lazy-offset");\n' > "$CASE6_DIST/assets/LegacyLazyOffset-223.js"
printf 'console.log("ancient-orphan");\n' > "$CASE6_DIST/assets/AncientOrphan-000.js"

# All legacy build assets share index.html's mtime cohort (>24h ago); orphan is from an older build.
touch -t 202001010000 "$CASE6_DIST/index.html" "$CASE6_DIST/assets/LegacyEntry-111.js" "$CASE6_DIST/assets/LegacyLazy-222.js"
touch -t 202001010000.15 "$CASE6_DIST/assets/LegacyLazyOffset-223.js"
touch -t 201901010000 "$CASE6_DIST/assets/AncientOrphan-000.js"

set +e
DIST_DIR="$CASE6_DIST" \
  BUILD_CMD='mkdir -p "$STAGE_DIR/assets" && printf "<html>upgraded</html>\n" > "$STAGE_DIR/index.html" && printf "console.log(\"upgraded\");\n" > "$STAGE_DIR/assets/Upgraded-333.js"' \
  bash "$BUILD_SCRIPT"
CASE6_RC=$?
set -e

if [ "$CASE6_RC" -eq 0 ] \
  && [ -f "$CASE6_DIST/assets/LegacyEntry-111.js" ] \
  && [ -f "$CASE6_DIST/assets/LegacyLazy-222.js" ] \
  && [ -f "$CASE6_DIST/assets/LegacyLazyOffset-223.js" ]; then
  pass "Scenario 6: unmanifested legacy dist/ upgrade retained >24h entry and lazy chunks in index.html mtime cohort"
else
  fail "Scenario 6: unmanifested legacy dist/ upgrade dropped cohort chunks (rc=$CASE6_RC)"
fi

if [ ! -e "$CASE6_DIST/assets/AncientOrphan-000.js" ]; then
  pass "Scenario 6: unmanifested legacy dist/ upgrade pruned older non-cohort >24h chunk"
else
  fail "Scenario 6: AncientOrphan-000.js outside mtime cohort was NOT pruned"
fi

if [ -s "$CASE6_DIST/.build-manifest" ] && grep -qx 'Upgraded-333.js' "$CASE6_DIST/.build-manifest" && ! grep -qx 'LegacyLazy-222.js' "$CASE6_DIST/.build-manifest"; then
  pass "Scenario 6: upgraded dist/ now has .build-manifest listing only newly built chunks"
else
  fail "Scenario 6: upgraded dist/.build-manifest missing or includes legacy chunks"
fi

assert_no_swap_leftovers "$CASE6_DIR" "dist" "Scenario 6"

# ---------------------------------------------------------------------------
# Scenario 7: Swap lock hardening (fast missing-PID recovery + live holder respect)
# ---------------------------------------------------------------------------
echo "=== Scenario 7: Swap lock missing-PID recovery and live-holder safety ==="
CASE7_DIR="$TMP_ROOT/case7"
CASE7_DIST="$CASE7_DIR/dist"
mkdir -p "$CASE7_DIST/assets"
printf '<html>before-lock-test</html>\n' > "$CASE7_DIST/index.html"
# Simulate a killed process that created the lock dir and died before writing pid.
mkdir -p "${CASE7_DIST}.swap.lock"

CASE7_START_MS="$(monotonic_ms)"
DIST_DIR="$CASE7_DIST" \
  BUILD_CMD='mkdir -p "$STAGE_DIR/assets" && printf "<html>recovered-lock</html>\n" > "$STAGE_DIR/index.html" && printf "console.log(\"rec\");\n" > "$STAGE_DIR/assets/Rec-111.js"' \
  bash "$BUILD_SCRIPT" >/dev/null 2>&1 &
CASE7_PID=$!

CASE7_TIMED_OUT=0
CASE7_POLL=0
while kill -0 "$CASE7_PID" 2>/dev/null; do
  if [ "$CASE7_POLL" -ge 120 ]; then
    CASE7_TIMED_OUT=1
    kill -9 "$CASE7_PID" 2>/dev/null || true
    break
  fi
  sleep 0.05
  CASE7_POLL=$((CASE7_POLL + 1))
done
set +e
wait "$CASE7_PID" 2>/dev/null
CASE7_RC=$?
set -e
CASE7_ELAPSED_MS=$(( $(monotonic_ms) - CASE7_START_MS ))

if [ "$CASE7_TIMED_OUT" -eq 0 ] && [ "$CASE7_RC" -eq 0 ] && [ "$CASE7_ELAPSED_MS" -lt 4500 ] && grep -q "recovered-lock" "$CASE7_DIST/index.html"; then
  pass "Scenario 7a: missing-PID stale lock recovered in ${CASE7_ELAPSED_MS}ms (<4500ms) instead of hanging 30s"
else
  fail "Scenario 7a: missing-PID stale lock did not recover quickly (timed_out=$CASE7_TIMED_OUT rc=$CASE7_RC elapsed_ms=$CASE7_ELAPSED_MS)"
fi
assert_no_swap_leftovers "$CASE7_DIR" "dist" "Scenario 7a"

# 7b: Live lock holder with a valid PID must be respected (not clobbered).
CASE7B_DIR="$TMP_ROOT/case7b"
CASE7B_DIST="$CASE7B_DIR/dist"
mkdir -p "$CASE7B_DIST/assets"
printf '<html>before-live-lock</html>\n' > "$CASE7B_DIST/index.html"
HOLDER_OK_FILE="$CASE7B_DIR/holder_kept_lock"
HOLDER_READY_FILE="$CASE7B_DIR/holder_ready"
bash -c '
  lock_dir="$1"
  ready_file="$2"
  ok_file="$3"
  mkdir "$lock_dir"
  printf "%s\n" "$$" > "$lock_dir/pid.$$"
  mv -f "$lock_dir/pid.$$" "$lock_dir/pid"
  touch "$ready_file"
  sleep 0.4
  if [ -d "$lock_dir" ] && [ -f "$lock_dir/pid" ]; then
    touch "$ok_file"
  fi
  rm -rf "$lock_dir"
' _ "${CASE7B_DIST}.swap.lock" "$HOLDER_READY_FILE" "$HOLDER_OK_FILE" &
HOLDER_PID=$!

while [ ! -f "$HOLDER_READY_FILE" ]; do
  sleep 0.01
done

set +e
DIST_DIR="$CASE7B_DIST" \
  BUILD_CMD='mkdir -p "$STAGE_DIR/assets" && printf "<html>after-live-lock</html>\n" > "$STAGE_DIR/index.html" && printf "console.log(\"live\");\n" > "$STAGE_DIR/assets/Live-222.js"' \
  bash "$BUILD_SCRIPT" >/dev/null 2>&1
CASE7B_RC=$?
wait "$HOLDER_PID"
set -e

if [ "$CASE7B_RC" -eq 0 ] && [ -f "$HOLDER_OK_FILE" ] && grep -q "after-live-lock" "$CASE7B_DIST/index.html"; then
  pass "Scenario 7b: live lock holder respected without clobbering and build completed cleanly"
else
  fail "Scenario 7b: live lock holder check failed (rc=$CASE7B_RC holder_ok=$( [ -f "$HOLDER_OK_FILE" ] && echo yes || echo no ))"
fi
assert_no_swap_leftovers "$CASE7B_DIR" "dist" "Scenario 7b"

echo ""
echo "Summary: $PASS passed, $FAIL failed"
if [ "$FAIL" -gt 0 ]; then
  echo "Failed checks:"
  for item in "${FAILURES[@]}"; do
    echo "  - $item"
  done
  exit 1
fi
exit 0
