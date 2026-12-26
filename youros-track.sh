#!/usr/bin/env bash
# Enable or disable yourOS subagent tracking in a project or globally.
#
# Adds a Claude Code PreToolUse hook at .claude/settings.local.json
# pointing at ~/.youros/hooks/register-agent.sh, so Task-tool subagents
# spawned in THIS repo register with the yourOS backend and show up on
# the Agents page. Pass --global to manage ~/.claude/settings.json instead.
#
# Usage:
#   youros-track                     enable in the current directory
#   youros-track <path>              enable in <path>
#   youros-track --remove            disable in the current directory
#   youros-track --global            enable machine-wide in ~/.claude/settings.json
#   youros-track --remove --global   disable machine-wide in ~/.claude/settings.json
#   youros-track --status [--global] report current state
#   youros-track --help

set -u

ACTION=enable
GLOBAL_SCOPE=0
TARGET_PATH=""
while [ $# -gt 0 ]; do
    case "$1" in
        --remove|--off) ACTION=remove; shift ;;
        --status) ACTION=status; shift ;;
        --global) GLOBAL_SCOPE=1; shift ;;
        --help|-h)
            sed -n '2,/^$/ { s/^# \{0,1\}//; p; }' "$0"
            exit 0
            ;;
        -*)
            echo "Unknown flag: $1" >&2; echo "Try --help." >&2; exit 2 ;;
        *)
            TARGET_PATH="$1"; shift ;;
    esac
done

HOOK_FILE="$HOME/.youros/hooks/register-agent.sh"
SETTINGS=".claude/settings.local.json"
GLOBAL_SETTINGS="$HOME/.claude/settings.json"

if [ "$ACTION" = "enable" ] && [ ! -f "$HOOK_FILE" ]; then
    echo "Missing $HOOK_FILE: run ./install.sh in the yourOS repo first." >&2
    exit 1
fi

# Pretty-print the repo-root relative path for messaging.
REPO_DIR=$(pwd)

# If a positional path arg was given (and not operating globally), operate in that directory.
if [ -n "$TARGET_PATH" ] && [ "$GLOBAL_SCOPE" -eq 0 ]; then
    if [ ! -d "$TARGET_PATH" ]; then
        echo "Path does not exist: $TARGET_PATH" >&2
        exit 1
    fi
    cd "$TARGET_PATH"
    REPO_DIR="$TARGET_PATH"
    mkdir -p .claude
fi

if [ "$GLOBAL_SCOPE" -eq 1 ]; then
    ACTIVE_SETTINGS="$GLOBAL_SETTINGS"
else
    ACTIVE_SETTINGS="$SETTINGS"
fi

case "$ACTION" in
    status)
        if [ ! -f "$ACTIVE_SETTINGS" ]; then
            if [ "$GLOBAL_SCOPE" -eq 1 ]; then
                echo "youros-track: NOT tracking globally (no $GLOBAL_SETTINGS)"
            else
                echo "youros-track: NOT tracking in $REPO_DIR"
            fi
            exit 0
        fi
        if python3 - "$ACTIVE_SETTINGS" <<'PYEOF' 2>/dev/null
import json, sys
with open(sys.argv[1]) as f:
    d = json.load(f)
pre = d.get("hooks", {}).get("PreToolUse", [])
for e in pre:
    if isinstance(e, dict):
        for h in e.get("hooks", []):
            if isinstance(h, dict) and "register-agent.sh" in str(h.get("command", "")):
                sys.exit(0)
