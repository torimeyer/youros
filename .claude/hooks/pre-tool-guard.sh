#!/usr/bin/env bash
# Consolidated PreToolUse:* guard.
# Replaces: bash-guards.sh, ostk-first.sh, saa-must-spawn.sh,
#           monitor-misuse-guard.sh, needle-hygiene.sh, measure-before-edit.sh
# Agent and heartbeat/drain are handled by pre-agent-guard.sh and heartbeat-and-drain.sh.

HOOK_NAME=$(basename "$0")
LIB="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/lib"
. "$LIB/deny.sh"
init_deny_traps
. "$LIB/load-rule.sh"
. "$LIB/log-fire.sh"
trap 'echo "$(date +%H:%M:%S.%N) $HOOK_NAME tool=${TOOL:-?} exit=$?" >> /tmp/hook-trace.log' EXIT

set -u
INPUT=$(cat)

# Single-pass JSON parse: extract runtime, normalized tool_name, and command.
PARSED=$(INPUT_JSON="$INPUT" python3 <<'PY' 2>/dev/null
import os, json, sys
try:
    d = json.loads(os.environ.get("INPUT_JSON", "") or "{}", strict=False)
except Exception:
    sys.exit(0)
event_name = (d.get("hook_event_name") or "").strip()
raw_model = (d.get("model") or "").strip()
if event_name in {"PreToolUse", "PostToolUse", "UserPromptSubmit", "Stop", "SubagentStop"}:
    runtime = "claude"
elif event_name in {
    "BeforeTool", "AfterTool", "BeforeAgent", "AfterAgent",
    "BeforeModel", "AfterModel", "BeforeToolSelection", "PreCompress",
}:
    runtime = "gemini"
elif raw_model.lower().startswith("gemini"):
    runtime = "gemini"
elif raw_model.lower().startswith("claude"):
    runtime = "claude"
elif os.environ.get("GEMINI_PROJECT_DIR") or os.environ.get("GEMINI_SESSION_ID"):
    runtime = "gemini"
else:
    runtime = "claude"

raw_tool = (d.get("tool_name") or "").strip()
TOOL_MAP = {
    "run_shell_command": "Bash",
    "ShellTool": "Bash",
    "mcp_ostk_bash": "mcp__ostk__bash",
    "read_file": "Read",
    "replace": "Edit",
    "write_file": "Write",
    "grep": "Grep",
    "grep_search": "Grep",
    "glob": "Glob",
    "list_directory": "Glob",
    "ls": "Glob",
    "mcp_ostk_fs_ops": "mcp__ostk__fs_ops",
    "codebase_investigator": "Agent",
    "generalist": "Agent",
}
if raw_tool in TOOL_MAP:
    tool = TOOL_MAP[raw_tool]
elif raw_tool.startswith("mcp_ostk_needle"):
    tool = "mcp__ostk__needle" + raw_tool[len("mcp_ostk_needle"):]
elif raw_tool.startswith("mcp_ostk_add"):
    tool = "mcp__ostk__add" + raw_tool[len("mcp_ostk_add"):]
else:
    tool = raw_tool

ti = d.get("tool_input", {}) or {}
cmd = (ti.get("command") or ti.get("cmd") or "")
sys.stdout.write(runtime + "\x1f" + tool + "\x1f" + cmd)
PY
)

if [ -z "$PARSED" ]; then
    if [ -n "${GEMINI_PROJECT_DIR:-}" ] || [ -n "${GEMINI_SESSION_ID:-}" ]; then
        printf '{}\n'
    fi
    exit 0
fi

IFS=$'\x1f' read -r RUNTIME TOOL CMD <<<"$PARSED"

if [ -z "${CLAUDE_PROJECT_DIR:-}" ] && [ -n "${GEMINI_PROJECT_DIR:-}" ]; then
    export CLAUDE_PROJECT_DIR="$GEMINI_PROJECT_DIR"
fi

_finish_allow() {
    if [ "${RUNTIME:-claude}" = "gemini" ]; then
        printf '{}\n'
    fi
    exit 0
}

# Agent is handled by pre-agent-guard.sh; skip it here.
case "$TOOL" in
    Agent|Task) _finish_allow ;;
esac

