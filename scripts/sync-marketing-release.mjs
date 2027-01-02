#!/usr/bin/env node
/**
 * Phase 3: Automated release, asset version, and capability sync checker/updater
 * for marketing/getyouros/.
 *
 * Usage:
 *   node scripts/sync-marketing-release.mjs --check
 *   node scripts/sync-marketing-release.mjs --bump-mac v5.21.0
 */

import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const repoRoot = path.resolve(__dirname, '..');
const siteRoot = path.join(repoRoot, 'marketing', 'getyouros');
const manifestPath = path.join(siteRoot, 'release-manifest.json');

const args = process.argv.slice(2);
const bumpIdx = args.indexOf('--bump-mac');
const applyVersions = args.includes('--apply-versions');

const manifest = JSON.parse(fs.readFileSync(manifestPath, 'utf8'));

if (applyVersions) {
  const allHtml = fs.readdirSync(siteRoot).filter((f) => f.endsWith('.html') && f !== 'keycraft.html');
  for (const name of allHtml) {
    const fp = path.join(siteRoot, name);
    const before = fs.readFileSync(fp, 'utf8');
    const after = before
      .replace(/href="\/styles\.css\?v=\d+"/g, `href="${manifest.assetVersions.css}"`)
      .replace(/src="\/site\.js\?v=\d+"/g, `src="${manifest.assetVersions.js}"`)
      .replace(/src="\/theme-init\.js\?v=\d+"/g, `src="${manifest.assetVersions.themeInit}"`)
      .replace(/href="\/favicon\.svg\?v=\d+"/g, `href="${manifest.assetVersions.favicon}"`)
      .replace(/https:\/\/getyouros\.com\/assets\/share-card-v\d+\.png/g, manifest.assetVersions.shareCard)
      .replace(/<meta name="theme-color" content="#0e1320"\s*\/?>/gi, '<meta name="theme-color" content="#131a2a">');
    if (after !== before) {
      fs.writeFileSync(fp, after);
      console.log(`Synced asset versions in ${name}`);
    }
  }
}

if (bumpIdx !== -1 && args[bumpIdx + 1]) {
  const rawVer = args[bumpIdx + 1];
  const nextVer = rawVer.startsWith('v') ? rawVer : `v${rawVer}`;
  const prevVer = manifest.latestMacRelease.version;
  const prevUrl = manifest.latestMacRelease.dmgUrl;
  const prevDmgFile = `yourOS-${prevVer}-arm64.dmg`;
  const nextUrl = `https://github.com/torimeyer/youros/releases/download/${nextVer}/yourOS-${nextVer}-arm64.dmg`;
  const nextDmgFile = `yourOS-${nextVer}-arm64.dmg`;

  manifest.latestMacRelease.version = nextVer;
  manifest.latestMacRelease.dmgUrl = nextUrl;
  fs.writeFileSync(manifestPath, `${JSON.stringify(manifest, null, 2)}\n`);

  for (const name of ['index.html', 'install.html', 'support.html', 'llms.txt']) {
    const fp = path.join(siteRoot, name);
    if (!fs.existsSync(fp)) continue;
    const before = fs.readFileSync(fp, 'utf8');
    const after = before
      .split(prevUrl)
      .join(nextUrl)
      .split(prevDmgFile)
      .join(nextDmgFile)
      .split(prevVer)
      .join(nextVer);
    if (after !== before) {
      fs.writeFileSync(fp, after);
      console.log(`Updated ${name}: ${prevVer} -> ${nextVer}`);
    }
  }
}

const errors = [];
const htmlFiles = fs.readdirSync(siteRoot).filter((f) => f.endsWith('.html') && f !== 'keycraft.html');

