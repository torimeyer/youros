#!/usr/bin/env node
/**
 * Automated browser verification for the getyouros.com static website.
 * Serves marketing/getyouros/ on an ephemeral local port and checks links,
 * metadata, interactions, image loading, and responsive layout across viewports.
 */

import http from 'node:http';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { chromium } from '../app/node_modules/playwright/index.mjs';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const repoRoot = path.resolve(__dirname, '..');
const siteRoot = path.join(repoRoot, 'marketing', 'getyouros');

const args = process.argv.slice(2);
const shotsIdx = args.indexOf('--screenshots-dir');
const screenshotsDir = shotsIdx !== -1 ? args[shotsIdx + 1] : null;
if (screenshotsDir) {
  fs.mkdirSync(screenshotsDir, { recursive: true });
}

const MIME = {
  '.html': 'text/html; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.js': 'application/javascript; charset=utf-8',
  '.svg': 'image/svg+xml',
  '.png': 'image/png',
  '.webp': 'image/webp',
  '.xml': 'application/xml; charset=utf-8',
  '.txt': 'text/plain; charset=utf-8',
  '.json': 'application/json; charset=utf-8',
};

function resolveFile(urlPath) {
  const clean = decodeURIComponent(urlPath.split('?')[0].split('#')[0]);
  const safePath = path.normalize(clean).replace(/^(\.\.[/\\])+/, '');
  const candidates = [
    path.join(siteRoot, safePath),
    path.join(siteRoot, safePath, 'index.html'),
    path.join(siteRoot, `${safePath}.html`),
  ];
  for (const cand of candidates) {
    if (cand.startsWith(siteRoot) && fs.existsSync(cand) && fs.statSync(cand).isFile()) {
      return cand;
    }
  }
  return null;
}

const server = http.createServer((req, res) => {
  const filePath = resolveFile(req.url || '/');
  if (!filePath) {
    const notFound = path.join(siteRoot, '404.html');
    res.writeHead(404, { 'Content-Type': 'text/html; charset=utf-8' });
    res.end(fs.existsSync(notFound) ? fs.readFileSync(notFound) : 'Not found');
    return;
  }
  const ext = path.extname(filePath).toLowerCase();
  res.writeHead(200, { 'Content-Type': MIME[ext] || 'application/octet-stream' });
  fs.createReadStream(filePath).pipe(res);
});

const failures = [];
let checks = 0;

function pass(msg) {
  checks++;
  console.log(`PASS  ${msg}`);
}

function fail(msg) {
  checks++;
  failures.push(msg);
  console.error(`FAIL  ${msg}`);
}

await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve));
const { port } = server.address();
const baseUrl = `http://127.0.0.1:${port}`;

const ROUTES = [
  '/', '/features', '/demo', '/install', '/about', '/claude-code-memory', '/parallel-claude-code-agents',
  '/claude-and-gemini-together', '/youros-vs-claude-code', '/privacy', '/support',
];
const VIEWPORTS = [
  { name: 'desktop', width: 1440, height: 900 },
  { name: 'tablet', width: 768, height: 1024 },
  { name: 'mobile-portrait', width: 390, height: 844 },
  { name: 'mobile-landscape', width: 844, height: 390 },
];

