#!/usr/bin/env node
/**
 * Deterministic marketing screenshot & focused-crop generator for getyouros.com.
 *
 * Serves pre-built `app/dist/` on an ephemeral localhost port in client-side Demo Mode,
 * hides the Demo Mode pairing banner so captures show clean app UI with the Converging Threads
 * sidebar mark, and exports:
 *   - 10 full-workspace desktop views (2240x1260 WebP, dark + light)
 *   - 10 phone views (780x1688 / 520x1125 WebP, dark + light)
 *   - 11 sidebar-free focused desktop crops (1320x848 / 1440x926 WebP, dark + light)
 *   - Refreshed 1200x630 social share card (`assets/share-card-v4.png`)
 */

import fs from 'node:fs';
import http from 'node:http';
import { createRequire } from 'node:module';
import os from 'node:os';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = path.resolve(__dirname, '..');
const appRequire = createRequire(path.join(REPO_ROOT, 'app/package.json'));
const { chromium } = appRequire('playwright');
const DIST_DIR = path.join(REPO_ROOT, 'app/dist');
const SITE_DIR = path.join(REPO_ROOT, 'marketing/getyouros');
const OUT_APP_DIR = path.join(REPO_ROOT, 'marketing/getyouros/assets/app');
const OUT_SHARE_CARD = path.join(REPO_ROOT, 'marketing/getyouros/assets/share-card-v4.png');
const TMP_DIR = fs.mkdtempSync(path.join(os.tmpdir(), 'youros-mkt-shots-'));
const CWEBP = fs.existsSync('/opt/homebrew/bin/cwebp') ? '/opt/homebrew/bin/cwebp' : 'cwebp';

const MIME_TYPES = {
  '.html': 'text/html; charset=utf-8',
  '.js': 'application/javascript; charset=utf-8',
  '.mjs': 'application/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.svg': 'image/svg+xml',
  '.png': 'image/png',
  '.webp': 'image/webp',
  '.woff2': 'font/woff2',
  '.json': 'application/json; charset=utf-8',
  '.webmanifest': 'application/manifest+json; charset=utf-8',
};

function startDistServer() {
  return new Promise((resolve, reject) => {
    const server = http.createServer((req, res) => {
      const parsed = new URL(req.url || '/', 'http://127.0.0.1');
      if (parsed.pathname === '/api/remote-access/session' || parsed.pathname === '/api/remote/session') {
        res.writeHead(200, { 'Content-Type': 'application/json; charset=utf-8' });
        res.end(
          JSON.stringify({
            is_remote: true,
            remote: true,
            authenticated: false,
            paired: false,
            enabled: true,
            connection_error: true,
          }),
        );
        return;
      }
      if (parsed.pathname.startsWith('/api/')) {
        res.writeHead(200, { 'Content-Type': 'application/json; charset=utf-8' });
        res.end('{}');
        return;
      }

      const siteRoutes = new Map([
        ['/keycraft', 'keycraft.html'],
        ['/keycraft.html', 'keycraft.html'],
        ['/keycraft.js', 'keycraft.js'],
        ['/theme-init.js', 'theme-init.js'],
        ['/styles.css', 'styles.css'],
        ['/favicon.svg', 'favicon.svg'],
      ]);
      if (siteRoutes.has(parsed.pathname) || parsed.pathname.startsWith('/assets/fonts/')) {
        const siteRel = siteRoutes.get(parsed.pathname) || decodeURIComponent(parsed.pathname.replace(/^\/+/, ''));
        const siteCandidate = path.join(SITE_DIR, siteRel);
        if (siteCandidate.startsWith(SITE_DIR) && fs.existsSync(siteCandidate) && fs.statSync(siteCandidate).isFile()) {
          const siteExt = path.extname(siteCandidate).toLowerCase();
          res.writeHead(200, {
            'Content-Type': MIME_TYPES[siteExt] || 'application/octet-stream',
            'Cache-Control': 'no-store',
          });
          fs.createReadStream(siteCandidate).pipe(res);
          return;
        }
      }

      const relPath = decodeURIComponent(parsed.pathname.replace(/^\/+/, ''));
      let candidate = path.join(DIST_DIR, relPath);
      if (!candidate.startsWith(DIST_DIR)) {
        res.writeHead(403);
        res.end('Forbidden');
        return;
      }
      if (!relPath || !fs.existsSync(candidate) || fs.statSync(candidate).isDirectory()) {
        candidate = path.join(DIST_DIR, 'index.html');
      }
      const ext = path.extname(candidate).toLowerCase();
      res.writeHead(200, {
        'Content-Type': MIME_TYPES[ext] || 'application/octet-stream',
        'Cache-Control': 'no-store',
      });
      fs.createReadStream(candidate).pipe(res);
    });
    server.on('error', reject);
    server.listen(0, '127.0.0.1', () => {
      const addr = server.address();
      resolve({ server, origin: `http://127.0.0.1:${addr.port}` });
    });
  });
}

function pngToWebp(pngPath, outWebpPath, { width, height, quality = 88 } = {}) {
  const args = ['-quiet', '-q', String(quality)];
  if (width && height) {
    args.push('-resize', String(width), String(height));
  }
  args.push(pngPath, '-o', outWebpPath);
  execFileSync(CWEBP, args);
}

const CLEAN_DEMO_CSS = `
  [data-testid="demo-mode-banner"] {
    display: none !important;
  }
  :root, html, body {
    --demo-banner-offset: 0px !important;
  }
  header:has([data-testid="topbar-search-btn"]) {
    top: 0px !important;
  }
  main#main-content {
    padding-top: 0px !important;
  }
  [data-tour="chat"] {
    top: 0px !important;
  }
  aside {
    top: 0px !important;
    padding-top: 0px !important;
  }
  *, *::before, *::after {
    transition-duration: 0s !important;
    animation-duration: 0s !important;
  }
`;

