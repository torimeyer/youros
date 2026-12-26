#!/bin/bash
# Checks that every guard in scripts/pre-commit-test-check.sh can really run (→3195).
#
#   1. A guard that waits for one exact staged file is dead if git ignores that
#      file: it can never be staged in a normal commit.
#   2. Every helper script the hook calls must exist and be executable.

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
HOOK="$SCRIPT_DIR/pre-commit-test-check.sh"
FAIL=0

while IFS= read -r gated; do
  [ -n "$gated" ] || continue
  if git -C "$REPO_DIR" check-ignore -q --no-index "$gated"; then
    echo "FAIL: the hook waits for '$gated', but git ignores it so the guard never runs"
    FAIL=1
  else
    echo "PASS: '$gated' can be staged"
  fi
done < <(sed -nE 's/.*grep -qx "([^"]+)".*/\1/p' "$HOOK")

helpers="$(grep -v '^[[:space:]]*#' "$HOOK" | grep -oE '\$\{REPO_DIR\}/scripts/[A-Za-z0-9_.-]+' | sed 's|.*/||' | sort -u)"
if [ -z "$helpers" ]; then
  echo "FAIL: found no helper scripts in the hook, this test is reading it wrong"
  FAIL=1
fi
for helper in $helpers; do
  if [ -x "$SCRIPT_DIR/$helper" ]; then
    echo "PASS: $helper exists and is executable"
  else
    echo "FAIL: the hook calls $helper, which is missing or not executable"
    FAIL=1
  fi
done

[ "$FAIL" -eq 0 ]
