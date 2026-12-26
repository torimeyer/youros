#!/usr/bin/env bash
# Install script for test-plan skill

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
SKILL_DIR="${HOME}/.claude/skills/test-plan"
mkdir -p "$SKILL_DIR/scripts" "$SKILL_DIR/reference"

echo "Installing test-plan skill..."

# Copy files relative to this script's own directory
cp "$SCRIPT_DIR/SKILL.md" "$SKILL_DIR/"
cp "$SCRIPT_DIR/scripts/parse-stan.ts" "$SKILL_DIR/scripts/"
cp "$SCRIPT_DIR/reference/stan-format.md" "$SKILL_DIR/reference/"

# Check prerequisites
if ! command -v playwright-cli &> /dev/null; then
    echo "Warning: playwright-cli not found."
    echo "Run: npm install -g @playwright/cli@latest && playwright-cli install --skills"
fi

echo "Done. test-plan skill is now available in $SKILL_DIR"