async function applyCleanCss(page) {
  await page.addStyleTag({ content: CLEAN_DEMO_CSS });
  await page.mouse.move(0, 0).catch(() => {});
  // Hide post-v5.20.0 "+ Decide" message action chip so screenshots strictly reflect shipped v5.20.0 UI
  await page.evaluate(() => {
    for (const btn of Array.from(document.querySelectorAll('button'))) {
      const txt = (btn.textContent || '').trim();
      if (txt === 'Decide' || txt.endsWith('Decide')) {
        btn.style.display = 'none';
      }
    }
  });
}

async function bootDemoMode(page, origin) {
  await page.goto(`${origin}/`, { waitUntil: 'networkidle' });
  await applyCleanCss(page);
  const tryBtn = page.getByRole('button', { name: /Try Demo Mode/i });
  await tryBtn.waitFor({ state: 'visible', timeout: 10000 });
  await tryBtn.click();
  await page.waitForTimeout(500);
  await applyCleanCss(page);
}

async function getCurrentAppTheme(page) {
  return page.evaluate(() => {
    const toggle = document.querySelector('[data-testid="theme-toggle"]');
    if (toggle) {
      const label = (toggle.getAttribute('aria-label') || '').toLowerCase();
      if (label.includes('switch to light')) return 'dark';
      if (label.includes('switch to dark')) return 'light';
    }
    if (document.querySelector('.dark')) return 'dark';
    return 'light';
  });
}

async function setAppTheme(page, targetTheme) {
  const current = await getCurrentAppTheme(page);
  if (current === targetTheme) return;

  const desktopToggle = page.locator('[data-testid="theme-toggle"]').first();
  if ((await desktopToggle.count()) > 0 && (await desktopToggle.isVisible())) {
    await desktopToggle.click();
    await page.waitForTimeout(280);
  }
  const after = await getCurrentAppTheme(page);
  if (after !== targetTheme) {
    throw new Error(`Expected theme ${targetTheme}, got ${after}`);
  }
}

async function navigateClientSide(page, routePath) {
  await page.evaluate((to) => {
    window.history.pushState({}, '', to);
    window.dispatchEvent(new PopStateEvent('popstate'));
  }, routePath);
  await page.waitForTimeout(420);
  await scrollMainContentBy(page, 0);
  await applyCleanCss(page);
}

async function openCodexHandoffWithPlan(page) {
  await navigateClientSide(page, '/chat');
  await page.waitForTimeout(300);

  // Switch active tab to Codex review handoff first
  const codexThread = page.getByText('Codex review handoff', { exact: false }).first();
  if ((await codexThread.count()) > 0 && (await codexThread.isVisible())) {
    await codexThread.click();
    await page.waitForTimeout(260);
  }

  // Open KeyCraft 65 Custom Keyboard Studio from /specs -> "Open in Workspace" so the full plan checklist renders side-by-side!
  await navigateClientSide(page, '/specs');
  await page.waitForTimeout(320);
  const planRow = page.getByText('KeyCraft 65 Custom Keyboard Studio', { exact: false }).first();
  if ((await planRow.count()) > 0 && (await planRow.isVisible())) {
    await planRow.click();
    await page.waitForTimeout(240);
  }
  const openInWsBtn = page.getByRole('button', { name: /Open in Workspace/i }).first();
  if ((await openInWsBtn.count()) > 0 && (await openInWsBtn.isVisible())) {
    await openInWsBtn.click();
    await page.waitForTimeout(420);
  } else {
    await navigateClientSide(page, '/chat');
    await page.waitForTimeout(300);
  }

  // Ensure Codex review handoff is the active thread alongside the open Workspace plan
  const codexAgain = page.getByText('Codex review handoff', { exact: false }).first();
  if ((await codexAgain.count()) > 0 && (await codexAgain.isVisible())) {
    await codexAgain.click();
    await page.waitForTimeout(240);
  }

  await applyCleanCss(page);
}

async function openSettingsSection(page, sectionLabel) {
  await navigateClientSide(page, '/settings');
  await page.waitForTimeout(350);
  const navBtn = page.locator('button, a').filter({ hasText: sectionLabel }).first();
  if ((await navBtn.count()) > 0 && (await navBtn.isVisible())) {
    await navBtn.click();
    await page.waitForTimeout(320);
  } else {
    // On mobile widths SettingsMenu renders a native <select> or dropdown button
    const sectionSelect = page.locator('select').filter({ hasText: sectionLabel }).first();
    if ((await sectionSelect.count()) > 0 && (await sectionSelect.isVisible())) {
      await sectionSelect.selectOption({ label: sectionLabel });
      await page.waitForTimeout(320);
    } else {
      const mobileToggle = page.locator('button').filter({ hasText: /AI accounts|Permissions & Safety/i }).first();
      if ((await mobileToggle.count()) > 0 && (await mobileToggle.isVisible())) {
        await mobileToggle.click();
        await page.waitForTimeout(200);
        const menuOption = page.locator('button, [role="option"], [role="menuitem"]').filter({ hasText: sectionLabel }).first();
        if ((await menuOption.count()) > 0 && (await menuOption.isVisible())) {
          await menuOption.click();
          await page.waitForTimeout(320);
        }
      }
    }
  }
  await applyCleanCss(page);
}

async function dismissPageExplainerIfPresent(page) {
  await page.evaluate(() => {
    // PageExplainer has a small close button ('×' or aria-label*="Dismiss" / "Hide") inside the top explainer card
    const buttons = Array.from(document.querySelectorAll('button'));
    for (const btn of buttons) {
      const label = (btn.getAttribute('aria-label') || '').toLowerCase();
      const txt = (btn.textContent || '').trim();
      if (
        label.includes('dismiss') ||
        label.includes('hide explainer') ||
        (txt === '×' && btn.closest('div[class*="rounded"]')?.textContent?.includes('What are Plans?'))
      ) {
        btn.click();
      }
    }
  });
  await page.waitForTimeout(180);
}