sys.exit(1)
PYEOF
        then
            if [ "$GLOBAL_SCOPE" -eq 1 ]; then
                echo "youros-track: tracking globally (via $GLOBAL_SETTINGS)"
            else
                echo "youros-track: tracking in $REPO_DIR (via $SETTINGS)"
            fi
        else
            if [ "$GLOBAL_SCOPE" -eq 1 ]; then
                echo "youros-track: NOT tracking globally ($GLOBAL_SETTINGS exists but no hook entry)"
            else
                echo "youros-track: NOT tracking in $REPO_DIR ($SETTINGS exists but no hook entry)"
            fi
        fi
        exit 0
        ;;

    enable)
        mkdir -p "$(dirname "$ACTIVE_SETTINGS")"
        python3 - "$ACTIVE_SETTINGS" "$HOOK_FILE" <<'PYEOF' || { echo "Failed to update $ACTIVE_SETTINGS" >&2; exit 1; }
import json, sys
path, hook = sys.argv[1], sys.argv[2]
try:
    with open(path) as f:
        d = json.load(f)
except FileNotFoundError:
    d = {}
except json.JSONDecodeError:
    print(f"{path} is not valid JSON; refusing to overwrite. Edit it manually or remove it first.", file=sys.stderr)
    sys.exit(1)
hooks = d.setdefault("hooks", {})
pre = hooks.setdefault("PreToolUse", [])
for e in pre:
    if isinstance(e, dict):
        for h in e.get("hooks", []):
            if isinstance(h, dict) and "register-agent.sh" in str(h.get("command", "")):
                print(f"already enabled in {path}")
                sys.exit(0)
pre.append({
    "matcher": "Agent",
    "hooks": [{"type": "command", "command": hook}]
})
with open(path, "w") as f:
    json.dump(d, f, indent=2)
    f.write("\n")
print(f"enabled: {path}")
PYEOF
        if [ "$GLOBAL_SCOPE" -eq 1 ]; then
            echo "youros-track: machine-wide tracking enabled (via $GLOBAL_SETTINGS)"
            echo "Every Claude Code session on this computer will register Task-tool subagents with yourOS."
        else
            echo "youros-track: tracking enabled in $REPO_DIR"
            echo "Claude Code sessions opened here will register Task-tool subagents with yourOS."
        fi
        ;;

    remove)
        if [ ! -f "$ACTIVE_SETTINGS" ]; then
            if [ "$GLOBAL_SCOPE" -eq 1 ]; then
                echo "youros-track: nothing to remove globally (no $GLOBAL_SETTINGS)"
            else
                echo "youros-track: nothing to remove in $REPO_DIR (no $SETTINGS)"
            fi
            exit 0
        fi
        python3 - "$ACTIVE_SETTINGS" "$GLOBAL_SCOPE" <<'PYEOF' || { echo "Failed to update $ACTIVE_SETTINGS" >&2; exit 1; }
import json, os, sys
path = sys.argv[1]
is_global = sys.argv[2] == "1"
with open(path) as f:
    d = json.load(f)
pre = d.get("hooks", {}).get("PreToolUse", [])
new_pre = []
removed = False
for e in pre:
    if not isinstance(e, dict):
        new_pre.append(e)
        continue
    hooks_list = e.get("hooks", [])
    keep = [h for h in hooks_list if "register-agent.sh" not in str(h.get("command", ""))]
    if len(keep) != len(hooks_list):
        removed = True
    if keep:
        new_e = dict(e)
        new_e["hooks"] = keep
        new_pre.append(new_e)
    elif not hooks_list:
        new_pre.append(e)
if removed:
    d.setdefault("hooks", {})["PreToolUse"] = new_pre
    if not d["hooks"]["PreToolUse"]:
        del d["hooks"]["PreToolUse"]
    if not d["hooks"]:
        del d["hooks"]
    if d or is_global:
        with open(path, "w") as f:
            json.dump(d, f, indent=2)
            f.write("\n")
    else:
        os.remove(path)
        print(f"removed empty {path}")
        sys.exit(0)
print(f"updated {path}")
PYEOF
        if [ "$GLOBAL_SCOPE" -eq 1 ]; then
            echo "youros-track: machine-wide tracking disabled (via $GLOBAL_SETTINGS)"
        else
            echo "youros-track: tracking disabled in $REPO_DIR"
        fi
        ;;
esac
