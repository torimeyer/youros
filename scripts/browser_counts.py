"""Read the browser's three consecutive summary lines, even with ANSI colors."""
import re
import sys

raw = sys.stdin.read().replace('\r\n', '\n').replace('\r', '\n')
plain = re.sub(r'\x1b\[[0-9;?]*[A-Za-z]', '', raw)
matches = re.findall(r'(?m)^ *PASS +(\d+) *\n *FAIL +(\d+) *\n *SKIP +(\d+) *$', plain)
if len(matches) != 1 or not int(matches[0][0]):
    sys.exit(1)
print(*map(int, matches[0]))
