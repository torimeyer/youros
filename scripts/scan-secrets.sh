#!/usr/bin/env bash
set -eu
SECRETS_PATTERN='AIza[0-9A-Za-z_-]{35}|AQ\.Ab[0-9A-Za-z_-]{30,}|AKIA[0-9A-Z]{16}|sk-ant-[0-9A-Za-z_-]{20,}|sk-[0-9A-Za-z_-]{40,}|-----BEGIN [A-Z ]*PRIVATE KEY-----'
if grep -E "^\+" | grep -E "$SECRETS_PATTERN" >/dev/null; then
    echo "Potential credential in added lines. Content withheld." >&2
    exit 1
fi
