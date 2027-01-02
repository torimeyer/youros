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
  '.woff2': 'font/woff2',
  '.mp4': 'video/mp4',
  '.xml': 'application/xml; charset=utf-8',
  '.txt': 'text/plain; charset=utf-8',
  '.json': 'application/json; charset=utf-8',
};

// Parse marketing/getyouros/_headers so local checks enforce real production CSP and security headers.
function parseHeadersFile() {
  const raw = fs.readFileSync(path.join(siteRoot, '_headers'), 'utf8');
  const rules = [];
  let current = null;
  for (const line of raw.split(/\r?\n/)) {
    if (!line.trim() || line.trim().startsWith('#')) continue;
    if (!/^\s/.test(line)) {
      current = { pattern: line.trim(), headers: {} };
      rules.push(current);
    } else if (current) {
      const idx = line.indexOf(':');
      if (idx !== -1) {
        const key = line.slice(0, idx).trim();
        const val = line.slice(idx + 1).trim();
        current.headers[key] = val;
      }
    }
  }
  return rules;
}

const headerRules = parseHeadersFile();

function buildHeaders(urlPath, contentType) {
  const clean = decodeURIComponent(urlPath.split('?')[0].split('#')[0]);
  const out = { 'Content-Type': contentType };
  for (const rule of headerRules) {
    const matches = rule.pattern === '/*'
      || rule.pattern === clean
      || (rule.pattern.endsWith('/*') && clean.startsWith(rule.pattern.slice(0, -1)));
    if (matches) {
      Object.assign(out, rule.headers);
    }
  }
  return out;
}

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
  const urlPath = req.url || '/';
  const filePath = resolveFile(urlPath);
  if (!filePath) {
    const notFound = path.join(siteRoot, '404.html');
    res.writeHead(404, buildHeaders(urlPath, 'text/html; charset=utf-8'));
    res.end(fs.existsSync(notFound) ? fs.readFileSync(notFound) : 'Not found');
    return;
  }
  const ext = path.extname(filePath).toLowerCase();
  res.writeHead(200, buildHeaders(urlPath, MIME[ext] || 'application/octet-stream'));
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
  '/', '/features', '/demo', '/guides', '/install', '/about', '/claude-code-memory', '/parallel-claude-code-agents',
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

      // Check visible images loaded (scroll lazy-loaded images into view first so real broken assets are caught)
      const brokenImgs = await page.evaluate(async () => {
        const visibleImgs = Array.from(document.querySelectorAll('img')).filter((img) => img.offsetParent !== null);
        for (const img of visibleImgs) {
          if (!img.complete) {
            img.scrollIntoView({ behavior: 'instant', block: 'center' });
            await new Promise((resolve) => {
              if (img.complete) return resolve();
              img.addEventListener('load', resolve, { once: true });
              img.addEventListener('error', resolve, { once: true });
              setTimeout(resolve, 2500);
            });
          }
        }
        window.scrollTo(0, 0);
        return visibleImgs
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

  const cssVersions = new Set();
  const jsVersions = new Set();
  for (const route of ROUTES) {
    await page.goto(`${baseUrl}${route}`, { waitUntil: 'networkidle' });
    const meta = await page.evaluate(() => ({
      title: document.title.trim(),
      canonical: document.querySelector('link[rel="canonical"]')?.getAttribute('href') || '',
      ogImage: document.querySelector('meta[property="og:image"]')?.getAttribute('content') || '',
      twitterImage: document.querySelector('meta[name="twitter:image"]')?.getAttribute('content') || '',
      favicon: document.querySelector('link[rel="icon"]')?.getAttribute('href') || '',
      appleTouchIcon: document.querySelector('link[rel="apple-touch-icon"]')?.getAttribute('href') || '',
      cssHref: document.querySelector('link[rel="stylesheet"][href^="/styles.css"]')?.getAttribute('href') || '',
      jsSrc: document.querySelector('script[src^="/site.js"]')?.getAttribute('src') || '',
      themeInitSrc: document.querySelector('script[src^="/theme-init.js"]')?.getAttribute('src') || '',
      desc: document.querySelector('meta[name="description"]')?.getAttribute('content') || '',
      internalHrefs: Array.from(document.querySelectorAll('a[href^="/"]')).map((a) => a.getAttribute('href')),
    }));

    cssVersions.add(meta.cssHref);
    jsVersions.add(meta.jsSrc);

    if (
      !meta.title
      || meta.canonical !== `https://getyouros.com${route}`
      || meta.ogImage !== 'https://getyouros.com/assets/share-card-v3.png'
      || meta.twitterImage !== 'https://getyouros.com/assets/share-card-v3.png'
      || meta.favicon !== '/favicon.svg?v=2'
      || meta.appleTouchIcon !== '/assets/apple-touch-icon.png'
      || !meta.themeInitSrc
      || !meta.desc
    ) {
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
  if (cssVersions.size === 1 && jsVersions.size === 1) {
    pass(`Uniform CSS/JS cache versions across all routes (${[...cssVersions][0]}, ${[...jsVersions][0]})`);
  } else {
    fail(`Mismatched CSS/JS cache versions across pages: css=${[...cssVersions].join(',')} js=${[...jsVersions].join(',')}`);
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
  const copyBtn = page.locator('.quick-install [data-copy-target]').first();
  await copyBtn.click();
  try {
    await page.waitForFunction(
      () => document.querySelector('.quick-install [data-copy-target]')?.textContent?.trim() === 'Copied',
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
  await page.evaluate(() => window.scrollTo(0, 0));
  await page.waitForTimeout(100);
  const repeatedScreens = await page.locator('.showcase').count();
  const mobilePreviewHidden = !(await page.locator('.preview-mobile-only').isVisible());
  const desktopPreviewCount = await page.locator('.desktop-preview-shot').count();
  const desktopPreviewVisible = desktopPreviewCount === 1 && await page.locator('.desktop-preview-shot').first().isVisible();
  const desktopPreviewImgLoaded = desktopPreviewVisible && await page.locator('.desktop-preview-shot').first().evaluate(async (wrap) => {
    const imgs = Array.from(wrap.querySelectorAll('img')).filter((el) => {
      const pic = el.closest('picture');
      return getComputedStyle(el).display !== 'none' && (!pic || getComputedStyle(pic).display !== 'none');
    });
    const img = imgs[0];
    if (!img) return false;
    if (!img.complete) {
      await Promise.race([
        new Promise((resolve) => {
          img.addEventListener('load', resolve, { once: true });
          img.addEventListener('error', resolve, { once: true });
        }),
        new Promise((resolve) => setTimeout(resolve, 3000)),
      ]);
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
  const defaultDemoTab = await page.locator('#demo-tab-home').getAttribute('aria-selected');
  const jumpBarCount = await page.locator('.demo-jump-bar a').count();
  if (defaultDemoTab === 'true' && jumpBarCount === 4) {
    pass('/demo shows 4 top jump entry pills and defaults gallery to Chat & Workspace');
  } else {
    fail(`/demo entry check failed (defaultTab=${defaultDemoTab}, jumpLinks=${jumpBarCount})`);
  }

  // Verify Phase 2 Interactive 6-step Guided Desktop Simulation on /demo
  const desktopSim = page.locator('[data-desktop-sim]');
  if (await desktopSim.isVisible()) {
    await desktopSim.locator('[data-sim-step="4"]').click();
    const step5Visible = await desktopSim.locator('[data-sim-panel="4"]').isVisible();
    await desktopSim.locator('[data-sim-approve]').click();
    const simBadgeText = (await desktopSim.locator('[data-sim-review-badge]').textContent())?.trim() || '';
    await desktopSim.locator('[data-sim-next]').click();
    const step6Visible = await desktopSim.locator('[data-sim-panel="5"]').isVisible();
    const pineLinkVisible = await desktopSim.locator('[data-sim-panel="5"] a[href="/pine-and-peak"]').isVisible();
    await desktopSim.locator('[data-sim-reset]').click();
    const step1Restored = await desktopSim.locator('[data-sim-panel="0"]').isVisible();
    const simBadgeReset = (await desktopSim.locator('[data-sim-review-badge]').textContent())?.trim() || '';
    if (
      step5Visible
      && /Merged/i.test(simBadgeText)
      && step6Visible
      && pineLinkVisible
      && step1Restored
      && /Review required/i.test(simBadgeReset)
    ) {
      pass('/demo 6-step Guided Desktop Simulation steps, approves diff, links Pine & Peak, and resets cleanly');
    } else {
      fail(`/demo Guided Desktop Simulation failed (step5=${step5Visible}, badge="${simBadgeText}", step6=${step6Visible}, link=${pineLinkVisible}, reset=${step1Restored}, badgeReset="${simBadgeReset}")`);
    }
  } else {
    fail('Missing [data-desktop-sim] on /demo');
  }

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
      const imgLoaded = await page.locator(`#${panelId} img`).evaluateAll(async (imgs) => {
        const visible = imgs.find((im) => im.offsetParent !== null) || imgs[0];
        if (!visible) return false;
        visible.scrollIntoView({ behavior: 'instant', block: 'center' });
        if (!visible.complete) {
          await new Promise((resolve) => {
            visible.addEventListener('load', resolve, { once: true });
            visible.addEventListener('error', resolve, { once: true });
            setTimeout(resolve, 2500);
          });
        }
        return visible.complete && visible.naturalWidth > 0;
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

    // 5. More tab: verify Dashboard reflects approved commit + task count, Plans tile shows "Plans" (not "Specs"), and Usage works
    await phoneDemo.locator('[data-phone-tab="more"]').click();
    await phoneDemo.locator('[data-phone-more-tile="dashboard"]').click();
    const dashApprovedText = (await phoneDemo.locator('[data-phone-more-preview]').textContent()) || '';
    if (/0 waiting approvals/i.test(dashApprovedText) && !/1 commit waiting/i.test(dashApprovedText)) {
      pass('iPhone demo More -> Dashboard reflects live approved commit and updated task count');
    } else {
      fail(`iPhone demo More -> Dashboard stale after approval/task changes: "${dashApprovedText}"`);
    }
    await phoneDemo.locator('[data-phone-more-tile="specs"]').click();
    const plansPreviewText = (await phoneDemo.locator('[data-phone-more-preview]').textContent()) || '';
    if (plansPreviewText.includes('Plans') && !plansPreviewText.includes('Specs')) {
      pass('iPhone demo More -> Plans tile displays Plans (not Specs)');
    } else {
      fail(`iPhone demo More -> Plans tile mismatch: "${plansPreviewText}"`);
    }
    await phoneDemo.locator('[data-phone-more-tile="usage"]').click();
    const previewText = (await phoneDemo.locator('[data-phone-more-preview]').textContent()) || '';
    if (previewText.includes('Usage')) {
      pass('iPhone demo More tab updates preview tile cleanly');
    } else {
      fail(`iPhone demo More tab preview failed: "${previewText}"`);
    }

    // 6. Switch back to Chat tab and verify full 5-tab Reset restores Tasks, Push toggle, Model, and Dashboard
    await phoneDemo.locator('[data-phone-tab="chat"]').click();
    await phoneDemo.locator('[data-phone-reset]').click();
    const modelAfterReset = (await phoneDemo.locator('[data-phone-active-model]').textContent())?.trim();
    const tasksAfterReset = await phoneDemo.locator('[data-phone-task-item]').count();
    const pushAfterReset = await phoneDemo.locator('[data-phone-push-toggle]').getAttribute('aria-checked');
    const dashAfterReset = (await phoneDemo.locator('[data-phone-more-preview]').textContent()) || '';
    if (
      modelAfterReset === 'Claude'
      && tasksAfterReset === countBeforeAdd
      && pushAfterReset === 'true'
      && /1 commit waiting/i.test(dashAfterReset)
    ) {
      pass('iPhone demo Reset restores Chat, Tasks, Settings, and Dashboard to initial defaults');
    } else {
      fail(`iPhone demo Reset incomplete (model=${modelAfterReset}, tasks=${tasksAfterReset}/${countBeforeAdd}, push=${pushAfterReset}, dash="${dashAfterReset}")`);
    }
  } else {
    fail('Interactive iPhone Companion demo [data-phone-demo] is missing on /demo');
  }

  // Verify /pine-and-peak sample booking app renders cabins and interactive calendar under real production CSP
  const pineErrors = [];
  const onPineConsole = (msg) => {
    if (msg.type() === 'error') pineErrors.push(msg.text());
  };
  const onPineError = (err) => pineErrors.push(String(err));
  page.on('console', onPineConsole);
  page.on('pageerror', onPineError);
  const pineRes = await page.goto(`${baseUrl}/pine-and-peak`, { waitUntil: 'networkidle' });
  const pineState = await page.evaluate(() => ({
    robots: document.querySelector('meta[name="robots"]')?.getAttribute('content') || '',
    cabins: document.querySelectorAll('.cabin-card').length,
    days: document.querySelectorAll('#calendar-grid .day-cell').length,
    backHref: document.querySelector('.demo-back-link')?.getAttribute('href') || '',
    inputFontPx: parseFloat(getComputedStyle(document.getElementById('guest-name')).fontSize),
  }));
  if (
    pineRes && pineRes.status() === 200
    && pineErrors.length === 0
    && pineState.robots.includes('noindex')
    && pineState.cabins === 3
    && pineState.days >= 28
    && pineState.backHref === '/demo'
    && pineState.inputFontPx >= 16
  ) {
    pass('Pine & Peak sample app renders 3 cabins and interactive calendar under production CSP with zero errors');
  } else {
    fail(`Pine & Peak check failed: status=${pineRes?.status()}, errors=${pineErrors.join('; ')}, state=${JSON.stringify(pineState)}`);
  }
  page.off('console', onPineConsole);
  page.off('pageerror', onPineError);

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

  // Verify /install 4-platform selector precedence (URL hash > manual > OS/iPadOS detection > Mac fallback) & legacy anchors
  await page.goto(`${baseUrl}/install?os=windows`, { waitUntil: 'networkidle' });
  const winAutoSelected = await page.locator('#tab-windows').getAttribute('aria-selected');
  await page.goto(`${baseUrl}/install?os=windows#iphone`, { waitUntil: 'networkidle' });
  const hashOverridesOs = await page.locator('#tab-iphone').getAttribute('aria-selected');
  await page.goto(`${baseUrl}/install#daily-commands`, { waitUntil: 'networkidle' });
  const dailyDetailsOpen = await page.evaluate(() => Boolean(document.getElementById('daily-commands')?.open));
  await page.goto(`${baseUrl}/install#mac-app`, { waitUntil: 'networkidle' });
  const macAppRevealed = await page.locator('#mac-app').isVisible();
  if (winAutoSelected === 'true' && hashOverridesOs === 'true' && dailyDetailsOpen && macAppRevealed) {
    pass('/install enforces hash > OS detection precedence and reveals legacy #iphone, #mac-app, and #daily-commands deep links');
  } else {
    fail(`/install precedence check failed (winAuto=${winAutoSelected}, hashOverride=${hashOverridesOs}, dailyOpen=${dailyDetailsOpen}, macApp=${macAppRevealed})`);
  }

  // Verify iPadOS desktop-mode safeguard (MacIntel + maxTouchPoints > 1 lands on iPhone & iPad tab, not Mac)
  const ipadCtx = await browser.newContext({
    viewport: { width: 1024, height: 1366 },
    userAgent: 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Safari/605.1.15',
    hasTouch: true,
  });
  await ipadCtx.addInitScript(() => {
    Object.defineProperty(navigator, 'platform', { get: () => 'MacIntel' });
    Object.defineProperty(navigator, 'maxTouchPoints', { get: () => 5 });
  });
  const ipadPage = await ipadCtx.newPage();
  await ipadPage.goto(`${baseUrl}/install`, { waitUntil: 'networkidle' });
  const ipadSelected = await ipadPage.locator('#tab-iphone').getAttribute('aria-selected');
  if (ipadSelected === 'true') {
    pass('/install iPadOS desktop-mode safeguard selects iPhone & iPad tab');
  } else {
    fail(`/install iPadOS safeguard failed (tab-iphone aria-selected=${ipadSelected})`);
  }
  await ipadCtx.close();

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

  // 3. Mobile cold image transfer budget (<= 250 KB, >= 50% cut from 540 KB), menu toggle, mobile demo swap, Light Mode, & comparison filter on 390x844
  const mCtx = await browser.newContext({ viewport: { width: 390, height: 844 } });
  const mPage = await mCtx.newPage();
  let coldMobileImgBytes = 0;
  const onMobileResp = async (resp) => {
    try {
      const ct = resp.headers()['content-type'] || '';
      if (ct.startsWith('image/')) {
        const buf = await resp.body();
        coldMobileImgBytes += buf.length;
      }
    } catch {}
  };
  mPage.on('response', onMobileResp);
  await mPage.goto(`${baseUrl}/`, { waitUntil: 'networkidle' });
  mPage.off('response', onMobileResp);
  const coldMobileImgKB = Math.round(coldMobileImgBytes / 1024);
  if (coldMobileImgKB <= 250) {
    pass(`Mobile 390x844 / cold image transfer is ${coldMobileImgKB} KB (<= 250 KB budget, >= 50% reduction from 540 KB)`);
  } else {
    fail(`Mobile 390x844 / cold image transfer exceeded budget: ${coldMobileImgKB} KB > 250 KB`);
  }
  const mobileCtaBox = await mPage.locator('.hero-mobile-actions').evaluate((el) => {
    if (!el || el.offsetParent === null) return null;
    const r = el.getBoundingClientRect();
    return { top: r.top, bottom: r.bottom, height: r.height };
  });
  if (mobileCtaBox && mobileCtaBox.top >= 0 && mobileCtaBox.bottom <= 844) {
    pass(`Mobile 390x844 / shows install/copy CTA above the fold (bottom=${Math.round(mobileCtaBox.bottom)}px <= 844px)`);
  } else {
    fail(`Mobile 390x844 / install CTA not above the fold: ${JSON.stringify(mobileCtaBox)}`);
  }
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

  // Verify mobile single-competitor filter on /youros-vs-claude-code
  await mPage.goto(`${baseUrl}/youros-vs-claude-code`, { waitUntil: 'networkidle' });
  const codexFilterBtn = mPage.locator('[data-compare-filter] [data-compare-col="col-codex"]');
  if (await codexFilterBtn.isVisible()) {
    await codexFilterBtn.click();
    const filterState = await mPage.evaluate(() => {
      const table = document.querySelector('.compare-table');
      const yourosTh = table?.querySelector('thead [data-col="col-youros"]');
      const codexTh = table?.querySelector('thead [data-col="col-codex"]');
      const claudeTh = table?.querySelector('thead [data-col="col-claude"]');
      return {
        yourosVisible: Boolean(yourosTh && getComputedStyle(yourosTh).display !== 'none'),
        codexVisible: Boolean(codexTh && getComputedStyle(codexTh).display !== 'none'),
        claudeHidden: Boolean(claudeTh && getComputedStyle(claudeTh).display === 'none'),
      };
    });
    if (filterState.yourosVisible && filterState.codexVisible && filterState.claudeHidden) {
      pass('Mobile 390x844 /youros-vs-claude-code filters comparison table cleanly to a single competitor');
    } else {
      fail(`Mobile comparison filter failed: ${JSON.stringify(filterState)}`);
    }
  } else {
    fail('Mobile 390x844 /youros-vs-claude-code [data-compare-filter] not visible');
  }
  await mCtx.close();

  // Desktop 1440x900 screenshot legibility, zero CSS edge-clipping, & /demo hash deep-link checks
  const dCtx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  const dPage = await dCtx.newPage();
  await dPage.goto(`${baseUrl}/`, { waitUntil: 'networkidle' });
  await dPage.evaluate(async () => {
    for (const img of Array.from(document.querySelectorAll('img'))) {
      if (getComputedStyle(img).display !== 'none') {
        img.scrollIntoView({ block: 'center' });
        await new Promise((r) => setTimeout(r, 40));
      }
    }
    window.scrollTo(0, 0);
  });
  await dPage.waitForTimeout(250);

  const homeShotAudit = await dPage.evaluate(() => {
    const zoomBtns = Array.from(
      document.querySelectorAll('.desktop-preview-frame .showcase-zoom-btn, .workflow-step-media .showcase-zoom-btn'),
    );
    const missingZoomAttrs = zoomBtns.filter(
      (b) => !b.getAttribute('data-zoom-src') || !b.getAttribute('data-zoom-light-src'),
    ).length;

    const visibleImgs = Array.from(
      document.querySelectorAll('.desktop-preview-frame img, .workflow-step-media img'),
    ).filter((img) => {
      const cs = getComputedStyle(img);
      const pic = img.closest('picture');
      const picCs = pic ? getComputedStyle(pic) : null;
      return cs.display !== 'none' && (!picCs || picCs.display !== 'none');
    });

    const clippedOrTiny = [];
    for (const img of visibleImgs) {
      const cs = getComputedStyle(img);
      const r = img.getBoundingClientRect();
      const natRatio = img.naturalHeight > 0 ? img.naturalWidth / img.naturalHeight : 0;
      const boxRatio = r.height > 0 ? r.width / r.height : 0;
      const scaleRatio = img.naturalWidth > 0 ? r.width / img.naturalWidth : 0;
      if (cs.objectFit === 'cover' || Math.abs(natRatio - boxRatio) > 0.03) {
        clippedOrTiny.push(`${img.getAttribute('src')} clipped (objectFit=${cs.objectFit}, natRatio=${natRatio.toFixed(3)}, boxRatio=${boxRatio.toFixed(3)})`);
      }
      if (scaleRatio < 0.45) {
        clippedOrTiny.push(`${img.getAttribute('src')} shrunk too small for legibility (scale=${scaleRatio.toFixed(2)})`);
      }
    }
    return {
      zoomBtnCount: zoomBtns.length,
      missingZoomAttrs,
      visibleCount: visibleImgs.length,
      clippedOrTiny,
    };
  });

  if (homeShotAudit.zoomBtnCount === 6 && homeShotAudit.missingZoomAttrs === 0) {
    pass('Homepage hero and all 5 workflow screenshots have theme-aware click-to-zoom lightbox triggers');
  } else {
    fail(`Homepage zoom button audit failed: ${JSON.stringify(homeShotAudit)}`);
  }

  if (homeShotAudit.visibleCount === 6 && homeShotAudit.clippedOrTiny.length === 0) {
    pass('All 6 homepage desktop screenshots render unclipped (zero object-fit:cover edge slicing) at legible >= 45% scale');
  } else {
    fail(`Homepage screenshot legibility / clipping audit failed: ${JSON.stringify(homeShotAudit)}`);
  }

  // Verify /demo#plans and /demo#safety deep links open the exact target tab
  for (const [hash, expectedTabId, expectedPanelId] of [
    ['#plans', 'demo-tab-specs', 'demo-panel-specs'],
    ['#agents', 'demo-tab-agents', 'demo-panel-agents'],
    ['#safety', 'demo-tab-safety', 'demo-panel-safety'],
  ]) {
    await dPage.goto(`${baseUrl}/demo${hash}`, { waitUntil: 'networkidle' });
    await dPage.waitForTimeout(150);
    const tabState = await dPage.evaluate(
      ([tId, pId]) => {
        const tab = document.getElementById(tId);
        const panel = document.getElementById(pId);
        return {
          selected: tab?.getAttribute('aria-selected') === 'true',
          panelVisible: Boolean(panel && !panel.hidden),
        };
      },
      [expectedTabId, expectedPanelId],
    );
    if (tabState.selected && tabState.panelVisible) {
      pass(`/demo${hash} deep link automatically selects #${expectedTabId} and reveals #${expectedPanelId}`);
    } else {
      fail(`/demo${hash} deep link failed to activate #${expectedTabId}: ${JSON.stringify(tabState)}`);
    }
  }

  // Verify /demo #guided-sim Step 06 reflects pending approval until Step 05 is approved
  await dPage.goto(`${baseUrl}/demo`, { waitUntil: 'networkidle' });
  await dPage.locator('[data-sim-step="5"]').click();
  const unapprovedStep6 = await dPage.evaluate(() => {
    const status = document.querySelector('[data-sim-final-status]')?.textContent || '';
    const approveNowBtn = document.querySelector('[data-sim-approve-now]');
    return {
      pending: /waiting|pending/i.test(status),
      approveBtnVisible: Boolean(approveNowBtn && !approveNowBtn.hidden),
    };
  });
  if (unapprovedStep6.pending && unapprovedStep6.approveBtnVisible) {
    await dPage.locator('[data-sim-approve-now]').click();
    const afterApprove6 = await dPage.evaluate(
      () => document.querySelector('[data-sim-final-status]')?.textContent || '',
    );
    if (/merged/i.test(afterApprove6)) {
      pass('/demo Guided Desktop Simulation gates Step 06 merge status until diff is approved');
    } else {
      fail(`/demo Step 06 failed to transition to Merged after approval: ${afterApprove6}`);
    }
  } else {
    fail(`/demo Step 06 reported merged before approval: ${JSON.stringify(unapprovedStep6)}`);
  }

  // Verify legacy /install#panel-mac-linux and /install#install-steps deep links
  await dPage.goto(`${baseUrl}/install#panel-mac-linux`, { waitUntil: 'networkidle' });
  await dPage.waitForTimeout(150);
  const macLinuxOk = await dPage.evaluate(
    () => document.getElementById('tab-mac')?.getAttribute('aria-selected') === 'true',
  );
  if (macLinuxOk) pass('/install#panel-mac-linux legacy deep link activates Mac panel');
  else fail('/install#panel-mac-linux failed to activate Mac panel');

  await dPage.goto(`${baseUrl}/install#install-steps`, { waitUntil: 'networkidle' });
  await dPage.waitForTimeout(150);
  const installStepsOpen = await dPage.evaluate(() => {
    const el = document.getElementById('install-steps');
    const details = el?.tagName === 'DETAILS' ? el : el?.closest('details') || el?.nextElementSibling;
    return Boolean(details && details.tagName === 'DETAILS' && details.open);
  });
  if (installStepsOpen) pass('/install#install-steps legacy deep link opens installer details disclosure');
  else fail('/install#install-steps failed to open installer details disclosure');

  // Verify /pine-and-peak completes a booking on adjacent open dates (date-independent!) and keeps >= 4.5:1 contrast on hovered selected date
  await dPage.goto(`${baseUrl}/pine-and-peak`, { waitUntil: 'networkidle' });
  // Advance to next month so seeded mid-month reservations or month-end boundaries never cause wall-clock date flakiness
  const nextMonthBtn = dPage.locator('#next-month');
  if (await nextMonthBtn.isVisible()) {
    await nextMonthBtn.click();
    await dPage.waitForTimeout(80);
  }
  const bookingAudit = await dPage.evaluate(async () => {
    const allCells = Array.from(document.querySelectorAll('.day-cell:not(.is-empty)'));
    let pair = null;
    for (let i = 0; i < allCells.length - 1; i++) {
      const a = allCells[i];
      const b = allCells[i + 1];
      const aOk = !a.classList.contains('is-unavailable') && !a.classList.contains('is-past');
      const bOk = !b.classList.contains('is-unavailable') && !b.classList.contains('is-past');
      if (aOk && bOk) {
        pair = [a, b];
        break;
      }
    }
    if (!pair) return { ok: false, reason: 'no adjacent open date pair found' };
    pair[0].click();
    pair[1].click();
    await new Promise((r) => setTimeout(r, 80));
    const edge = document.querySelector('.day-cell.is-edge');
    if (!edge) return { ok: false, reason: 'missing .is-edge after selecting adjacent range' };
    return { ok: true };
  });
  if (bookingAudit.ok) {
    const edgeLocator = dPage.locator('.day-cell.is-edge').first();
    await edgeLocator.hover();
    await dPage.waitForTimeout(60);
    const hoverContrast = await edgeLocator.evaluate((el) => {
      function relLum(rgbStr) {
        const m = rgbStr.match(/[\d.]+/g);
        if (!m || m.length < 3) return 0;
        const [r, g, b] = m.slice(0, 3).map((n) => {
          const v = Number(n) / 255;
          return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4);
        });
        return 0.2126 * r + 0.7152 * g + 0.0722 * b;
      }
      const cs = getComputedStyle(el);
      const l1 = relLum(cs.color);
      const l2 = relLum(cs.backgroundColor);
      return (Math.max(l1, l2) + 0.05) / (Math.min(l1, l2) + 0.05);
    });
    // Also submit the sample reservation end-to-end
    const guestInput = dPage.locator('#guest-name');
    if (await guestInput.isVisible()) {
      await guestInput.fill('Alex Rivera');
      const bookBtn = dPage.locator('#book-btn, button[type="submit"]').first();
      if ((await bookBtn.count()) > 0 && (await bookBtn.isVisible())) {
        await bookBtn.click();
        await dPage.waitForTimeout(80);
      }
    }
    const confirmedVisible = await dPage.evaluate(() => /confirmed|reserved|alex rivera/i.test(document.body.innerText));
    if (hoverContrast >= 4.5 && confirmedVisible) {
      pass(`/pine-and-peak completes end-to-end booking and keeps hovered .is-edge contrast (${hoverContrast.toFixed(2)}:1 >= 4.5:1)`);
    } else {
      fail(`/pine-and-peak booking or hover contrast failed (contrast=${hoverContrast.toFixed(2)}:1, confirmed=${confirmedVisible})`);
    }
  } else {
    fail(`/pine-and-peak range selection failed: ${bookingAudit.reason}`);
  }

  // Verify every internal #fragment across all HTML pages resolves to a real #id or registered JS hash alias
  const KNOWN_JS_HASH_ALIASES = new Set([
    'panel-mac-linux',
    'chat-workspace',
    'plans',
    'specs',
    'agents',
    'tasks',
    'dashboard',
    'safety',
    'review-gate',
    'accounts',
    'usage-plans',
    'usage-overview',
    'usage-history',
    'usage-safety',
  ]);
  const htmlIdsByRoute = new Map();
  for (const f of fs.readdirSync(siteRoot).filter((n) => n.endsWith('.html'))) {
    const route = f === 'index.html' ? '/' : `/${f.replace(/\.html$/, '')}`;
    const raw = fs.readFileSync(path.join(siteRoot, f), 'utf8');
    const ids = new Set(Array.from(raw.matchAll(/\bid="([^"]+)"/g)).map((m) => m[1]));
    htmlIdsByRoute.set(route, { raw, ids });
  }
  const brokenFragments = [];
  for (const [route, { raw, ids }] of htmlIdsByRoute.entries()) {
    for (const m of raw.matchAll(/href="([^"#\s]*#([^"\s]+))"/g)) {
      const fullHref = m[1];
      const frag = m[2];
      if (fullHref.startsWith('http') || fullHref.startsWith('mailto:')) continue;
      const pathPart = fullHref.split('#')[0] || route;
      const cleanRoute = pathPart === '/' ? '/' : pathPart.replace(/\.html$/, '');
      const targetEntry = htmlIdsByRoute.get(cleanRoute);
      if (!targetEntry) {
        brokenFragments.push(`${route} -> ${fullHref} (missing route ${cleanRoute})`);
      } else if (!targetEntry.ids.has(frag) && !KNOWN_JS_HASH_ALIASES.has(frag)) {
        brokenFragments.push(`${route} -> ${fullHref} (missing #${frag} on ${cleanRoute})`);
      }
    }
  }
  if (brokenFragments.length === 0) {
    pass('All internal #fragment anchors across all HTML pages resolve to valid IDs or JS tab aliases');
  } else {
    fail(`Broken internal #fragment links: ${brokenFragments.join(', ')}`);
  }
  await dCtx.close();

  // Verify Light-mode desktop cold load on / does NOT download hidden dark hero image
  const lightDeskCtx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  await lightDeskCtx.addInitScript(() => {
    try {
      localStorage.setItem('youros-site-theme', 'light');
    } catch {}
  });
  const lightDeskPage = await lightDeskCtx.newPage();
  const lightHeroReqs = [];
  lightDeskPage.on('request', (req) => {
    if (req.url().includes('hero-handoff-tight-v7')) lightHeroReqs.push(new URL(req.url()).pathname);
  });
  await lightDeskPage.goto(`${baseUrl}/`, { waitUntil: 'networkidle' });
  const loadedDarkInLight = lightHeroReqs.some((u) => u.endsWith('hero-handoff-tight-v7.webp'));
  const loadedLightInLight = lightHeroReqs.some((u) => u.endsWith('hero-handoff-tight-v7-light.webp'));
  if (!loadedDarkInLight && loadedLightInLight) {
    pass('Light-mode desktop / downloads only light hero image (skips hidden dark hero)');
  } else {
    fail(`Light-mode desktop / hero requests mismatch: ${JSON.stringify(lightHeroReqs)}`);
  }

  // Verify iPhone demo >= 44x44px touch targets (.phone-switch & visible .iphone-tab) and tab unpinning on /demo and mobile /
  await lightDeskPage.goto(`${baseUrl}/demo#iphone-demo`, { waitUntil: 'networkidle' });
  await lightDeskPage.locator('[data-phone-tab="settings"]').click();
  await lightDeskPage.waitForTimeout(100);
  const demoPhoneAudit = await lightDeskPage.evaluate(() => {
    const sw = document.querySelector('[data-phone-push-toggle]');
    const swRect = sw?.getBoundingClientRect();
    // Unpin Agents -> verify hidden tab becomes display:none; then pin Plans & Usage -> verify all visible tabs >= 44x44
    const agentsPin = document.querySelector('[data-phone-pin="Agents"]');
    agentsPin?.click();
    const agentsTab = document.querySelector('[data-phone-tab="agents"]');
    const agentsHiddenOk = Boolean(agentsTab && getComputedStyle(agentsTab).display === 'none');
    document.querySelector('[data-phone-pin="Plans"]')?.click();
    document.querySelector('[data-phone-pin="Usage"]')?.click();
    const visibleTabs = Array.from(document.querySelectorAll('.iphone-tab')).filter(
      (t) => getComputedStyle(t).display !== 'none',
    );
    const undersizedTabs = visibleTabs
      .map((t) => {
        const r = t.getBoundingClientRect();
        return { id: t.id, w: Math.round(r.width), h: Math.round(r.height) };
      })
      .filter((x) => x.w < 44 || x.h < 44);
    return {
      switchW: Math.round(swRect?.width || 0),
      switchH: Math.round(swRect?.height || 0),
      agentsHiddenOk,
      visibleTabCount: visibleTabs.length,
      undersizedTabs,
    };
  });
  if (
    demoPhoneAudit.switchW >= 44 &&
    demoPhoneAudit.switchH >= 44 &&
    demoPhoneAudit.agentsHiddenOk &&
    demoPhoneAudit.undersizedTabs.length === 0
  ) {
    pass('iPhone demo enforces >= 44x44px touch targets on push switch and pinned tabs, and hides unpinned tabs');
  } else {
    fail(`iPhone demo touch-target / pin audit failed: ${JSON.stringify(demoPhoneAudit)}`);
  }
  await lightDeskCtx.close();

  // Also verify homepage mobile (390x844) iPhone demo state sync AND >= 44x44px touch targets
  const homeMobCtx = await browser.newContext({ viewport: { width: 390, height: 844 } });
  const homeMobPage = await homeMobCtx.newPage();
  await homeMobPage.goto(`${baseUrl}/`, { waitUntil: 'networkidle' });
  await homeMobPage.locator('#iphone-demo [data-phone-approve]').click();
  await homeMobPage.locator('#iphone-demo [data-phone-tab="settings"]').click();
  const homeMobSizes = await homeMobPage.evaluate(() => {
    const sw = document.querySelector('#iphone-demo [data-phone-push-toggle]')?.getBoundingClientRect();
    document.querySelector('#iphone-demo [data-phone-pin="Plans"]')?.click();
    const tabs = Array.from(document.querySelectorAll('#iphone-demo .iphone-tab')).filter(
      (t) => getComputedStyle(t).display !== 'none',
    );
    const small = tabs.filter((t) => {
      const r = t.getBoundingClientRect();
      return Math.round(r.width) < 44 || Math.round(r.height) < 44;
    }).length;
    return { swW: Math.round(sw?.width || 0), swH: Math.round(sw?.height || 0), small };
  });
  await homeMobPage.locator('#iphone-demo [data-phone-tab="more"]').click();
  const homeMobMoreText = await homeMobPage.locator('#iphone-demo [data-phone-more-preview]').textContent();
  if (
    homeMobMoreText &&
    /0 waiting approvals|no commits waiting|approved/i.test(homeMobMoreText) &&
    homeMobSizes.swW >= 44 &&
    homeMobSizes.swH >= 44 &&
    homeMobSizes.small === 0
  ) {
    pass('Homepage 390x844 iPhone demo syncs approval state and enforces >= 44x44px controls');
  } else {
    fail(`Homepage 390x844 iPhone demo audit failed: text=${homeMobMoreText}, sizes=${JSON.stringify(homeMobSizes)}`);
  }
  await homeMobCtx.close();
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