# ---- Security guard: block helper edits to HUMANFILE / .HUMANFILE ----
_humanfile_edit_guard() {
    local tool="$1" input_json="$2"
    local REASON
    REASON=$(HOOK_TOOL="$tool" INPUT_JSON="$input_json" python3 <<'PY' 2>/dev/null
import json, os, sys

tool = os.environ.get("HOOK_TOOL", "")
try:
    d = json.loads(os.environ.get("INPUT_JSON", "") or "{}", strict=False)
except Exception:
    sys.exit(0)

ti = d.get("tool_input", {}) or {}
if not isinstance(ti, dict):
    sys.exit(0)

def is_humanfile(path_val) -> bool:
    if not isinstance(path_val, str) or not path_val.strip():
        return False
    base = os.path.basename(path_val.strip().rstrip("/"))
    return base.lower() in ("humanfile", ".humanfile")

paths = []
if tool == "mcp__ostk__fs_ops":
    READ_ONLY_OPS = {"read", "stat", "ls", "list", "exists", "info", "head", "tail", "hash", "checksum", "diff"}
    op = str(ti.get("op") or ti.get("action") or ti.get("command") or "").strip().lower()
    if op not in READ_ONLY_OPS:
        for key in ("path", "file_path", "target", "target_file", "dst", "dest", "destination"):
            if key in ti:
                paths.append(ti.get(key))
    for list_key in ("ops", "operations", "edits"):
        items = ti.get(list_key)
        if isinstance(items, list):
            for item in items:
                if not isinstance(item, dict):
                    continue
                item_op = str(item.get("op") or item.get("action") or op).strip().lower()
                if item_op in READ_ONLY_OPS:
                    continue
                for key in ("path", "file_path", "target", "target_file", "dst", "dest", "destination"):
                    if key in item:
                        paths.append(item.get(key))
else:
    for key in ("file_path", "path", "notebook_path", "target_file", "dst", "dest", "destination"):
        if key in ti:
            paths.append(ti.get(key))
    edits = ti.get("edits")
    if isinstance(edits, list):
        for item in edits:
            if isinstance(item, dict):
                for key in ("file_path", "path", "target_file"):
                    if key in item:
                        paths.append(item.get(key))

for p in paths:
    if is_humanfile(p):
        print(f"Helpers cannot edit or write '{p}'. Only the human may modify HUMANFILE or .HUMANFILE.")
        sys.exit(0)
PY
    )
    if [ -n "$REASON" ]; then
        log_rule_fire "humanfile_guard" "$tool" "block" "$REASON"
        deny "$REASON"
    fi
}

# ---- Dispatch by tool ----