async function scrollMainContentBy(page, scrollTopPx) {
  await page.evaluate((px) => {
    // Find the primary scrollable pane to the right of <aside>
    const aside = document.querySelector('aside');
    const minLeft = aside ? aside.getBoundingClientRect().right - 5 : 150;
    const candidates = Array.from(document.querySelectorAll('main, div, section')).filter((el) => {
      const r = el.getBoundingClientRect();
      if (r.left < minLeft || r.width < 300) return false;
      const cs = getComputedStyle(el);
      return (
        (cs.overflowY === 'auto' || cs.overflowY === 'scroll') &&
        el.scrollHeight > el.clientHeight + 20
      );
    });
    // Sort widest scrollable content container first
    candidates.sort((a, b) => b.clientWidth - a.clientWidth);
    if (candidates[0]) {
      candidates[0].scrollTop = px;
    } else if (document.scrollingElement) {
      document.scrollingElement.scrollTop = px;
    }
  }, scrollTopPx);
  await page.waitForTimeout(180);
}

async function hideGlobalTopBarForCrop(page) {
  await page.addStyleTag({
    content: `
      [data-testid="topbar-spacer"],
      header:has([data-testid="topbar-search-btn"]) {
        display: none !important;
      }
    `,
  });
  await page.waitForTimeout(80);
}

async function getCleanContentClip(page) {
  await hideGlobalTopBarForCrop(page);
  return page.evaluate(() => {
    const aside = document.querySelector('aside');
    const left = aside ? Math.ceil(aside.getBoundingClientRect().right) : 200;
    const width = window.innerWidth - left;
    const idealHeight = Math.round((width * 720) / 1120);
    const height = Math.min(window.innerHeight, idealHeight);
    return { x: left, y: 0, width, height };
  });
}

async function capturePng(page, name, clip) {
  const pngPath = path.join(TMP_DIR, `${name}.png`);
  await page.screenshot({
    path: pngPath,
    fullPage: false,
    ...(clip ? { clip } : {}),
  });
  return pngPath;
}

async function renderCompositeCrop(browser, htmlContent, width, height, outName) {
  const ctx = await browser.newContext({
    viewport: { width, height },
    deviceScaleFactor: 2,
  });
  const page = await ctx.newPage();
  await page.setContent(htmlContent, { waitUntil: 'load' });
  await page.waitForTimeout(150);
  const pngPath = path.join(TMP_DIR, `${outName}.png`);
  await page.screenshot({ path: pngPath, fullPage: false });
  await ctx.close();
  return pngPath;
}

function fileToDataUri(filePath, mime = 'image/png') {
  return `data:${mime};base64,${fs.readFileSync(filePath).toString('base64')}`;
}

function buildStep5PhoneDesktopCompositeHtml({ tasksCropDataUri, phoneTasksDataUri, theme }) {
  const isLight = theme === 'light';
  const bg = isLight
    ? 'linear-gradient(145deg, #e2e8f0 0%, #cbd5e1 100%)'
    : 'linear-gradient(145deg, #131a2a 0%, #1b2438 100%)';
  const cardBorder = isLight ? 'rgba(15, 23, 42, 0.16)' : 'rgba(148, 163, 184, 0.30)';
  const cardShadow = isLight
    ? '0 18px 40px rgba(15, 23, 42, 0.14)'
    : '0 22px 48px rgba(0, 0, 0, 0.62)';
  const pillBg = isLight ? 'rgba(255, 255, 255, 0.96)' : 'rgba(24, 33, 52, 0.96)';
  const pillText = isLight ? '#0f172a' : '#f8fafc';
  const pillBorder = isLight ? 'rgba(5, 150, 105, 0.5)' : 'rgba(52, 211, 153, 0.5)';

  return `<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<style>
  * { box-sizing: border-box; margin: 0; padding: 0; }
  html, body {
    width: 1120px;
    height: 720px;
    overflow: hidden;
    background: ${bg};
    font-family: -apple-system, BlinkMacSystemFont, "Inter", "Segoe UI", sans-serif;
    -webkit-font-smoothing: antialiased;
  }
  .stage {
    position: relative;
    width: 1120px;
    height: 720px;
  }
  .desktop-card {
    position: absolute;
    left: 24px;
    top: 38px;
    width: 736px;
    height: 644px;
    border-radius: 18px;
    overflow: hidden;
    border: 1.5px solid ${cardBorder};
    box-shadow: ${cardShadow};
    background: ${isLight ? '#ffffff' : '#0b0f19'};
  }
  .desktop-card img {
    width: 100%;
    height: 100%;
    object-fit: contain;
    object-position: top center;
    display: block;
  }
  .phone-frame {
    position: absolute;
    right: 24px;
    top: 22px;
    width: 320px;
    height: 676px;
    padding: 9px;
    border-radius: 42px;
    background: linear-gradient(155deg, #334155 0%, #1e293b 45%, #0f172a 100%);
    border: 1.5px solid rgba(255, 255, 255, 0.25);
    box-shadow: 0 28px 60px rgba(0, 0, 0, 0.55), 0 0 0 1px rgba(15, 23, 42, 0.45);
    z-index: 4;
  }
  .phone-screen {
    width: 100%;
    height: 100%;
    border-radius: 34px;
    overflow: hidden;
    background: ${isLight ? '#f8fafc' : '#0d111a'};
    display: flex;
    flex-direction: column;
  }
  .phone-bar {
    height: 28px;
    padding: 0 20px;
    display: flex;
    align-items: center;
    justify-content: space-between;
    font-size: 11px;
    font-weight: 700;
    color: ${isLight ? '#0f172a' : '#e2e8f0'};
    background: ${isLight ? '#f8fafc' : '#0d111a'};
    position: relative;
    flex-shrink: 0;
  }
  .island {
    position: absolute;
    left: 50%;
    top: 6px;
    transform: translateX(-50%);
    width: 76px;
    height: 15px;
    border-radius: 999px;
    background: #020617;
  }
  .ts-pill {
    display: inline-flex;
    align-items: center;
    gap: 5px;
    font-size: 10px;
    font-weight: 700;
    color: ${isLight ? '#047857' : '#6ee7b7'};
  }
  .ts-dot {
    width: 6px;
    height: 6px;
    border-radius: 999px;
    background: #10b981;
  }
  .phone-img {
    width: 100%;
    flex: 1;
    min-height: 0;
    object-fit: cover;
    object-position: top center;
    display: block;
  }
  .sync-badge {
    position: absolute;
    left: 484px;
    bottom: 24px;
    z-index: 6;
    display: inline-flex;
    align-items: center;
    gap: 8px;
    padding: 9px 15px;
    border-radius: 999px;
    background: ${pillBg};
    color: ${pillText};
    border: 1.5px solid ${pillBorder};
    box-shadow: 0 12px 28px rgba(0, 0, 0, 0.3);
    font-size: 13.5px;
    font-weight: 700;
  }
</style>
</head>
<body>
  <div class="stage">
    <div class="desktop-card">
      <img src="${tasksCropDataUri}" alt="">
    </div>
    <div class="sync-badge">
      <span class="ts-dot"></span>
      <span>Synced over private network</span>
    </div>
    <div class="phone-frame">
      <div class="phone-screen">
        <div class="phone-bar">
          <span>9:41</span>
          <span class="island"></span>
          <span class="ts-pill"><span class="ts-dot"></span>Paired</span>
        </div>
        <img class="phone-img" src="${phoneTasksDataUri}" alt="">
      </div>
    </div>
  </div>
</body>
</html>`;
}

