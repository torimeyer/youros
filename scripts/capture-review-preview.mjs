#!/usr/bin/env node
// Isolated local UI preview screenshot capture for yourOS review gate.
// Strictly blocks all requests outside the exact preview origin and all /api/ routes.

import { createRequire } from 'node:module';
import { chmodSync, mkdirSync } from 'node:fs';
import { resolve, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const __dirname = fileURLToPath(new URL('.', import.meta.url));
const appRequire = createRequire(resolve(__dirname, '../app/package.json'));

function parseArgs(argv) {
  const out = {};
  for (let i = 2; i < argv.length; i += 2) {
    const key = argv[i];
    const val = argv[i + 1];
    if (key && key.startsWith('--') && val !== undefined) {
      out[key.slice(2)] = val;
    }
  }
  return out;
}

async function main() {
  const args = parseArgs(process.argv);
  const rawUrl = args.url || '';
  const outDir = args['out-dir'] || '';
  if (!rawUrl || !outDir) {
    process.stderr.write('Missing --url or --out-dir\n');
    process.exit(2);
  }

  let parsed;
  try {
    parsed = new URL(rawUrl);
  } catch {
    process.stderr.write('Invalid preview URL\n');
    process.exit(2);
  }

  if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') {
    process.stderr.write('Preview URL must be http or https\n');
    process.exit(2);
  }
  if (parsed.hostname !== '127.0.0.1' && parsed.hostname !== 'localhost') {
    process.stderr.write('Preview URL must point to localhost or 127.0.0.1\n');
    process.exit(2);
  }
  const allowedOrigin = parsed.origin;

  let playwright;
  try {
    playwright = appRequire('playwright');
  } catch (err) {
    process.stderr.write(`Playwright unavailable: ${err.message}\n`);
    process.exit(3);
  }

  mkdirSync(outDir, { recursive: true, mode: 0o700 });

  const viewports = [
    { name: 'desktop', label: 'Desktop 1280x800', width: 1280, height: 800, filename: 'desktop-1280x800.png' },
    { name: 'mobile', label: 'Mobile 390x844', width: 390, height: 844, filename: 'mobile-390x844.png' },
  ];

  const browser = await playwright.chromium.launch({ headless: true });
  const captured = [];
  try {
    for (const vp of viewports) {
      const context = await browser.newContext({
        viewport: { width: vp.width, height: vp.height },
        javaScriptEnabled: true,
        bypassCSP: false,
      });
      await context.route('**/*', (route) => {
        const reqUrl = route.request().url();
        try {
          const u = new URL(reqUrl);
          if (u.origin !== allowedOrigin || u.pathname.startsWith('/api/') || u.pathname === '/api') {
            return route.abort('blockedbyclient');
          }
          return route.continue();
        } catch {
          return route.abort('blockedbyclient');
        }
      });

      const page = await context.newPage();
      try {
        await page.goto(rawUrl, { waitUntil: 'domcontentloaded', timeout: 12000 });
        await page.waitForTimeout(450);
        const dest = join(outDir, vp.filename);
        await page.screenshot({ path: dest, fullPage: false });
        try {
          chmodSync(dest, 0o600);
        } catch {
          // Best-effort permission tightening
        }
        captured.push({
          filename: vp.filename,
          viewport: vp.label,
          url: rawUrl,
        });
      } finally {
        await context.close();
      }
    }
  } finally {
    await browser.close();
  }

  process.stdout.write(JSON.stringify({ captured }) + '\n');
}

main().catch((err) => {
  process.stderr.write(`Preview capture failed: ${err?.message || String(err)}\n`);
  process.exit(1);
});
