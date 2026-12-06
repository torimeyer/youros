#!/bin/bash
# Runs the shell tests that need no live server and no changes to ~/.youros.
# Each test gets a throwaway HOME and a 120 second limit.
# Usage: scripts/run-shell-tests.sh
# Note: test_build_frontend_atomic.sh needs app/node_modules (run npm install in app/ first).
cd "$(dirname "$0")" || exit 1

TESTS=(
  test_adopt_youros_via_machined.sh
  test_auto_close_on_commit.sh
  test_build_frontend_atomic.sh
  test_check_no_hardcoded_youros.sh
  test_dev_backend_guard.sh
  test_did_it_land.sh
  test_health.sh
  test_session_start_report.sh
  test_spawn_monitor.sh
  test_status_sh_retries_on_timeout.sh
  test_worktree_reaper.sh
  test_worktree_reaper_base.sh
  test_worktree_reaper_cherrypicked.sh
  test_worktree_reaper_liveguard.sh
  test_worktree_reaper_orphan.sh
  test_worktree_reaper_squashed.sh
  test_worktree_status.sh
  test_youros_status.sh
)

pass=0
failed=()
for t in "${TESTS[@]}"; do
  home="$(mktemp -d)"
  if HOME="$home" perl -e 'alarm 120; exec @ARGV' bash "./$t" > "$home/out.log" 2>&1 < /dev/null; then
    echo "PASS  $t"
    pass=$((pass + 1))
  else
    echo "FAIL  $t (log: $home/out.log)"
    failed+=("$t")
  fi
done

echo
echo "Shell tests: $pass passed, ${#failed[@]} failed, ${#TESTS[@]} total"
[ "${#failed[@]}" -eq 0 ]