function buildShareCardHtml(heroCropDataUri) {
  return `<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<style>
  * { box-sizing: border-box; margin: 0; padding: 0; }
  html, body {
    width: 1200px;
    height: 630px;
    overflow: hidden;
    background: #131a2a;
    color: #f8fafc;
    font-family: -apple-system, BlinkMacSystemFont, "Inter", "Segoe UI", sans-serif;
    -webkit-font-smoothing: antialiased;
  }
  .card {
    width: 1200px;
    height: 630px;
    display: grid;
    grid-template-columns: 438px 1fr;
    gap: 28px;
    align-items: center;
    padding: 44px 44px 44px 50px;
    background: #131a2a;
  }
  .brand {
    display: flex;
    align-items: center;
    gap: 14px;
    margin-bottom: 26px;
  }
  .brand-word {
    font-size: 32px;
    font-weight: 800;
    letter-spacing: -0.03em;
    color: #f8fafc;
  }
  h1 {
    font-size: 50px;
    line-height: 1.06;
    font-weight: 800;
    letter-spacing: -0.035em;
    margin-bottom: 18px;
    color: #ffffff;
  }
  .lead {
    font-size: 21px;
    line-height: 1.42;
    color: #cbd5e1;
    margin-bottom: 28px;
  }
  .footer-row {
    display: flex;
    align-items: center;
    gap: 12px;
    flex-wrap: wrap;
  }
  .domain {
    font-size: 21px;
    font-weight: 800;
    color: #f472b6;
    letter-spacing: -0.01em;
  }
  .pill {
    font-size: 14px;
    font-weight: 600;
    color: #e2e8f0;
    padding: 7px 13px;
    border-radius: 999px;
    border: 1px solid rgba(148, 163, 184, 0.32);
    background: rgba(27, 36, 56, 0.92);
  }
  .shot-wrap {
    width: 642px;
    height: 428px;
    border-radius: 18px;
    padding: 8px;
    background: #1b2438;
    border: 1.5px solid rgba(148, 163, 184, 0.30);
    box-shadow: 0 28px 64px rgba(0, 0, 0, 0.58);
    overflow: hidden;
  }
  .shot-wrap img {
    width: 100%;
    height: 100%;
    border-radius: 11px;
    object-fit: contain;
    background: #0b0f19;
    display: block;
  }
</style>
</head>
<body>
  <div class="card">
    <div>
      <div class="brand">
        <svg width="50" height="50" viewBox="0 0 100 100" fill="none" xmlns="http://www.w3.org/2000/svg">
          <rect x="6" y="6" width="88" height="88" rx="22" fill="#1b2438" stroke="#334155" stroke-width="3"/>
          <path d="M22 30H42C51 30 55 44 65 44H78" stroke="#ec4899" stroke-width="8" stroke-linecap="round" stroke-linejoin="round"/>
          <path d="M22 50H78" stroke="#8b5cf6" stroke-width="8" stroke-linecap="round" stroke-linejoin="round"/>
          <path d="M22 70H42C51 70 55 56 65 56H78" stroke="#3b82f6" stroke-width="8" stroke-linecap="round" stroke-linejoin="round"/>
        </svg>
        <span class="brand-word">yourOS</span>
      </div>
      <h1>All your AIs, working together.</h1>
      <p class="lead">One local workspace for Claude, Gemini, and Codex. Shared plans, tasks, and independent review.</p>
      <div class="footer-row">
        <span class="domain">getyouros.com</span>
        <span class="pill">Free &amp; open source · Use your existing AI plans</span>
      </div>
    </div>
    <div class="shot-wrap">
      <img src="${heroCropDataUri}" alt="">
    </div>
  </div>
</body>
</html>`;
}

