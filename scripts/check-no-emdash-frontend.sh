#!/usr/bin/env bash
# Block em-dashes introduced in this commit's frontend changes.
# Rule: no em-dashes in yourOS frontend strings.
#
# Default mode: only fails on NEWLY ADDED em-dash lines in staged changes
# under app/src. Existing em-dashes in unchanged files are NOT blocked so
# unrelated commits still go through.
#
# --ui flag: scans non-test .tsx files and slashCommands.ts under app/src
# for em-dashes outside // and /* ... */ comments, exiting 1 if any exist.
#
# --all flag: lists every existing em-dash under app/src and exits 1 if any.
set -u
REPO_DIR="$(cd "$(dirname "$0")/.." && pwd)"
cd "${REPO_DIR}"

if [ "${1:-}" = "--ui" ]; then
    python3 - <<'PYEOF'
import sys
from pathlib import Path

EM_DASH = "\u2014"
SKIP_DIRS = {"node_modules", "dist", "__generated__", "__tests__", "tests", "test", "e2e"}


def strip_comments_preserve_lines(src: str) -> str:
    """Replace // and /* ... */ comment contents with spaces, preserving newlines."""
    out: list[str] = []
    n = len(src)
    i = 0
    state = "NORMAL"
    while i < n:
        ch = src[i]
        nxt = src[i + 1] if i + 1 < n else ""

        if state == "NORMAL":
            if ch == "/" and nxt == "/":
                out.append("  ")
                i += 2
                state = "LINE_COMMENT"
                continue
            if ch == "/" and nxt == "*":
                out.append("  ")
                i += 2
                state = "BLOCK_COMMENT"
                continue
            if ch == '"':
                out.append(ch)
                i += 1
                state = "DOUBLE_QUOTE"
                continue
            if ch == "'":
                prev = src[i - 1] if i > 0 else ""
                # In JS/TS, a single-quoted string literal never follows an identifier char;
                # an apostrophe after a letter/digit is JSX prose (e.g. Don't, Users').
                if not (prev.isalnum() or prev in ("_", "$")):
                    out.append(ch)
                    i += 1
                    state = "SINGLE_QUOTE"
                    continue
            if ch == "`":
                out.append(ch)
                i += 1
                state = "TEMPLATE"
                continue
            out.append(ch)
            i += 1
        elif state == "LINE_COMMENT":
            if ch == "\n":
                out.append("\n")
                state = "NORMAL"
            else:
                out.append(" ")
            i += 1
        elif state == "BLOCK_COMMENT":
            if ch == "*" and nxt == "/":
                out.append("  ")
                i += 2
                state = "NORMAL"
            elif ch == "\n":
                out.append("\n")
                i += 1
            else:
                out.append(" ")
                i += 1
        elif state == "SINGLE_QUOTE":
            if ch == "\\" and i + 1 < n:
                out.append(ch)
                out.append(nxt)
                i += 2
                continue
            out.append(ch)
            if ch in ("'", "\n"):
                state = "NORMAL"
            i += 1
        elif state == "DOUBLE_QUOTE":
            if ch == "\\" and i + 1 < n:
                out.append(ch)
                out.append(nxt)
                i += 2
                continue
            out.append(ch)
            if ch in ('"', "\n"):
                state = "NORMAL"
            i += 1
        elif state == "TEMPLATE":
            if ch == "\\" and i + 1 < n:
                out.append(ch)
                out.append(nxt)
                i += 2
                continue
            out.append(ch)
            if ch == "`":
                state = "NORMAL"
            i += 1

    return "".join(out)


root = Path("app/src")
hits: list[str] = []
if root.is_dir():
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        if any(part in SKIP_DIRS for part in path.parts):
            continue
        name = path.name
        if ".test." in name or ".spec." in name:
            continue
        if not (path.suffix == ".tsx" or name == "slashCommands.ts"):
            continue
        raw = path.read_text(encoding="utf-8", errors="replace")
        if EM_DASH not in raw:
            continue
        cleaned = strip_comments_preserve_lines(raw)
        if EM_DASH not in cleaned:
            continue
        for lineno, line in enumerate(cleaned.splitlines(), start=1):
            if EM_DASH in line:
                orig_line = raw.splitlines()[lineno - 1].strip()
                hits.append(f"{path}:{lineno}: {orig_line}")

if not hits:
    print("[em-dash --ui] none found in non-test frontend UI files.")
    sys.exit(0)

print(f"[em-dash --ui] {len(hits)} UI em-dash line(s) found outside comments:")
for h in hits:
    print(f"  {h}")
sys.exit(1)
PYEOF
    exit $?
fi

if [ "${1:-}" = "--all" ]; then
    HITS=$(grep -rn --include='*.ts' --include='*.tsx' \
        --exclude-dir=node_modules --exclude-dir=dist --exclude-dir=__generated__ \
        -- $'\xe2\x80\x94' app/src 2>/dev/null || true)
    if [ -z "${HITS}" ]; then
        echo "[em-dash --all] none found in frontend."
        exit 0
    fi
    echo "[em-dash --all] em-dashes currently in frontend:"
    echo "${HITS}"
    exit 1
fi

# Default mode: only NEWLY ADDED lines in this commit.
# git diff --cached --unified=0 outputs lines starting with + for added.
# We scan for em-dash in those, scoped to app/src/*.ts and *.tsx files.
HITS=$(git diff --cached --unified=0 2>/dev/null | \
    awk '
        /^\+\+\+ b\// {
            file = substr($0, 7)
            next
        }
        /^\+[^+]/ {
            if (file ~ /^app\/src\// && file ~ /\.(ts|tsx)$/ && index($0, "\xe2\x80\x94") > 0) {
                print file ": " $0
            }
        }
    ' | head -50)

if [ -n "${HITS}" ]; then
    echo "[em-dash check] em-dashes added in this commit (project rule: no em-dashes in yourOS frontend):"
    echo "${HITS}"
    echo ""
    echo "Replace with a period, comma, or rewrite. Existing em-dashes are not blocked."
    echo "To list UI em-dashes outside comments: scripts/check-no-emdash-frontend.sh --ui"
    echo "To list ALL existing em-dashes for cleanup: scripts/check-no-emdash-frontend.sh --all"
    exit 1
fi

exit 0