case "$TOOL" in
    # --- Bash|Monitor|mcp__ostk__bash: bash guards + tool-specific rules ---
    Bash|Monitor|mcp__ostk__bash)
        . "$LIB/rules/bash_guards.sh"
        _bg_humanfile_trust_guard "$TOOL" "$CMD"
        _BG_HUMANFILE_CHECKED=1
        rule_enabled bash_guards && _bash_guards_check "$TOOL" "$CMD"

        if [ "$TOOL" = "Monitor" ]; then
            # Monitor: also check for misuse and arm ADHD sentinel
            . "$LIB/rules/monitor_misuse_guard.sh"
            rule_enabled monitor_misuse_guard && _monitor_misuse_guard_check "$TOOL" "$CMD"

            # ADHD monitor pairing: arm sentinel when Monitor fires
            . "$LIB/rules/adhd_monitor_pairing.sh"
            if rule_enabled adhd_monitor_pairing; then
                SENTINEL_PATH=$(INPUT_JSON="$INPUT" python3 -c "
import os, json
try:
    d = json.loads(os.environ.get('INPUT_JSON','') or '{}')
    sid = (d.get('session_id') or '').strip() or os.environ.get('CLAUDE_SESSION_ID','').strip() or 'default'
    print(os.path.join(os.path.expanduser('~'), '.youros', f'.adhd-monitor-armed-{sid}'))
except Exception:
    print('')
" 2>/dev/null)
                _adhd_monitor_pairing_arm "$TOOL" "$SENTINEL_PATH"
            fi
        fi

        if [ "$TOOL" = "Bash" ] || [ "$TOOL" = "mcp__ostk__bash" ]; then
            . "$LIB/rules/ostk_first.sh"
            rule_enabled ostk_first && _ostk_first_check "$TOOL" "$CMD"
            . "$LIB/rules/saa_must_spawn.sh"
            rule_enabled saa_must_spawn && _saa_must_spawn_check "$TOOL" "$CMD"
            . "$LIB/rules/worktree_cwd_guard.sh"
            rule_enabled worktree_cwd_guard && _worktree_cwd_guard_bash "$TOOL" "$INPUT"
            . "$LIB/rules/main_commit_guard.sh"
            rule_enabled main_commit_guard && _main_commit_guard_check "$TOOL" "$CMD" "$INPUT"
            . "$LIB/rules/home_scan_guard.sh"
            rule_enabled home_scan_guard && _home_scan_guard_check "$TOOL" "$CMD"
        fi
        ;;

    # --- Read|Edit|Write|MultiEdit|NotebookEdit|Grep|Glob ---
    Read|Edit|Write|MultiEdit|NotebookEdit|Grep|Glob)
        if [ "$TOOL" = "Edit" ] || [ "$TOOL" = "Write" ] || [ "$TOOL" = "MultiEdit" ] || [ "$TOOL" = "NotebookEdit" ]; then
            _humanfile_edit_guard "$TOOL" "$INPUT"
        fi
        . "$LIB/rules/ostk_first.sh"
        rule_enabled ostk_first && _ostk_first_check "$TOOL" "$CMD"
        . "$LIB/rules/saa_must_spawn.sh"
        rule_enabled saa_must_spawn && _saa_must_spawn_check "$TOOL" "$CMD"

        if [ "$TOOL" = "Edit" ] || [ "$TOOL" = "Write" ]; then
            . "$LIB/rules/measure_before_edit.sh"
            if rule_enabled measure_before_edit; then
                # Read last user message for perf-keyword check
                LAST_MSG=$(INPUT_JSON="$INPUT" python3 -c "
import os, json, sys
proj = os.environ.get('CLAUDE_PROJECT_DIR','')
if not proj:
    import subprocess
    proj = subprocess.check_output(['git','rev-parse','--show-toplevel'], stderr=subprocess.DEVNULL, cwd='.').decode().strip()
import re
slug = re.sub(r'/', '-', proj)
import glob as g
files = sorted(g.glob(os.path.expanduser(f'~/.claude/projects/{slug}/*.jsonl')), key=os.path.getmtime, reverse=True)
if not files:
    sys.exit(0)
with open(files[0]) as f:
    lines = f.readlines()
for line in reversed(lines):
    line = line.strip()
    if not line: continue
    try:
        d = json.loads(line)
        if d.get('type') == 'user':
            c = d.get('message',{}).get('content','')
            if isinstance(c, str):
                print(c.lower())
                break
    except Exception:
        continue
" 2>/dev/null)
                _measure_before_edit_check "$TOOL" "${LAST_MSG:-}"
            fi
        fi
        ;;

    # --- mcp__ostk__fs_ops: humanfile guard + worktree path guard ---
    mcp__ostk__fs_ops)
        _humanfile_edit_guard "$TOOL" "$INPUT"
        . "$LIB/rules/worktree_cwd_guard.sh"
        rule_enabled worktree_cwd_guard && _worktree_cwd_guard_fs_ops "$TOOL" "$INPUT"
        ;;

    # --- mcp__ostk__needle* / mcp__ostk__add* ---
    mcp__ostk__needle*|mcp__ostk__add*)
        . "$LIB/rules/task_hygiene.sh"
        if rule_enabled task_hygiene; then
            # Parse needle fields
            NHG_PARSED=$(INPUT_JSON="$INPUT" python3 -c "
import os, json, sys
try:
    d = json.loads(os.environ.get('INPUT_JSON','') or '{}')
    ti = d.get('tool_input', {}) or {}
    title = ti.get('title', '') or ''
    priority = ti.get('priority', '') or ''
    ac = ti.get('ac', '') or ''
    sys.stdout.write(title + '\x1f' + priority + '\x1f' + ac)
except Exception:
    pass
" 2>/dev/null)
            IFS=$'\x1f' read -r NHG_TITLE NHG_PRIORITY NHG_AC <<<"${NHG_PARSED:-}"
            _task_hygiene_check "$TOOL" "${NHG_TITLE:-}" "${NHG_PRIORITY:-}" "${NHG_AC:-}"
        fi
        ;;

    *)
        # Unknown tool: no rules apply
        _finish_allow
        ;;
esac

_finish_allow
