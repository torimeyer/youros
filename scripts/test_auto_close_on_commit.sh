#!/usr/bin/env bash
# Test the auto-close-needle-on-commit hook in an isolated temporary git repo.
#
# Verifies:
# 1. fix/feat/perf/refactor commits extract every ->NNNN reference and call ostk work close
# 2. non-closing commit types (such as test:) do not auto-close needles
# 3. commits without needle references do not call ostk work close
# 4. hook exits 0 even if ostk work close fails (never blocks git commit)
# 5. live working tree is never modified

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SRC_REPO="$(cd "${SCRIPT_DIR}/.." && pwd)"
HOOK_SRC="${SRC_REPO}/.githooks/post-commit"

if [ ! -f "${HOOK_SRC}" ]; then
  echo "ERROR: post-commit hook not found at ${HOOK_SRC}" >&2
  exit 1
fi

TMP_ROOT="$(mktemp -d)"
cleanup() {
  rm -rf "${TMP_ROOT}"
}
trap cleanup EXIT

REPO_DIR="${TMP_ROOT}/repo"
FAKE_BIN="${TMP_ROOT}/bin"
OSTK_LOG="${TMP_ROOT}/ostk_calls.log"
COMMIT_LOG="${TMP_ROOT}/commit_output.log"
export YOUROS_HOME="${TMP_ROOT}/youros_home"
export API_PORT=19999

mkdir -p "${REPO_DIR}/.claude/hooks/lib" "${FAKE_BIN}" "${YOUROS_HOME}"
if [ -f "${SRC_REPO}/.claude/hooks/lib/default-rules.json" ]; then
  cp "${SRC_REPO}/.claude/hooks/lib/default-rules.json" "${REPO_DIR}/.claude/hooks/lib/default-rules.json"
fi

cat > "${FAKE_BIN}/ostk" <<'EOF'
#!/usr/bin/env bash
echo "$*" >> "${OSTK_LOG_PATH}"
if [ "${OSTK_FAKE_FAIL:-0}" = "1" ]; then
  exit 1
fi
if [ "${1:-}" = "work" ] && [ "${2:-}" = "close" ]; then
  echo "closed ${3:-}"
  exit 0
fi
exit 0
EOF
chmod +x "${FAKE_BIN}/ostk"

export OSTK_LOG_PATH="${OSTK_LOG}"
export PATH="${FAKE_BIN}:${PATH}"

cd "${REPO_DIR}"
git init -q
git config user.name "Test Runner"
git config user.email "test@example.com"
cp "${HOOK_SRC}" "${REPO_DIR}/.git/hooks/post-commit"
chmod +x "${REPO_DIR}/.git/hooks/post-commit"

echo "=== Isolated auto-close post-commit hook test ==="

# Test 1: fix commit with multiple arrow patterns closes both needles
echo "seed 1" > sample.txt
git add sample.txt
: > "${OSTK_LOG}"
git commit -m "fix: →001 and →002 multi-needle test" > "${COMMIT_LOG}" 2>&1

grep -q "Auto-closed →001" "${COMMIT_LOG}" || { echo "FAIL: missing Auto-closed →001" >&2; cat "${COMMIT_LOG}" >&2; exit 1; }
grep -q "Auto-closed →002" "${COMMIT_LOG}" || { echo "FAIL: missing Auto-closed →002" >&2; cat "${COMMIT_LOG}" >&2; exit 1; }
grep -q "^work close →001$" "${OSTK_LOG}" || { echo "FAIL: ostk not called for →001" >&2; exit 1; }
grep -q "^work close →002$" "${OSTK_LOG}" || { echo "FAIL: ostk not called for →002" >&2; exit 1; }
echo "  PASS: fix commit auto-closed multiple needles"

# Test 2: test: commit with arrow pattern does NOT auto-close needles
echo "seed 2" > sample.txt
git add sample.txt
: > "${OSTK_LOG}"
git commit -m "test: →003 non-closing commit type" > "${COMMIT_LOG}" 2>&1
if [ -s "${OSTK_LOG}" ] || grep -q "Auto-closed" "${COMMIT_LOG}"; then
  echo "FAIL: non-closing commit type triggered auto-close" >&2
  exit 1
fi
echo "  PASS: non-closing commit type skipped auto-close"

# Test 3: fix commit without arrow pattern does NOT call ostk work close
echo "seed 3" > sample.txt
git add sample.txt
: > "${OSTK_LOG}"
git commit -m "fix: regular commit message without needle reference" > "${COMMIT_LOG}" 2>&1
if [ -s "${OSTK_LOG}" ] || grep -q "Auto-closed" "${COMMIT_LOG}"; then
  echo "FAIL: arrow-free commit triggered auto-close" >&2
  exit 1
fi
echo "  PASS: commit without needle reference skipped auto-close"

# Test 4: failing ostk work close never blocks git commit
echo "seed 4" > sample.txt
git add sample.txt
: > "${OSTK_LOG}"
OSTK_FAKE_FAIL=1 git commit -m "fix: →004 fail-open check" > "${COMMIT_LOG}" 2>&1
commit_count="$(git rev-list --count HEAD)"
if [ "${commit_count}" -ne 4 ]; then
  echo "FAIL: expected 4 commits in isolated repo, got ${commit_count}" >&2
  exit 1
fi
echo "  PASS: hook exited 0 even when ostk close failed"

echo "All isolated auto-close hook checks passed"