// 1. Verify DMG URL and version parity across index.html, install.html, support.html, and llms.txt
const expectedDmgFile = `yourOS-${manifest.latestMacRelease.version}-arm64.dmg`;
for (const name of ['index.html', 'install.html']) {
  const content = fs.readFileSync(path.join(siteRoot, name), 'utf8');
  if (!content.includes(manifest.latestMacRelease.dmgUrl)) {
    errors.push(`${name} does not match manifest dmgUrl (${manifest.latestMacRelease.dmgUrl})`);
  }
  if (!content.includes(manifest.latestMacRelease.version)) {
    errors.push(`${name} does not mention manifest version (${manifest.latestMacRelease.version})`);
  }
}
const supportHtml = fs.readFileSync(path.join(siteRoot, 'support.html'), 'utf8');
if (!supportHtml.includes(expectedDmgFile)) {
  errors.push(`support.html does not reference expected DMG filename (${expectedDmgFile})`);
}
const llmsTxt = fs.readFileSync(path.join(siteRoot, 'llms.txt'), 'utf8');
if (!llmsTxt.includes(manifest.latestMacRelease.version)) {
  errors.push(`llms.txt does not mention manifest version (${manifest.latestMacRelease.version})`);
}
if (/\btorios\b|treehouse hideaway/i.test(llmsTxt)) {
  errors.push('llms.txt contains forbidden personal toriOS / Treehouse branding');
}
const brandingCheckFiles = fs.existsSync(path.join(siteRoot, 'keycraft.html'))
  ? [...htmlFiles, 'keycraft.html']
  : htmlFiles;
for (const name of brandingCheckFiles) {
  const raw = fs.readFileSync(path.join(siteRoot, name), 'utf8');
  if (/\btorios\b|treehouse hideaway/i.test(raw)) {
    errors.push(`${name} contains forbidden personal toriOS / Treehouse branding`);
  }
}