async function main() {
  const cropsOnly = process.argv.includes('--crops-only');
  const { server, origin } = await startDistServer();
  const browser = await chromium.launch({ headless: true });

  try {
    const pngStore = {};

    if (!cropsOnly) {
      // 1. Full desktop screenshots (1360x765 CSS @ 2x -> 1440x810 WebP so all 3 columns in Chat + Workspace plan have room while text stays crisp and large!)
    const deskCtx = await browser.newContext({
      viewport: { width: 1360, height: 765 },
      deviceScaleFactor: 2,
    });
    const deskPage = await deskCtx.newPage();
    await bootDemoMode(deskPage, origin);

    for (const theme of ['dark', 'light']) {
      await setAppTheme(deskPage, theme);
      const suffix = theme === 'light' ? '-light' : '';

      // Dashboard
      await navigateClientSide(deskPage, '/');
      await deskPage.waitForTimeout(420);
      const dashPng = await capturePng(deskPage, `dashboard-v6${suffix}`);
      pngToWebp(dashPng, path.join(OUT_APP_DIR, `dashboard-v6${suffix}.webp`), { width: 2240, height: 1260, quality: 88 });

      // Chat + open Workspace plan pane (Codex review handoff)
      await openCodexHandoffWithPlan(deskPage);
      const chatPng = await capturePng(deskPage, `chat-workspace-v6${suffix}`);
      pngToWebp(chatPng, path.join(OUT_APP_DIR, `chat-workspace-v6${suffix}.webp`), { width: 2240, height: 1260, quality: 88 });

      // Plans (/specs)
      await navigateClientSide(deskPage, '/specs');
      await deskPage.waitForTimeout(380);
      await dismissPageExplainerIfPresent(deskPage);
      const plansPng = await capturePng(deskPage, `plans-v6${suffix}`);
      pngToWebp(plansPng, path.join(OUT_APP_DIR, `plans-v6${suffix}.webp`), { width: 2240, height: 1260, quality: 88 });

      // Agents (/agents)
      await navigateClientSide(deskPage, '/agents');
      await deskPage.waitForTimeout(380);
      const agentsPng = await capturePng(deskPage, `agents-v6${suffix}`);
      pngToWebp(agentsPng, path.join(OUT_APP_DIR, `agents-v6${suffix}.webp`), { width: 2240, height: 1260, quality: 88 });

      // Tasks (/tasks)
      await navigateClientSide(deskPage, '/tasks');
      await deskPage.waitForTimeout(380);
      const tasksPng = await capturePng(deskPage, `tasks-v6${suffix}`);
      pngToWebp(tasksPng, path.join(OUT_APP_DIR, `tasks-v6${suffix}.webp`), { width: 2240, height: 1260, quality: 88 });

      // Usage: Plan Limits (/costs?tab=plans)
      await navigateClientSide(deskPage, '/costs?tab=plans');
      await deskPage.waitForTimeout(380);
      const usagePlansPng = await capturePng(deskPage, `usage-plans-v6${suffix}`);
      pngToWebp(usagePlansPng, path.join(OUT_APP_DIR, `usage-plans-v6${suffix}.webp`), { width: 2240, height: 1260, quality: 88 });

      // Usage: Overview (/costs?tab=overview)
      await navigateClientSide(deskPage, '/costs?tab=overview');
      await deskPage.waitForTimeout(380);
      const usageOverviewPng = await capturePng(deskPage, `usage-overview-v6${suffix}`);
      pngToWebp(usageOverviewPng, path.join(OUT_APP_DIR, `usage-overview-v6${suffix}.webp`), { width: 2240, height: 1260, quality: 88 });

      // Usage: History (/costs?tab=history)
      await navigateClientSide(deskPage, '/costs?tab=history');
      await deskPage.waitForTimeout(380);
      const usageHistoryPng = await capturePng(deskPage, `usage-history-v6${suffix}`);
      pngToWebp(usageHistoryPng, path.join(OUT_APP_DIR, `usage-history-v6${suffix}.webp`), { width: 2240, height: 1260, quality: 88 });

      // Settings: AI Accounts
      await openSettingsSection(deskPage, 'AI accounts');
      const accountsPng = await capturePng(deskPage, `settings-accounts-v6${suffix}`);
      pngToWebp(accountsPng, path.join(OUT_APP_DIR, `settings-accounts-v6${suffix}.webp`), { width: 2240, height: 1260, quality: 88 });

      // Settings: Permissions & Safety
      await openSettingsSection(deskPage, 'Permissions & Safety');
      const safetyPng = await capturePng(deskPage, `settings-safety-v6${suffix}`);
      pngToWebp(safetyPng, path.join(OUT_APP_DIR, `settings-safety-v6${suffix}.webp`), { width: 2240, height: 1260, quality: 88 });
    }
    await deskCtx.close();
    }

    if (!cropsOnly) {
    // 2. Focused Hero crop: 1200px viewport so after 200px sidebar, the main Chat + Workspace Plan pane is 1000x643 (exact 1120:720 aspect ratio!)
    // Collapsing the inner "Chats" drawer dedicates 100% of that 1000x643 frame to Multi-AI Conversation + Model Switcher + Open Workspace Plan!
    const heroCtx = await browser.newContext({
      viewport: { width: 1200, height: 643 },
      deviceScaleFactor: 2,
    });
    const heroPage = await heroCtx.newPage();
    await bootDemoMode(heroPage, origin);

    for (const theme of ['dark', 'light']) {
      await setAppTheme(heroPage, theme);
      const suffix = theme === 'light' ? '-light' : '';
      await openCodexHandoffWithPlan(heroPage);

      // Collapse the secondary "Chats" drawer via its explicit testid so Conversation + Workspace Plan fill 100% of the card!
      const hideChatsBtn = heroPage.locator('[data-testid="chat-list-close"]').first();
      if ((await hideChatsBtn.count()) > 0 && (await hideChatsBtn.isVisible())) {
        await hideChatsBtn.click();
        await heroPage.waitForTimeout(250);
      }
      await applyCleanCss(heroPage);

      const heroRect = await heroPage.evaluate(() => {
        const aside = document.querySelector('aside');
        const left = aside ? Math.ceil(aside.getBoundingClientRect().right) : 200;
        return { x: left, y: 0, width: window.innerWidth - left, height: window.innerHeight };
      });
      const heroCropPng = await capturePng(heroPage, `hero-handoff-crop-v6${suffix}`, heroRect);
      pngStore[`hero-${theme}`] = heroCropPng;
      pngToWebp(heroCropPng, path.join(OUT_APP_DIR, `hero-handoff-crop-v6${suffix}.webp`), {
        width: 1440,
        height: 926,
        quality: 90,
      });
    }
    await heroCtx.close();
    }

    // 3. Focused, compact desktop crops for Homepage Steps 01-04 (viewport 1040x540 -> main content 840x540 = exact 1120:720 with TopBar hidden!)
    const cropCtx = await browser.newContext({
      viewport: { width: 1040, height: 540 },
      deviceScaleFactor: 2,
    });
    const cropPage = await cropCtx.newPage();
    await bootDemoMode(cropPage, origin);

    for (const theme of ['dark', 'light']) {
      await setAppTheme(cropPage, theme);
      const suffix = theme === 'light' ? '-light' : '';

      // Step 01: Multi-AI Chat & Switcher crop (/chat, Codex review handoff with Chats list + Keep context + Claude/Codex/Gemini/All switcher)
      await navigateClientSide(cropPage, '/chat');
      await cropPage.waitForTimeout(320);
      const step1Codex = cropPage.getByText('Codex review handoff', { exact: false }).first();
      if ((await step1Codex.count()) > 0 && (await step1Codex.isVisible())) {
        await step1Codex.click();
        await cropPage.waitForTimeout(260);
      }
      await hideGlobalTopBarForCrop(cropPage);
      await applyCleanCss(cropPage);
      const step1Clip = await getCleanContentClip(cropPage);
      const step1Png = await capturePng(cropPage, `step1-chat-crop-v6${suffix}`, step1Clip);
      pngToWebp(step1Png, path.join(OUT_APP_DIR, `step1-chat-crop-v6${suffix}.webp`), {
        width: 1320,
        height: 848,
        quality: 90,
      });

      // Step 02: Plans crop (/specs, dismiss "What are Plans?" explainer so header + all KeyCraft 65 plans fit cleanly!)
      await navigateClientSide(cropPage, '/specs');
      await cropPage.waitForTimeout(350);
      await dismissPageExplainerIfPresent(cropPage);
      const step2Clip = await getCleanContentClip(cropPage);
      const step2Png = await capturePng(cropPage, `step2-plans-crop-v6${suffix}`, step2Clip);
      pngToWebp(step2Png, path.join(OUT_APP_DIR, `step2-plans-crop-v6${suffix}.webp`), {
        width: 1320,
        height: 848,
        quality: 90,
      });

      // Step 03: Agents crop (/agents, scroll inner container so file lock + running agent + "Continue with another AI" button are completely visible!)
      await navigateClientSide(cropPage, '/agents');
      await cropPage.waitForTimeout(350);
      await hideGlobalTopBarForCrop(cropPage);
      await scrollMainContentBy(cropPage, 140);
      const step3Clip = await getCleanContentClip(cropPage);
      const step3Png = await capturePng(cropPage, `step3-agents-crop-v6${suffix}`, step3Clip);
      pngToWebp(step3Png, path.join(OUT_APP_DIR, `step3-agents-crop-v6${suffix}.webp`), {
        width: 1320,
        height: 848,
        quality: 90,
      });

      // Usage subpage sidebar-free crops (/costs?tab=plans, overview, history)
      for (const [cropName, usageRoute] of [
        ['usage-plans-crop-v6', '/costs?tab=plans'],
        ['usage-overview-crop-v6', '/costs?tab=overview'],
        ['usage-history-crop-v6', '/costs?tab=history'],
      ]) {
        await cropPage.setViewportSize({ width: 1040, height: 540 });
        await navigateClientSide(cropPage, usageRoute);
        await cropPage.waitForTimeout(380);
        await hideGlobalTopBarForCrop(cropPage);
        await scrollMainContentBy(cropPage, 0);
        const usageClip = await getCleanContentClip(cropPage);
        const usagePng = await capturePng(cropPage, `${cropName}${suffix}`, usageClip);
        pngToWebp(usagePng, path.join(OUT_APP_DIR, `${cropName}${suffix}.webp`), {
          width: 1320,
          height: 848,
          quality: 90,
        });
      }

      // Settings: AI Accounts tight card crop (/settings -> AI accounts, zero outer sidebar, zero Settings sub-nav, zero top update banner or right dead space)
      await cropPage.setViewportSize({ width: 1280, height: 1100 });
      await openSettingsSection(cropPage, 'AI accounts');
      await hideGlobalTopBarForCrop(cropPage);
      await cropPage.waitForTimeout(180);
      const accountsClip = await cropPage.evaluate(() => {
        for (const el of Array.from(document.querySelectorAll('*'))) {
          if (el.scrollTop > 0) el.scrollTop = 0;
        }
        window.scrollTo(0, 0);
        const accHeading = Array.from(document.querySelectorAll('h3, h2, h1, div')).find(
          (el) => (el.textContent || '').trim() === 'AI Accounts',
        );
        const accCard =
          accHeading?.closest('div[class*="rounded-2xl"], div[class*="rounded-xl"], section')
          || accHeading?.closest('div[class*="rounded"]');
        if (!accCard) {
          throw new Error('Could not locate AI Accounts card');
        }
        const r = accCard.getBoundingClientRect();
        const pad = 14;
        const x = Math.max(0, Math.floor(r.left) - pad);
        const y = Math.max(0, Math.floor(r.top) - pad);
        const width = Math.min(window.innerWidth - x, Math.ceil(r.width) + pad * 2);
        const height = Math.round((width * 720) / 1120);
        return { x, y, width, height };
      });
      const accountsCropPng = await capturePng(cropPage, `settings-accounts-crop-v6${suffix}`, accountsClip);
      pngToWebp(accountsCropPng, path.join(OUT_APP_DIR, `settings-accounts-crop-v6${suffix}.webp`), {
        width: 1320,
        height: 848,
        quality: 90,
      });

      // Step 04: Independent review before merge tight card crop (/settings -> Permissions & Safety, zero cut-off card above, zero right dead space)
      await cropPage.setViewportSize({ width: 1280, height: 1200 });
      await openSettingsSection(cropPage, 'Permissions & Safety');
      await hideGlobalTopBarForCrop(cropPage);
      await cropPage.waitForTimeout(180);
      const step4Clip = await cropPage.evaluate(() => {
        for (const el of Array.from(document.querySelectorAll('*'))) {
          if (el.scrollTop > 0) el.scrollTop = 0;
        }
        window.scrollTo(0, 0);
        const reviewCardHeading = Array.from(document.querySelectorAll('h3, h2, div')).find(
          (el) => (el.textContent || '').trim() === 'Independent review before merge',
        );
        const reviewCard =
          reviewCardHeading?.closest('div[class*="rounded-2xl"], div[class*="rounded-xl"], section')
          || reviewCardHeading?.closest('div[class*="rounded"]');
        if (!reviewCard) {
          throw new Error('Could not locate Independent review before merge card');
        }
        const r0 = reviewCard.getBoundingClientRect();
        if (r0.top > 340) {
          let scroller = reviewCard.parentElement;
          while (scroller) {
            const cs = getComputedStyle(scroller);
            if ((cs.overflowY === 'auto' || cs.overflowY === 'scroll') && scroller.scrollHeight > scroller.clientHeight) {
              break;
            }
            scroller = scroller.parentElement;
          }
          if (scroller) scroller.scrollTop += Math.round(r0.top - 40);
          else window.scrollBy(0, Math.round(r0.top - 40));
        }
        const r = reviewCard.getBoundingClientRect();
        const pad = 14;
        const x = Math.max(0, Math.floor(r.left) - pad);
        const y = Math.max(0, Math.floor(r.top) - pad);
        const width = Math.min(window.innerWidth - x, Math.ceil(r.width) + pad * 2);
        const height = Math.round((width * 720) / 1120);
        return { x, y, width, height };
      });
      const step4Png = await capturePng(cropPage, `step4-review-crop-v6${suffix}`, step4Clip);
      pngToWebp(step4Png, path.join(OUT_APP_DIR, `step4-review-crop-v6${suffix}.webp`), {
        width: 1320,
        height: 848,
        quality: 90,
      });

      // Desktop Tasks pane crop for Step 05 composite (keep >= 1024px lg: desktop breakpoint, reset all scrollable ancestors to 0, and verify "Tasks" heading is unclipped!)
      await cropPage.setViewportSize({ width: 1024, height: 718 });
      await navigateClientSide(cropPage, '/tasks');
      await cropPage.waitForTimeout(350);
      await hideGlobalTopBarForCrop(cropPage);
      const tasksClip = await cropPage.evaluate(() => {
        for (const el of Array.from(document.querySelectorAll('*'))) {
          if (el.scrollTop > 0) el.scrollTop = 0;
        }
        window.scrollTo(0, 0);
        const aside = document.querySelector('aside');
        const left = aside ? Math.ceil(aside.getBoundingClientRect().right) : 200;
        const tasksHeading = Array.from(document.querySelectorAll('h1, h2')).find((el) =>
          (el.textContent || '').includes('Tasks'),
        );
        const hr = tasksHeading?.getBoundingClientRect();
        if (!hr || hr.top < 6) {
          throw new Error(`Step 5 Tasks heading clipped at top: ${JSON.stringify(hr)}`);
        }
        return { x: left, y: 0, width: window.innerWidth - left, height: window.innerHeight };
      });
      pngStore[`tasks-crop-${theme}`] = await capturePng(cropPage, `tasks-pane-crop-${theme}`, tasksClip);
      await cropPage.setViewportSize({ width: 1040, height: 540 });
    }
    await cropCtx.close();

    if (!cropsOnly) {
    // 4. Banner-free Phone screenshots (390x844 @ 2x -> 780x1688 WebP, dark + light)
    for (const theme of ['dark', 'light']) {
      const phoneCtx = await browser.newContext({
        viewport: { width: 1100, height: 844 },
        deviceScaleFactor: 2,
      });
      const phonePage = await phoneCtx.newPage();
      await bootDemoMode(phonePage, origin);
      await setAppTheme(phonePage, theme);
      const suffix = theme === 'light' ? '-light' : '';

      // Capture Codex review handoff on phone first (select thread while desktop Chats sidebar is open at 1100px, then resize to 390x844!)
      await navigateClientSide(phonePage, '/chat');
      await phonePage.waitForTimeout(380);
      const codexPhoneItem = phonePage.getByText('Codex review handoff', { exact: false }).first();
      if ((await codexPhoneItem.count()) > 0 && (await codexPhoneItem.isVisible())) {
        await codexPhoneItem.click();
        await phonePage.waitForTimeout(320);
      }
      await phonePage.setViewportSize({ width: 390, height: 844 });
      await applyCleanCss(phonePage);
      await phonePage.waitForTimeout(320);
      const handoffPhonePng = await capturePng(phonePage, `chat-handoff-phone-v6${suffix}`);
      pngToWebp(handoffPhonePng, path.join(OUT_APP_DIR, `chat-handoff-phone-v6${suffix}.webp`), {
        width: 520,
        height: 1125,
        quality: 84,
      });

      // Switch back to KeyCraft 65 keyboard studio (which has the Approve / Deny card) for chat-phone-v6 & Step 5!
      await phonePage.setViewportSize({ width: 1100, height: 844 });
      await phonePage.waitForTimeout(240);
      const approvalPhoneItem = phonePage.getByText('KeyCraft 65 keyboard studio', { exact: false }).first();
      if ((await approvalPhoneItem.count()) > 0 && (await approvalPhoneItem.isVisible())) {
        await approvalPhoneItem.click();
        await phonePage.waitForTimeout(320);
      }
      await phonePage.setViewportSize({ width: 390, height: 844 });
      await applyCleanCss(phonePage);
      await phonePage.waitForTimeout(350);

      const phoneRoutes = [
        { name: 'dashboard-phone-v6', route: '/' },
        { name: 'chat-phone-v6', route: '/chat' },
        { name: 'plans-phone-v6', route: '/specs' },
        { name: 'agents-phone-v6', route: '/agents' },
        { name: 'tasks-phone-v6', route: '/tasks' },
        { name: 'usage-plans-phone-v6', route: '/costs?tab=plans' },
        { name: 'usage-overview-phone-v6', route: '/costs?tab=overview' },
        { name: 'usage-history-phone-v6', route: '/costs?tab=history' },
      ];

      const compactPhoneNames = new Set([
        'chat-phone-v6',
        'plans-phone-v6',
        'agents-phone-v6',
        'tasks-phone-v6',
      ]);

      for (const item of phoneRoutes) {
        await navigateClientSide(phonePage, item.route);
        await phonePage.waitForTimeout(320);
        if (item.route === '/specs') {
          await dismissPageExplainerIfPresent(phonePage);
        }
        const pPng = await capturePng(phonePage, `${item.name}${suffix}`);
        if (item.name === 'chat-phone-v6') {
          pngStore[`phone-approval-${theme}`] = pPng;
        }
        if (item.name === 'tasks-phone-v6') {
          pngStore[`phone-tasks-${theme}`] = pPng;
        }
        const isCompact = compactPhoneNames.has(item.name);
        pngToWebp(pPng, path.join(OUT_APP_DIR, `${item.name}${suffix}.webp`), {
          width: isCompact ? 520 : 780,
          height: isCompact ? 1125 : 1688,
          quality: isCompact ? 84 : 86,
        });
      }

      await openSettingsSection(phonePage, 'AI accounts');
      const accPhonePng = await capturePng(phonePage, `settings-accounts-phone-v6${suffix}`);
      pngToWebp(accPhonePng, path.join(OUT_APP_DIR, `settings-accounts-phone-v6${suffix}.webp`), {
        width: 780,
        height: 1688,
        quality: 86,
      });

      await openSettingsSection(phonePage, 'Permissions & Safety');
      await phonePage.evaluate(() => {
        const heading = Array.from(document.querySelectorAll('h3, h2, div')).find(
          (el) => (el.textContent || '').trim() === 'Independent review before merge',
        );
        const card = heading?.closest('div[class*="rounded"]');
        if (card) {
          card.scrollIntoView({ block: 'start' });
          window.scrollBy(0, -72);
        }
      });
      await phonePage.waitForTimeout(220);
      const safePhonePng = await capturePng(phonePage, `settings-safety-phone-v6${suffix}`);
      pngToWebp(safePhonePng, path.join(OUT_APP_DIR, `settings-safety-phone-v6${suffix}.webp`), {
        width: 520,
        height: 1125,
        quality: 84,
      });

      await phoneCtx.close();
    }
    }

    // 5. Step 05 Composite (Paired iPhone Companion Approve/Deny + Local Synced Tasks Board, dark + light)
    for (const theme of ['dark', 'light']) {
      const suffix = theme === 'light' ? '-light' : '';
      const phoneImgUri = pngStore[`phone-approval-${theme}`]
        ? fileToDataUri(pngStore[`phone-approval-${theme}`], 'image/png')
        : fileToDataUri(path.join(OUT_APP_DIR, `chat-phone-v6${suffix}.webp`), 'image/webp');
      const compHtml = buildStep5PhoneDesktopCompositeHtml({
        tasksCropDataUri: fileToDataUri(pngStore[`tasks-crop-${theme}`], 'image/png'),
        phoneTasksDataUri: phoneImgUri,
        theme,
      });
      const compPng = await renderCompositeCrop(browser, compHtml, 1120, 720, `step5-phone-crop-v6${suffix}`);
      pngToWebp(compPng, path.join(OUT_APP_DIR, `step5-phone-crop-v6${suffix}.webp`), {
        width: 1320,
        height: 848,
        quality: 90,
      });
    }

    // 5b. KeyCraft 65 live sample studio crop (1320x848 @ 2x -> 1320x848 WebP, dark + light)
    const kcCtx = await browser.newContext({
      viewport: { width: 1320, height: 848 },
      deviceScaleFactor: 2,
    });
    const kcPage = await kcCtx.newPage();
    for (const theme of ['dark', 'light']) {
      const suffix = theme === 'light' ? '-light' : '';
      await kcPage.goto(`${origin}/keycraft`, { waitUntil: 'networkidle' });
      await kcPage.evaluate((t) => {
        localStorage.setItem('youros-site-theme', t);
        document.documentElement.setAttribute('data-theme', t);
      }, theme);
      await kcPage.evaluate(() => (document.fonts ? document.fonts.ready : Promise.resolve()));
      await kcPage.waitForTimeout(220);
      const kcPng = await capturePng(kcPage, `keycraft-studio-crop-v6${suffix}`);
      pngToWebp(kcPng, path.join(OUT_APP_DIR, `keycraft-studio-crop-v6${suffix}.webp`), {
        width: 1320,
        height: 848,
        quality: 90,
      });
    }
    await kcCtx.close();

    if (!cropsOnly) {
    // 6. Refreshed 1200x630 Social Share Card (`share-card-v4.png`, 1x exact 1200x630 PNG)
    const shareCtx = await browser.newContext({
      viewport: { width: 1200, height: 630 },
      deviceScaleFactor: 1,
    });
    const sharePage = await shareCtx.newPage();
    await sharePage.setContent(buildShareCardHtml(fileToDataUri(pngStore['hero-dark'])), {
      waitUntil: 'load',
    });
    await sharePage.waitForTimeout(150);
    await sharePage.screenshot({ path: OUT_SHARE_CARD, fullPage: false });
    await shareCtx.close();
    const retiredShareCard = path.join(SITE_DIR, 'assets/share-card-v3.png');
    if (fs.existsSync(retiredShareCard)) {
      fs.rmSync(retiredShareCard, { force: true });
    }
    }

    console.log('Successfully generated all v6 dark/light full views, phone views, sidebar-free crops, and share-card-v4.png.');
  } finally {
    await browser.close();
    server.close();
    fs.rmSync(TMP_DIR, { recursive: true, force: true });
  }
}

main().catch((err) => {
  console.error(err);
  process.exit(1);
});
