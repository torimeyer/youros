#!/bin/bash
# Runs the shell tests under scripts/ that no other runner calls.
#
# Default: the safe group. These need no live server and change nothing outside
#          a temp folder. Each test gets a throwaway HOME and a 120 second limit (360 for the watchdog test).
# --live:  also run the live group. The live group needs the backend running on
#          :8000, or starts processes, or changes git config or ~/.youros.
#          Do not run it on a machine where you are unhappy to have services
#          poked. test_no_double_backend.sh is left out of both groups on
#          purpose (see the note at the bottom).
#
# Usage: scripts/run-shell-tests.sh [--live]
# Note: test_build_frontend_atomic.sh needs app/node_modules (npm install in app/).
cd "$(dirname "$0")" || exit 1

SAFE_TESTS=(
  test-youros-bail.sh
  test_adopt_youros_via_machined.sh
  test_agent_branch.sh
  test_auto_close_on_commit.sh
  test_backend_watchdog.sh
  test_build_frontend_atomic.sh
  test_check_no_hardcoded_youros.sh
  test_dev_backend_guard.sh
  test_did_it_land.sh
  test_health.sh
  test_session_start_report.sh
  test_spawn_monitor.sh
  test_status_sh_retries_on_timeout.sh
  test_stop_sh_isolation.sh
  test_worktree_reaper.sh
  test_worktree_reaper_base.sh
  test_worktree_reaper_cherrypicked.sh
  test_worktree_reaper_liveguard.sh
  test_worktree_reaper_orphan.sh
  test_worktree_reaper_squashed.sh
  test_worktree_status.sh
  test_youros_status.sh
  tests/test_auto_merge_guard.sh
  tests/test_e2e_browser_restore_guard.sh
  tests/test_e2e_browser_wizard_guard.sh
  tests/test_forbidden_path_guard.sh
  tests/test_review_uses_git_show.sh
  tests/test_uninstall_sh.sh
  tests/test_youros_track_sh.sh
)

# LIVE group: needs the backend on :8000 (curl to it), or touches ~/.youros,
# git config, or installs hooks. Run only with --live.
LIVE_TESTS=(
  test_agent_chat_latency.sh
  test_agent_chat_roundtrip.sh
  test_agent_spawn_latency.sh
  test_api_probe.sh
  test_bootstrap.sh
  test_chat_latency.sh
  test_dev_backend_env.sh
  test_install_git_hooks.sh
  test_install_linux.sh
  test_install_ostk_hooks.sh
  test_liveness_check.sh
  test_monitor_agent.sh
  test_no_e2e_specs_remain.sh
  test_ostk_mcp_latency.sh
  test_session_end_hook.sh
  test_session_start_hook.sh
  test_setup_localhost_cert.sh
  test_smoke_list_uses_test_data_flag.sh
  test_smoke_sweeps_e2e_leftovers.sh
  test_specs_journey_retries.sh
  test_specs_user_journey.sh
  test_watch_frontend.sh
)

# Left out of both groups (kept on disk, known problems):
#   test_no_double_backend.sh: parts 1 to 4 start a real dev-backend.sh and a
#     real uvicorn on :18002 against the real data folder, which is not safe for
#     the default group. Its watchdog part is isolated (throwaway state folder),
#     but the file as a whole needs a real server, so run it by hand.
# test_backend_watchdog.sh is in the safe group: it points the watchdog at a
#   throwaway state folder (YOUROS_WATCHDOG_STATE_DIR), which keeps the
#   watchdog's startup cleanup from reaching the real launchd watchdog.
#   test_entityfile_drift_guard.sh: needs .ostk/ENTITYFILE, which is not in the repo.
#   test_release_conventions.sh: pre-push hook runs it; fails on release-note age.

TESTS=("${SAFE_TESTS[@]}")
if [ "${1:-}" = "--live" ]; then
  TESTS+=("${LIVE_TESTS[@]}")
elif [ -n "${1:-}" ]; then
  echo "Usage: $0 [--live]" >&2
  exit 2
fi

# Per-test time limit in seconds. The watchdog test waits on real timers.
limit_for() {
  case "$1" in
    test_backend_watchdog.sh) echo 360 ;;
    *) echo 120 ;;
  esac
}

pass=0
failed=()
for t in "${TESTS[@]}"; do
  home="$(mktemp -d)"
  if HOME="$home" perl -e 'alarm shift; exec @ARGV' "$(limit_for "$t")" bash "./$t" > "$home/out.log" 2>&1 < /dev/null; then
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