// 2. Enforce desktopDownloadGates so unreleased Linux/Windows binary downloads never slip onto the site
if (manifest.desktopDownloadGates.linuxDesktop !== 'shipped') {
  for (const name of htmlFiles) {
    const content = fs.readFileSync(path.join(siteRoot, name), 'utf8');
    if (/releases\/download\/[^"']+\.(deb|AppImage|rpm)/i.test(content)) {
      errors.push(`${name} contains an unapproved Linux binary download link while linuxDesktop gate is ${manifest.desktopDownloadGates.linuxDesktop}`);
    }
  }
}
if (manifest.desktopDownloadGates.windowsDesktop !== 'shipped') {
  for (const name of htmlFiles) {
    const content = fs.readFileSync(path.join(siteRoot, name), 'utf8');
    if (/releases\/download\/[^"']+\.(exe|msi)/i.test(content)) {
      errors.push(`${name} contains an unapproved Windows binary download link while windowsDesktop gate is ${manifest.desktopDownloadGates.windowsDesktop}`);
    }
  }
}

// 3. Verify uniform CSS/JS/theme-init/favicon/shareCard across all core HTML pages
for (const name of htmlFiles) {
  const content = fs.readFileSync(path.join(siteRoot, name), 'utf8');
  if (!content.includes(`href="${manifest.assetVersions.css}"`)) {
    errors.push(`${name} missing expected CSS version ${manifest.assetVersions.css}`);
  }
  if (!content.includes(`src="${manifest.assetVersions.js}"`)) {
    errors.push(`${name} missing expected JS version ${manifest.assetVersions.js}`);
  }
  if (!content.includes(`src="${manifest.assetVersions.themeInit}"`)) {
    errors.push(`${name} missing expected theme-init script ${manifest.assetVersions.themeInit}`);
  }
  if (!content.includes(`href="${manifest.assetVersions.favicon}"`)) {
    errors.push(`${name} missing expected favicon version ${manifest.assetVersions.favicon}`);
  }
  if (!content.includes(manifest.assetVersions.shareCard)) {
    errors.push(`${name} missing expected shareCard ${manifest.assetVersions.shareCard}`);
  }
  if (content.includes('\u2014') || content.includes('&mdash;')) {
    errors.push(`${name} contains a forbidden em-dash`);
  }
  if (/\/assets\/app\/[^"'\s]+-v[1-5](?:-light)?\.webp/.test(content)) {
    errors.push(`${name} still references a retired pre-v6 screenshot containing the Demo Mode banner or old sidebar`);
  }
}

// 4. Verify demo.html includes both interactive demos (and check tour video ISO duration only if embedded)
const demoHtml = fs.readFileSync(path.join(siteRoot, 'demo.html'), 'utf8');
if (!demoHtml.includes('id="guided-sim"') || !demoHtml.includes('id="iphone-demo"')) {
  errors.push('demo.html must include both #guided-sim (Desktop demo) and #iphone-demo (iPhone demo)');
}
if (demoHtml.includes('VideoObject') && !demoHtml.includes(manifest.tourVideo.isoDuration)) {
  errors.push(`demo.html tour ISO duration does not match manifest (${manifest.tourVideo.isoDuration})`);
}

// 5. Verify all 5 AI providers and their exact capability values inside install.html #ai-capabilities
const installHtml = fs.readFileSync(path.join(siteRoot, 'install.html'), 'utf8');
const capSectionMatch = installHtml.match(/<section[^>]*id="ai-capabilities"[\s\S]*?<\/section>/i);
if (!capSectionMatch) {
  errors.push('install.html is missing <section id="ai-capabilities">');
} else {
  const capHtml = capSectionMatch[0];
  const rows = Array.from(capHtml.matchAll(/<tr[\s\S]*?<\/tr>/gi)).map((m) => m[0]);
  const parsedRows = rows.map((r) =>
    Array.from(r.matchAll(/<t[dh][^>]*>([\s\S]*?)<\/t[dh]>/gi)).map((m) =>
      m[1].replace(/<[^>]+>/g, '').trim(),
    ),
  );
  for (const p of manifest.providers) {
    const baseName = p.name.split(' (')[0];
    const cells = parsedRows.find((c) => c[0] && c[0].startsWith(baseName));
    if (!cells) {
      errors.push(`install.html #ai-capabilities table is missing row for "${baseName}"`);
      continue;
    }
    // Expected columns: [Integration, Chat, Background jobs, Second-opinion reviews, Account needed]
    if (cells.length < 5) {
      errors.push(`install.html #ai-capabilities "${baseName}" expected 5 table cells, found ${cells.length}`);
      continue;
    }
    const chatCell = cells[1].toLowerCase();
    const parallelCell = cells[2].toLowerCase();
    const reviewCell = cells[3].toLowerCase();
    const accountCell = cells[4];
    if (p.chat && !chatCell.startsWith('yes')) {
      errors.push(`install.html #ai-capabilities "${baseName}" Chat column mismatch: "${cells[1]}"`);
    }
    if (p.startsParallelJobs && !parallelCell.includes('starts')) {
      errors.push(`install.html #ai-capabilities "${baseName}" Parallel column should indicate starts jobs: "${cells[2]}"`);
    }
    if (!p.startsParallelJobs && /\bstarts\b/.test(parallelCell.replace(/\(new jobs start with claude code\)/g, ''))) {
      errors.push(`install.html #ai-capabilities "${baseName}" Parallel column must not claim starting jobs: "${cells[2]}"`);
    }
    if (!p.startsParallelJobs && p.continuesJobs && !parallelCell.includes('continue')) {
      errors.push(`install.html #ai-capabilities "${baseName}" Parallel column should indicate continues jobs: "${cells[2]}"`);
    }
    if (!p.startsParallelJobs && !p.continuesJobs && !parallelCell.startsWith('no')) {
      errors.push(`install.html #ai-capabilities "${baseName}" Parallel column should be No: "${cells[2]}"`);
    }
    if (p.reviewGate && !reviewCell.startsWith('yes')) {
      errors.push(`install.html #ai-capabilities "${baseName}" Review Gate column should start with Yes: "${cells[3]}"`);
    }
    if (!p.reviewGate && reviewCell.startsWith('yes')) {
      errors.push(`install.html #ai-capabilities "${baseName}" Review Gate column must not claim unrestricted Yes: "${cells[3]}"`);
    }
    if (accountCell !== p.account) {
      errors.push(`install.html #ai-capabilities "${baseName}" Account column "${accountCell}" !== manifest "${p.account}"`);
    }
  }
}

if (errors.length > 0) {
  console.error('Release manifest sync check FAILED:');
  for (const e of errors) console.error(` - ${e}`);
  process.exit(1);
}

console.log(`PASS  Release manifest sync verified across ${htmlFiles.length} core HTML pages (Mac ${manifest.latestMacRelease.version}, ${manifest.assetVersions.css}, ${manifest.assetVersions.js}).`);
