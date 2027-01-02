#!/usr/bin/env bash
# Safe staging deploy script for getyouros.com (Cloudflare Pages).
# Runs release-manifest sync + full Playwright/CSP checks first, then deploys
# from a clean temporary staging folder that strips internal docs (README.md,
# DESIGN.md, release-manifest.json, .wrangler) so internal notes never leak live.

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SITE_SRC="$REPO_ROOT/marketing/getyouros"

echo "1/4 Verifying release manifest parity..."
node "$REPO_ROOT/scripts/sync-marketing-release.mjs" --check

echo "2/4 Running Playwright + production CSP check suite..."
node "$REPO_ROOT/scripts/check-marketing-site.mjs"

STAGE_DIR="$(mktemp -d "${TMPDIR:-/tmp}/getyouros-deploy.XXXXXX")"
cleanup() {
  rm -rf "$STAGE_DIR"
}
trap cleanup EXIT

echo "3/4 Staging clean public bundle in $STAGE_DIR..."
rsync -a \
  --exclude='.DS_Store' \
  --exclude='.wrangler' \
  --exclude='README.md' \
  --exclude='DESIGN.md' \
  --exclude='release-manifest.json' \
  --exclude='assets/share-card.png' \
  --exclude='assets/share-card-v3.png' \
  --exclude='assets/demo/youros-tour-v7.mp4' \
  --exclude='assets/app/*-v4.webp' \
  "$SITE_SRC/" "$STAGE_DIR/"

if [[ "${1:-}" == "--dry-run" ]]; then
  echo "4/4 Dry run complete. Files staged (README.md, DESIGN.md, release-manifest.json excluded):"
  ls -la "$STAGE_DIR"
  exit 0
fi

echo "4/4 Deploying to Cloudflare Pages project 'getyouros'..."
npx wrangler pages deploy "$STAGE_DIR" --project-name=getyouros

if [[ "${PING_INDEXNOW:-0}" == "1" ]]; then
  echo "Pinging IndexNow..."
  node "$REPO_ROOT/scripts/indexnow-ping-site.mjs"
fi