const browser = await chromium.launch();
try {
  // 1. Check all routes across all viewports
  for (const vp of VIEWPORTS) {
    const ctx = await browser.newContext({ viewport: { width: vp.width, height: vp.height } });
    const page = await ctx.newPage();

    for (const route of ROUTES) {
      const consoleErrors = [];
      const failedReqs = [];
      const onConsole = (msg) => {
        if (msg.type() === 'error') consoleErrors.push(msg.text());
      };
      const onPageError = (err) => consoleErrors.push(String(err));
      const onResponse = (resp) => {
        if (resp.status() >= 400) failedReqs.push(`${resp.status()} ${resp.url()}`);
      };
      page.on('console', onConsole);
      page.on('pageerror', onPageError);
      page.on('response', onResponse);

      const resp = await page.goto(`${baseUrl}${route}`, { waitUntil: 'networkidle' });
      if (!resp || resp.status() !== 200) {
        fail(`[${vp.name}] ${route} returned HTTP ${resp ? resp.status() : 'none'}`);
      } else {
        pass(`[${vp.name}] ${route} HTTP 200`);
      }

      // Check zero horizontal overflow
      const overflow = await page.evaluate(() => ({
        scrollWidth: document.documentElement.scrollWidth,
        innerWidth: window.innerWidth,
      }));
      if (overflow.scrollWidth > overflow.innerWidth + 1) {
        fail(`[${vp.name}] ${route} horizontal overflow: scrollWidth=${overflow.scrollWidth} > innerWidth=${overflow.innerWidth}`);
      } else {
        pass(`[${vp.name}] ${route} no horizontal overflow (${overflow.scrollWidth}/${overflow.innerWidth})`);
      }

      // The page hides sideways overflow, so a clipped headline would pass the
      // check above. Measure the words themselves.
      const clipped = await page.evaluate(() => {
        const range = document.createRange();
        range.selectNodeContents(document.querySelector('h1'));
        return Array.from(range.getClientRects()).some((r) => r.left < 0 || r.right > window.innerWidth);
      });
      if (clipped) fail(`[${vp.name}] ${route} headline runs off the screen`);

      // Check visible images loaded
      const brokenImgs = await page.evaluate(() => {
        return Array.from(document.querySelectorAll('img'))
          .filter((img) => img.offsetParent !== null)
          .filter((img) => !img.complete || img.naturalWidth === 0)
          .map((img) => img.getAttribute('src'));
      });
      if (brokenImgs.length > 0) {
        fail(`[${vp.name}] ${route} broken images: ${brokenImgs.join(', ')}`);
      }

      if (consoleErrors.length > 0) {
        fail(`[${vp.name}] ${route} console errors: ${consoleErrors.join('; ')}`);
      }
      if (failedReqs.length > 0) {
        fail(`[${vp.name}] ${route} failed requests: ${failedReqs.join('; ')}`);
      }

      // Capture visual verification screenshots if requested
      if (screenshotsDir && (vp.name === 'desktop' || vp.name === 'mobile-portrait' || (vp.name === 'mobile-landscape' && route === '/'))) {
        const slug = route === '/' ? 'home' : route.replace(/^\//, '');
        await page.screenshot({
          path: path.join(screenshotsDir, `${slug}-${vp.name}.png`),
          fullPage: route === '/' || route === '/features' || vp.name === 'desktop',
        });
      }

      page.off('console', onConsole);
      page.off('pageerror', onPageError);
      page.off('response', onResponse);
    }

    // The Windows install steps sit in a hidden tab, so the pass above never
    // lays them out.
    await page.goto(`${baseUrl}/install`, { waitUntil: 'networkidle' });
    await page.locator('#tab-windows').click();
    const windowsPanel = await page.evaluate(() => {
      const panel = document.getElementById('panel-windows');
      // Code blocks scroll inside themselves, so only the boxes are measured.
      const boxes = [panel, ...panel.querySelectorAll('h3, p, ul, .code-block')];
      return {
        visible: !panel.hidden && panel.offsetHeight > 0,
        offScreen: boxes.some((el) => {
          const r = el.getBoundingClientRect();
          return r.left < -1 || r.right > window.innerWidth + 1;
        }),
        scrollWidth: document.documentElement.scrollWidth,
        innerWidth: window.innerWidth,
      };
    });
    if (windowsPanel.visible && !windowsPanel.offScreen && windowsPanel.scrollWidth <= windowsPanel.innerWidth + 1) {
      pass(`[${vp.name}] /install Windows tab shows with no horizontal overflow`);
    } else {
      fail(`[${vp.name}] /install Windows tab problem: ${JSON.stringify(windowsPanel)}`);
    }
    await ctx.close();
  }

  // 2. Metadata, internal links, and interactive checks on desktop
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  const page = await ctx.newPage();

  for (const route of ROUTES) {
    await page.goto(`${baseUrl}${route}`, { waitUntil: 'networkidle' });
    const meta = await page.evaluate(() => ({
      title: document.title.trim(),
      canonical: document.querySelector('link[rel="canonical"]')?.getAttribute('href') || '',
      ogImage: document.querySelector('meta[property="og:image"]')?.getAttribute('content') || '',
      desc: document.querySelector('meta[name="description"]')?.getAttribute('content') || '',
      internalHrefs: Array.from(document.querySelectorAll('a[href^="/"]')).map((a) => a.getAttribute('href')),
    }));

    if (!meta.title || meta.canonical !== `https://getyouros.com${route}` || meta.ogImage !== 'https://getyouros.com/assets/share-card-v2.png' || !meta.desc) {
      fail(`Metadata incomplete on ${route}: ${JSON.stringify(meta)}`);
    } else {
      pass(`Metadata valid on ${route}`);
    }

    for (const href of new Set(meta.internalHrefs)) {
      const cleanHref = href.split('#')[0] || '/';
      const checkRes = await page.request.get(`${baseUrl}${cleanHref}`);
      if (checkRes.status() !== 200) {
        fail(`Broken internal link on ${route}: ${href} -> HTTP ${checkRes.status()}`);
      }
    }
  }

  // Search and AI-search files. Pages must be flat files (install.html, not
  // install/index.html): Cloudflare redirects /install to /install/ for a
  // folder, which contradicts the canonical address and the sitemap.
  for (const route of ROUTES.filter((r) => r !== '/')) {
    if (fs.existsSync(path.join(siteRoot, `${route.slice(1)}.html`))) pass(`${route} is a flat file`);
    else fail(`${route} must be ${route.slice(1)}.html so its address does not redirect`);
  }
  const readSite = (name) => fs.readFileSync(path.join(siteRoot, name), 'utf8');
  const listed = [...readSite('sitemap.xml').matchAll(/<loc>https:\/\/getyouros\.com([^<]*)<\/loc>/g)].map((m) => m[1]);
  if ([...listed].sort().join() === [...ROUTES].sort().join()) pass('Sitemap lists every page');
  else fail(`Sitemap does not match the pages: ${listed.join(', ')}`);
  const llms = readSite('llms.txt');
  const missingFromLlms = ROUTES.filter((r) => !llms.includes(`https://getyouros.com${r}\n`));
  if (missingFromLlms.length === 0) pass('AI fact sheet links every page');
  else fail(`AI fact sheet is missing: ${missingFromLlms.join(', ')}`);
  for (const route of ROUTES) {
    await page.goto(`${baseUrl}${route}`, { waitUntil: 'domcontentloaded' });
    const seo = await page.evaluate(() => ({
      title: document.title.length,
      desc: (document.querySelector('meta[name="description"]')?.getAttribute('content') || '').length,
      h1: document.querySelectorAll('h1').length,
      blocks: Array.from(document.querySelectorAll('script[type="application/ld+json"]')).map((b) => b.textContent || ''),
      faq: Array.from(document.querySelectorAll('main h3')).map((h) => h.textContent),
    }));
    try {
      const types = seo.blocks.map((b) => JSON.parse(b));
      const faqs = types.filter((t) => t['@type'] === 'FAQPage').flatMap((t) => t.mainEntity.map((q) => q.name));
      const hidden = faqs.filter((q) => !seo.faq.includes(q));
      if (types.length && seo.h1 === 1 && seo.title <= 70 && seo.desc >= 50 && seo.desc <= 175 && !hidden.length) pass(`Search data valid on ${route}`);
      else fail(`Search data problem on ${route}: title ${seo.title}, description ${seo.desc}, h1 ${seo.h1}, blocks ${types.length}, questions not on page ${hidden.length}`);
    } catch (err) {
      fail(`Structured data on ${route} is not valid JSON: ${err}`);
    }
  }

  // Interactive check on Home: Copy button + JSON-LD
  await page.goto(`${baseUrl}/`, { waitUntil: 'networkidle' });
  const jsonLdOk = await page.evaluate(() => {
    const el = document.querySelector('script[type="application/ld+json"]');
    if (!el) return false;
    const data = JSON.parse(el.textContent || '{}');
    return data['@type'] === 'SoftwareApplication' && data.url === 'https://getyouros.com/';
  });
  if (jsonLdOk) pass('Valid SoftwareApplication JSON-LD on /');
  else fail('Missing or invalid SoftwareApplication JSON-LD on /');

  // Test copy button on / (wait briefly for async clipboard promise or fallback)
  const copyBtn = page.locator('[data-copy-target]').first();
  await copyBtn.click();
  try {
    await page.waitForFunction(
      () => document.querySelector('[data-copy-target]')?.textContent?.trim() === 'Copied',
      null,
      { timeout: 1500 },
    );
    pass('Quick-install Copy button updates to Copied');
  } catch {
    const copiedText = (await copyBtn.textContent())?.trim();
    fail(`Quick-install Copy button expected "Copied", got "${copiedText}"`);
  }

  // Test homepage quick-start OS switcher (macOS/Linux <-> Windows PowerShell)
  const winOsBtn = page.locator('[data-os-switch] [data-os-btn="windows"]');
  await winOsBtn.click();
  const winCmdVisible = await page.locator('#hero-install-win-cmd').isVisible();
  const winCmdText = (await page.locator('#hero-install-win-cmd').textContent()) || '';
  if (winCmdVisible && winCmdText.includes('install.ps1')) {
    pass('Homepage quick-start switches to Windows PowerShell command');
  } else {
    fail('Homepage quick-start Windows switcher failed');
  }
  await page.locator('[data-os-switch] [data-os-btn="unix"]').click();

  // Desktop / shows a single still desktop preview (no repeated .showcase gallery, mobile preview hidden)
  const repeatedScreens = await page.locator('.showcase').count();
  const mobilePreviewHidden = !(await page.locator('.preview-mobile-only').isVisible());
  const desktopPreviewCount = await page.locator('.desktop-preview-shot').count();
  const desktopPreviewVisible = desktopPreviewCount === 1 && await page.locator('.desktop-preview-shot').first().isVisible();
  const desktopPreviewImgLoaded = desktopPreviewVisible && await page.locator('.desktop-preview-shot img').first().evaluate(async (img) => {
    if (!img.complete) {
      await new Promise((resolve) => {
        img.addEventListener('load', resolve, { once: true });
        img.addEventListener('error', resolve, { once: true });
      });
    }
    return img.complete && img.naturalWidth > 0;
  });
  if (repeatedScreens === 0 && mobilePreviewHidden && desktopPreviewVisible && desktopPreviewImgLoaded) {
    pass('Desktop / shows a single loaded desktop preview and leaves the gallery to /demo');
  } else {
    fail(`Desktop / preview check failed (showcase=${repeatedScreens}, mobileHidden=${mobilePreviewHidden}, desktopCount=${desktopPreviewCount}, desktopVisible=${desktopPreviewVisible}, imgLoaded=${desktopPreviewImgLoaded})`);
  }

  // Test Light/Dark theme toggle & reload persistence on desktop /
  const desktopThemeBtn = page.locator('.nav-desktop [data-theme-toggle]');
  const themeBefore = await page.evaluate(() => document.documentElement.getAttribute('data-theme') || 'dark');
  await desktopThemeBtn.click();
  const themeAfter = await page.evaluate(() => document.documentElement.getAttribute('data-theme'));
  if (themeAfter && themeAfter !== themeBefore) {
    pass(`Desktop theme toggle switched ${themeBefore} -> ${themeAfter}`);
  } else {
    fail(`Desktop theme toggle failed (${themeBefore} -> ${themeAfter})`);
  }
  await page.reload({ waitUntil: 'networkidle' });
  const themePersisted = await page.evaluate(() => document.documentElement.getAttribute('data-theme'));
  if (themePersisted === themeAfter) {
    pass(`Theme preference (${themePersisted}) persists across reload`);
  } else {
    fail(`Theme preference did not persist (${themeAfter} -> ${themePersisted})`);
  }
  if (screenshotsDir) {
    await page.screenshot({ path: path.join(screenshotsDir, 'home-desktop-light.png'), fullPage: true });
    await page.goto(`${baseUrl}/features`, { waitUntil: 'networkidle' });
    await page.screenshot({ path: path.join(screenshotsDir, 'features-desktop-light.png'), fullPage: true });
    await page.goto(`${baseUrl}/demo`, { waitUntil: 'networkidle' });
    await page.screenshot({ path: path.join(screenshotsDir, 'demo-desktop-light.png'), fullPage: true });
    await page.goto(`${baseUrl}/privacy`, { waitUntil: 'networkidle' });
    await page.screenshot({ path: path.join(screenshotsDir, 'privacy-desktop-light.png'), fullPage: false });
  }
  await page.goto(`${baseUrl}/demo`, { waitUntil: 'networkidle' });
  const screenTabs = page.locator('[data-tabs] [role="tab"]');
  const tabCount = await screenTabs.count();
  if (tabCount < 4) {
    fail(`Expected 4 preview tabs on /demo, found ${tabCount}`);
  } else {
    let tabsOk = true;
    for (let i = 0; i < tabCount; i++) {
      await screenTabs.nth(i).click();
      const panelId = await screenTabs.nth(i).getAttribute('aria-controls');
      const panelVisible = await page.locator(`#${panelId}`).isVisible();
      const imgLoaded = await page.locator(`#${panelId} img`).evaluate(async (img) => {
        if (!img.complete) {
          await new Promise((resolve) => {
            img.addEventListener('load', resolve, { once: true });
            img.addEventListener('error', resolve, { once: true });
          });
        }
        return img.complete && img.naturalWidth > 0;
      });
      if (!panelVisible || !imgLoaded) {
        tabsOk = false;
        fail(`Tab ${i} (${panelId}) failed to show loaded screenshot`);
      }
    }
    if (tabsOk) pass(`All ${tabCount} screenshot tabs on /demo switch and load images cleanly`);
  }
  await page.locator('.nav-desktop [data-theme-toggle]').click();

  // Test interactive 5-tab iPhone Companion demo on /demo
  const demoErrors = [];
  const onDemoConsole = (msg) => {
    if (msg.type() === 'error') demoErrors.push(msg.text());
  };
  const onDemoPageError = (err) => demoErrors.push(String(err));
  page.on('console', onDemoConsole);
  page.on('pageerror', onDemoPageError);

  const phoneDemo = page.locator('[data-phone-demo]');
  if (await phoneDemo.isVisible()) {
    // 1. Chat tab: switch model, quick prompt, approve tool card + toast, reset
    await phoneDemo.locator('[data-phone-model="codex"]').click();
    const activeModel = (await phoneDemo.locator('[data-phone-active-model]').textContent())?.trim();
    if (activeModel === 'Codex') pass('iPhone demo Chat switches active model to Codex');
    else fail(`iPhone demo Chat expected active model Codex, got "${activeModel}"`);

    const beforeMsgs = await phoneDemo.locator('[data-phone-chat-log] .phone-bubble').count();
    await phoneDemo.locator('[data-phone-prompt="status"]').click();
    const afterMsgs = await phoneDemo.locator('[data-phone-chat-log] .phone-bubble').count();
    if (afterMsgs >= beforeMsgs + 2) pass('iPhone demo Chat quick prompt appends reply');
    else fail(`iPhone demo Chat quick prompt did not append reply (${beforeMsgs} -> ${afterMsgs})`);

    const approveCount = await phoneDemo.locator('[data-phone-approve]').count();
    const reviewBadgeBefore = (await phoneDemo.locator('[data-phone-review-badge]').textContent())?.trim() || '';
    await phoneDemo.locator('[data-phone-approve]').click();
    const approvalText = (await phoneDemo.locator('[data-phone-approval-status]').textContent())?.trim() || '';
    const toastVisible = await phoneDemo.locator('[data-phone-toast]').isVisible();
    if (approveCount === 1 && approvalText.includes('Approved') && toastVisible) {
      pass('iPhone demo Chat Tool Approval updates card and shows push toast');
    } else {
      fail(`iPhone demo Chat approval failed (approveCount=${approveCount}, status="${approvalText}", toast=${toastVisible})`);
    }

    // 2. Agents tab: read-only review status updated by Chat commit approval + diff toggle (no phone Confirm/Merge)
    await phoneDemo.locator('[data-phone-tab="agents"]').click();
    const agentsVisible = await phoneDemo.locator('[data-phone-panel="agents"]').isVisible();
    const reviewBadgeAfter = (await phoneDemo.locator('[data-phone-review-badge]').textContent())?.trim() || '';
    const reviewUpdated = reviewBadgeAfter.length > 0 && reviewBadgeAfter !== reviewBadgeBefore;
    const confirmCount = await phoneDemo.locator('[data-phone-confirm-check]').count();
    const mergeCount = await phoneDemo.locator('[data-phone-merge]').count();
    const agentsText = (await phoneDemo.locator('[data-phone-panel="agents"]').textContent()) || '';
    const hasReadOnlyNotice = /final review decisions stay on your computer/i.test(agentsText);
    await phoneDemo.locator('[data-phone-diff-toggle]').click();
    const diffVisible = await phoneDemo.locator('[data-phone-diff-view]').isVisible();
    if (agentsVisible && reviewUpdated && confirmCount === 0 && mergeCount === 0 && hasReadOnlyNotice && diffVisible) {
      pass('iPhone demo Agents tab reflects Chat approval, stays read-only, and toggles diff cleanly');
    } else {
      fail(`iPhone demo Agents check failed (agents=${agentsVisible}, badgeBefore="${reviewBadgeBefore}", badgeAfter="${reviewBadgeAfter}", confirmCount=${confirmCount}, mergeCount=${mergeCount}, readOnlyNotice=${hasReadOnlyNotice}, diff=${diffVisible})`);
    }

    // 3. Tasks tab: toggle checkbox + add sample task
    await phoneDemo.locator('[data-phone-tab="tasks"]').click();
    const counterBefore = (await phoneDemo.locator('[data-phone-task-counter]').textContent())?.trim() || '';
    await phoneDemo.locator('[data-phone-task-item]').first().click();
    const counterToggled = (await phoneDemo.locator('[data-phone-task-counter]').textContent())?.trim() || '';
    const countBeforeAdd = await phoneDemo.locator('[data-phone-task-item]').count();
    await phoneDemo.locator('[data-phone-add-task]').click();
    const countAfterAdd = await phoneDemo.locator('[data-phone-task-item]').count();
    if (counterBefore !== counterToggled && countAfterAdd === countBeforeAdd + 1) {
      pass('iPhone demo Tasks tab toggles checkboxes and adds sample tasks');
    } else {
      fail(`iPhone demo Tasks check failed (counter "${counterBefore}" -> "${counterToggled}", items ${countBeforeAdd} -> ${countAfterAdd})`);
    }

    // 4. Settings tab: push toggle
    await phoneDemo.locator('[data-phone-tab="settings"]').click();
    const pushSwitch = phoneDemo.locator('[data-phone-push-toggle]');
    const pushBefore = await pushSwitch.getAttribute('aria-checked');
    await pushSwitch.click();
    const pushAfter = await pushSwitch.getAttribute('aria-checked');
    if (pushBefore === 'true' && pushAfter === 'false') {
      pass('iPhone demo Settings tab toggles Apple Push Notifications');
    } else {
      fail(`iPhone demo Settings push toggle failed (${pushBefore} -> ${pushAfter})`);
    }

    // 5. More tab: tile preview
    await phoneDemo.locator('[data-phone-tab="more"]').click();
    await phoneDemo.locator('[data-phone-more-tile="usage"]').click();
    const previewText = (await phoneDemo.locator('[data-phone-more-preview]').textContent()) || '';
    if (previewText.includes('Usage')) {
      pass('iPhone demo More tab updates preview tile cleanly');
    } else {
      fail(`iPhone demo More tab preview failed: "${previewText}"`);
    }

    // Switch back to Chat tab and reset demo state
    await phoneDemo.locator('[data-phone-tab="chat"]').click();
    await phoneDemo.locator('[data-phone-reset]').click();
  } else {
    fail('Interactive iPhone Companion demo [data-phone-demo] is missing on /demo');
  }

  if (demoErrors.length === 0) pass('iPhone demo interaction produced zero console errors');
  else fail(`iPhone demo console errors: ${demoErrors.join('; ')}`);

  page.off('console', onDemoConsole);
  page.off('pageerror', onDemoPageError);

  // Verify product preview starts above the fold on laptop desktop (1366x768)
  const prevVp = page.viewportSize();
  await page.setViewportSize({ width: 1366, height: 768 });
  await page.goto(`${baseUrl}/`, { waitUntil: 'networkidle' });
  const heroShotBox = await page.locator('.desktop-preview-shot img.shot-dark, .desktop-preview-shot img.shot-light').evaluateAll((imgs) => {
    const visible = imgs.find((i) => i.offsetParent !== null);
    if (!visible) return null;
    const r = visible.getBoundingClientRect();
    return { top: r.top, bottom: r.bottom, height: r.height };
  });
  if (heroShotBox && heroShotBox.top >= 0 && Math.min(heroShotBox.bottom, 768) - heroShotBox.top >= 250) {
    pass(`Desktop 1366x768 shows product workspace above the fold (top=${Math.round(heroShotBox.top)}px)`);
  } else {
    fail(`Desktop 1366x768 product workspace not sufficiently above the fold: ${JSON.stringify(heroShotBox)}`);
  }
  if (prevVp) await page.setViewportSize(prevVp);

  // Subpage titles stay centered; desktop homepage uses left-aligned split hero.
  const badAlign = [];
  for (const route of ROUTES) {
    await page.goto(`${baseUrl}${route}`, { waitUntil: 'domcontentloaded' });
    const align = await page.locator('main h1').evaluate((el) => getComputedStyle(el).textAlign);
    const expected = route === '/' ? 'left' : 'center';
    if (align !== expected) badAlign.push(`${route} (${align}, expected ${expected})`);
  }
  if (badAlign.length === 0) pass('Page title alignment matches design rules on every page');
  else fail(`Page title alignment mismatch: ${badAlign.join(', ')}`);

  // Common questions start closed, and one button opens and closes them all
  for (const route of ['/support', '/about']) {
    await page.goto(`${baseUrl}${route}`, { waitUntil: 'networkidle' });
    const total = await page.locator('[data-faq] details').count();
    const openCount = () => page.locator('[data-faq] details[open]').count();
    const toggle = page.locator('[data-faq-toggle]');
    const start = await openCount();
    await page.locator('[data-faq] summary').first().click();
    const one = await openCount();
    await toggle.click();
    const all = await openCount();
    const label = await toggle.textContent();
    await toggle.click();
    const end = await openCount();
    if (total > 0 && start === 0 && one === 1 && all === total && label === 'Collapse all' && end === 0) {
      pass(`Common questions open and close on ${route}`);
    } else {
      fail(`Common questions on ${route}: total ${total}, start ${start}, one ${one}, all ${all}, label ${label}, end ${end}`);
    }
  }

  await page.goto(`${baseUrl}/install`, { waitUntil: 'networkidle' });
  const install = page.locator('#install-cmd');
  if (await install.isVisible() && (await install.textContent()).includes('./install.sh')) {
    pass('Shared install command is visible');
  } else {
    fail('Shared install command is missing');
  }
  const linux = page.locator('#requirements summary', { hasText: 'Linux package commands' });
  if (await linux.isVisible()) {
    await linux.click();
    for (const distro of ['apt', 'dnf', 'pacman']) {
      if (await page.locator(`#linux-${distro}-cmd`).isVisible()) {
        pass(`Linux instructions reveal ${distro} commands`);
      } else {
        fail(`Missing ${distro} package commands`);
      }
    }
  } else {
    fail('Linux package instructions are missing');
  }

  // 404 check
  const res404 = await page.goto(`${baseUrl}/does-not-exist`, { waitUntil: 'networkidle' });
  if (res404 && res404.status() === 404 && (await page.locator('h1').textContent())?.trim()) {
    pass('404 page renders with HTTP 404 status');
  } else {
    fail('404 page did not render properly');
  }

  await ctx.close();

  // 3. Mobile menu toggle, mobile interactive iPhone demo swap, and mobile Light Mode on 390x844
  const mCtx = await browser.newContext({ viewport: { width: 390, height: 844 } });
  const mPage = await mCtx.newPage();
  await mPage.goto(`${baseUrl}/`, { waitUntil: 'networkidle' });
  const mobilePhoneVisible = await mPage.locator('.preview-mobile-only [data-phone-demo]').isVisible();
  if (mobilePhoneVisible) {
    pass('Mobile 390x844 / shows the live interactive iPhone demo');
  } else {
    fail(`Mobile / preview swap failed (mobilePhone=${mobilePhoneVisible})`);
  }
  const mThemeToggle = mPage.locator('.theme-toggle-mobile[data-theme-toggle]');
  const mThemeBefore = await mPage.evaluate(() => document.documentElement.getAttribute('data-theme') || 'dark');
  await mThemeToggle.click();
  const mThemeAfter = await mPage.evaluate(() => document.documentElement.getAttribute('data-theme'));
  if (mThemeAfter && mThemeAfter !== mThemeBefore) {
    pass(`Mobile 390x844 theme toggle switched ${mThemeBefore} -> ${mThemeAfter}`);
  } else {
    fail(`Mobile theme toggle failed (${mThemeBefore} -> ${mThemeAfter})`);
  }
  if (screenshotsDir) {
    await mPage.screenshot({ path: path.join(screenshotsDir, `home-mobile-${mThemeAfter}.png`), fullPage: true });
    await mPage.goto(`${baseUrl}/demo`, { waitUntil: 'networkidle' });
    await mPage.screenshot({ path: path.join(screenshotsDir, `demo-mobile-${mThemeAfter}.png`), fullPage: true });
    await mPage.goto(`${baseUrl}/`, { waitUntil: 'networkidle' });
  }
  const toggle = mPage.locator('[data-menu-toggle]');
  await toggle.click();
  const expanded = await toggle.getAttribute('aria-expanded');
  const navVisible = await mPage.locator('[data-mobile-nav]').isVisible();
  if (expanded === 'true' && navVisible) pass('Mobile navigation menu toggles open on 390x844');
  else fail('Mobile navigation menu failed to open on 390x844');
  await mCtx.close();
} finally {
  await browser.close();
  server.close();
}

console.log(`\nSummary: ${checks - failures.length}/${checks} checks passed.`);
if (failures.length > 0) {
  console.error('\nFailures:');
  for (const f of failures) console.error(` - ${f}`);
  process.exit(1);
}
