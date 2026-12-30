#!/usr/bin/env node
/**
 * Deterministic 40-second (1200 frames @ 30fps, 1280x720) animated guided tutorial video
 * for https://getyouros.com/demo
 *
 * Usage:
 *   node scripts/build-desktop-tour-video.mjs              # render full 40s MP4
 *   node scripts/build-desktop-tour-video.mjs --preview    # render 8 verification PNGs to /tmp/tour-v5-frames/
 */

import fs from 'node:fs';
import path from 'node:path';
import { spawn } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import { chromium } from '/Users/torimeyer/claude/torios/app/node_modules/playwright/index.mjs';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = path.resolve(__dirname, '..');
const APP_ASSETS_DIR = path.join(REPO_ROOT, 'marketing/getyouros/assets/app');
const OUTPUT_MP4 = path.join(REPO_ROOT, 'marketing/getyouros/assets/demo/youros-tour-v5.mp4');
const PREVIEW_DIR = '/tmp/tour-v5-frames';

const WIDTH = 1280;
const HEIGHT = 720;
const FPS = 30;
const DURATION = 40.0;
const TOTAL_FRAMES = Math.round(DURATION * FPS); // 1200 frames

const PREVIEW_TIMES = [3.0, 7.4, 9.2, 13.6, 18.5, 23.8, 29.5, 36.5];
const IS_PREVIEW = process.argv.includes('--preview');

function loadImageDataUri(filename) {
  const fullPath = path.join(APP_ASSETS_DIR, filename);
  const buf = fs.readFileSync(fullPath);
  return `data:image/webp;base64,${buf.toString('base64')}`;
}

function buildHtml(images) {
  return `<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<style>
  * { box-sizing: border-box; margin: 0; padding: 0; }
  html, body {
    width: ${WIDTH}px;
    height: ${HEIGHT}px;
    overflow: hidden;
    background: #090d16;
    font-family: -apple-system, BlinkMacSystemFont, "SF Pro Display", "Inter", "Segoe UI", Roboto, sans-serif;
    -webkit-font-smoothing: antialiased;
  }

  #stage {
    position: relative;
    width: ${WIDTH}px;
    height: ${HEIGHT}px;
    overflow: hidden;
    background: #090d16;
  }

  #camera {
    position: absolute;
    inset: 0;
    width: ${WIDTH}px;
    height: ${HEIGHT}px;
    transform-origin: 0 0;
    will-change: transform;
    overflow: hidden;
    box-shadow: 0 16px 42px rgba(0, 0, 0, 0.7);
    border-bottom: 1px solid rgba(148, 163, 184, 0.14);
  }

  #screens-layer {
    position: absolute;
    inset: 0;
    width: ${WIDTH}px;
    height: ${HEIGHT}px;
    will-change: filter;
  }

  .screen-img {
    position: absolute;
    inset: 0;
    width: ${WIDTH}px;
    height: ${HEIGHT}px;
    object-fit: cover;
    opacity: 0;
    user-select: none;
    pointer-events: none;
  }

  /* Beat 2a: Steps & Files closed backdrop + sliding real right pane */
  #steps-backdrop {
    position: absolute;
    left: 907px;
    top: 76px;
    width: 373px;
    height: 644px;
    background: #0c0f19;
    opacity: 0;
    pointer-events: none;
    z-index: 5;
  }
  #steps-backdrop::after {
    content: "";
    position: absolute;
    left: 0;
    right: 0;
    top: 562px;
    height: 1px;
    background: rgba(148, 163, 184, 0.12);
  }
  #steps-drawer {
    position: absolute;
    left: 907px;
    top: 76px;
    width: 373px;
    height: 644px;
    overflow: hidden;
    opacity: 0;
    pointer-events: none;
    z-index: 6;
    border-left: 1px solid rgba(148, 163, 184, 0.24);
    box-shadow: -14px 0 34px rgba(0, 0, 0, 0.52);
    will-change: transform;
  }
  #steps-drawer img {
    position: absolute;
    left: -907px;
    top: -76px;
    width: ${WIDTH}px;
    height: ${HEIGHT}px;
    object-fit: cover;
    user-select: none;
    pointer-events: none;
  }

  /* Beat 2b: Live "Continue with another AI" dropdown menu above the button */
  #continue-menu {
    position: absolute;
    left: 447px;
    top: 514px;
    width: 268px;
    padding: 6px;
    border-radius: 12px;
    background: rgba(15, 22, 38, 0.98);
    border: 1px solid rgba(148, 163, 184, 0.24);
    box-shadow:
      0 20px 44px rgba(0, 0, 0, 0.72),
      0 0 0 1px rgba(59, 130, 246, 0.16),
      inset 0 1px 0 rgba(255, 255, 255, 0.08);
    opacity: 0;
    transform-origin: 20% 100%;
    pointer-events: none;
    z-index: 12;
  }
  .cm-row {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 10px;
    padding: 9px 11px;
    border-radius: 8px;
    font-size: 13.5px;
    font-weight: 500;
    white-space: nowrap;
    color: #cbd5e1;
    border: 1px solid transparent;
    transition: none;
  }
  .cm-row-left {
    display: flex;
    align-items: center;
    gap: 9px;
    white-space: nowrap;
  }
  .cm-dot {
    width: 8px;
    height: 8px;
    border-radius: 999px;
    flex-shrink: 0;
  }
  .cm-dot-claude { background: #f59e0b; box-shadow: 0 0 8px rgba(245, 158, 11, 0.55); }
  .cm-dot-codex { background: #10b981; box-shadow: 0 0 8px rgba(16, 185, 129, 0.65); }
  .cm-dot-gemini { background: #60a5fa; box-shadow: 0 0 8px rgba(96, 165, 250, 0.55); }
  .cm-tag {
    font-size: 11px;
    font-weight: 600;
    white-space: nowrap;
    color: #93c5fd;
    opacity: 0;
  }

  /* Beat 6: Mac-to-Phone Handoff sleek iPhone frame on the right (strictly above y = 615) */
  #phone-stage {
    position: absolute;
    left: 824px;
    top: 46px;
    width: 394px;
    height: 554px;
    z-index: 15;
    opacity: 0;
    pointer-events: none;
    will-change: transform, opacity;
  }
  .iphone-shell {
    position: relative;
    width: 100%;
    height: 100%;
    padding: 9px;
    border-radius: 44px;
    background: linear-gradient(155deg, #334155 0%, #1e293b 42%, #0f172a 100%);
    border: 1.5px solid rgba(255, 255, 255, 0.22);
    box-shadow:
      0 28px 64px rgba(0, 0, 0, 0.78),
      0 0 0 1px rgba(15, 23, 42, 0.9),
      0 0 42px rgba(59, 130, 246, 0.14),
      inset 0 1px 1px rgba(255, 255, 255, 0.25);
  }
  .iphone-screen {
    position: relative;
    width: 100%;
    height: 100%;
    border-radius: 36px;
    overflow: hidden;
    background: #0d111a;
    display: flex;
    flex-direction: column;
  }
  .iphone-statusbar {
    position: relative;
    height: 28px;
    padding: 0 22px;
    background: #0d111a;
    display: flex;
    align-items: center;
    justify-content: space-between;
    font-size: 11px;
    font-weight: 600;
    color: #e2e8f0;
    flex-shrink: 0;
  }
  .iphone-island {
    position: absolute;
    left: 50%;
    top: 7px;
    transform: translateX(-50%);
    width: 82px;
    height: 16px;
    border-radius: 999px;
    background: #020617;
    border: 1px solid rgba(148, 163, 184, 0.12);
  }
  .iphone-status-right {
    display: flex;
    align-items: center;
    gap: 5px;
    font-size: 10px;
    color: #cbd5e1;
  }
  .iphone-tailscale-dot {
    width: 6px;
    height: 6px;
    border-radius: 999px;
    background: #34d399;
    box-shadow: 0 0 6px rgba(52, 211, 153, 0.8);
  }
  .iphone-app-img {
    width: 100%;
    height: 490px;
    object-fit: cover;
    object-position: top center;
    display: block;
    user-select: none;
    pointer-events: none;
  }
  .iphone-homebar {
    height: 18px;
    background: #0d111a;
    display: flex;
    align-items: center;
    justify-content: center;
    flex-shrink: 0;
  }
  .iphone-homebar-pill {
    width: 108px;
    height: 4px;
    border-radius: 999px;
    background: rgba(226, 232, 240, 0.34);
  }

  #world-svg, #screen-svg {
    position: absolute;
    inset: 0;
    width: ${WIDTH}px;
    height: ${HEIGHT}px;
    pointer-events: none;
    overflow: visible;
  }
  #world-svg {
    z-index: 18;
  }
  #screen-svg {
    z-index: 25;
  }

  /* Top subtle progress bar */
  #progress-track {
    position: absolute;
    top: 0;
    left: 0;
    width: 100%;
    height: 3px;
    background: rgba(255, 255, 255, 0.08);
    z-index: 40;
  }
  #progress-fill {
    height: 100%;
    width: 0%;
    background: linear-gradient(90deg, #ec4899 0%, #f97316 100%);
    box-shadow: 0 0 10px rgba(236, 72, 153, 0.65);
  }

  /* Floating tutorial callout card */
  #callout {
    position: absolute;
    z-index: 30;
    border-radius: 16px;
    padding: 18px 22px 20px 22px;
    background: rgba(11, 16, 30, 0.92);
    border: 1px solid rgba(255, 255, 255, 0.16);
    box-shadow:
      0 22px 48px rgba(0, 0, 0, 0.62),
      0 0 0 1px rgba(236, 72, 153, 0.18),
      inset 0 1px 0 rgba(255, 255, 255, 0.12);
    backdrop-filter: blur(16px);
    -webkit-backdrop-filter: blur(16px);
    color: #f8fafc;
    opacity: 0;
    transform-origin: center center;
    overflow: hidden;
  }
  #callout::before {
    content: "";
    position: absolute;
    top: 0;
    left: 0;
    right: 0;
    height: 3px;
    background: linear-gradient(90deg, #ec4899 0%, #f97316 100%);
  }

  .callout-top {
    display: flex;
    align-items: center;
    gap: 10px;
    margin-bottom: 8px;
  }
  .step-pill {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    padding: 3px 10px;
    border-radius: 999px;
    font-size: 12px;
    font-weight: 700;
    letter-spacing: 0.04em;
    color: #fff;
    background: linear-gradient(135deg, #ec4899 0%, #f97316 100%);
    box-shadow: 0 2px 10px rgba(236, 72, 153, 0.35);
    flex-shrink: 0;
  }
  .callout-title {
    font-size: 20px;
    font-weight: 700;
    letter-spacing: -0.015em;
    line-height: 1.2;
    color: #ffffff;
  }
  .callout-body {
    font-size: 15px;
    font-weight: 450;
    line-height: 1.45;
    color: #cbd5e1;
  }
</style>
</head>
<body>
<div id="stage">
  <div id="camera">
    <div id="screens-layer">
      <img id="img-home" class="screen-img" src="${images.home}" alt="" />
      <img id="img-chat" class="screen-img" src="${images.chat}" alt="" />
      <img id="img-plans" class="screen-img" src="${images.plans}" alt="" />
      <img id="img-tasks" class="screen-img" src="${images.tasks}" alt="" />
      <img id="img-agents" class="screen-img" src="${images.agents}" alt="" />
    </div>

    <!-- Beat 2a: Steps & Files slide-open mask + sliding right pane -->
    <div id="steps-backdrop"></div>
    <div id="steps-drawer">
      <img src="${images.chat}" alt="" />
    </div>

    <!-- Beat 2b: Live Continue with another AI dropdown menu -->
    <div id="continue-menu">
      <div class="cm-row" id="cm-claude">
        <div class="cm-row-left"><span class="cm-dot cm-dot-claude"></span><span>Continue with Claude</span></div>
      </div>
      <div class="cm-row" id="cm-codex">
        <div class="cm-row-left"><span class="cm-dot cm-dot-codex"></span><span>Continue with Codex</span></div>
        <span class="cm-tag" id="cm-codex-tag">New chat</span>
      </div>
      <div class="cm-row" id="cm-gemini">
        <div class="cm-row-left"><span class="cm-dot cm-dot-gemini"></span><span>Continue with Gemini</span></div>
      </div>
    </div>

    <!-- Beat 6: Mac-to-Phone sleek iPhone frame -->
    <div id="phone-stage">
      <div class="iphone-shell">
        <div class="iphone-screen">
          <div class="iphone-statusbar">
            <span>9:41</span>
            <div class="iphone-island"></div>
            <div class="iphone-status-right">
              <span class="iphone-tailscale-dot"></span>
              <span>Tailscale</span>
            </div>
          </div>
          <img class="iphone-app-img" src="${images.phone}" alt="" />
          <div class="iphone-homebar">
            <div class="iphone-homebar-pill"></div>
          </div>
        </div>
      </div>
    </div>

    <svg id="world-svg" viewBox="0 0 ${WIDTH} ${HEIGHT}">
      <defs>
        <linearGradient id="ring-grad" x1="0%" y1="0%" x2="100%" y2="100%">
          <stop offset="0%" stop-color="#ec4899" />
          <stop offset="55%" stop-color="#f43f5e" />
          <stop offset="100%" stop-color="#f97316" />
        </linearGradient>
        <filter id="ring-glow" x="-25%" y="-25%" width="150%" height="150%">
          <feGaussianBlur stdDeviation="4.5" result="blur" />
          <feMerge>
            <feMergeNode in="blur" />
            <feMergeNode in="SourceGraphic" />
          </feMerge>
        </filter>
        <filter id="green-glow" x="-60%" y="-60%" width="220%" height="220%">
          <feGaussianBlur stdDeviation="5" result="blur" />
          <feMerge>
            <feMergeNode in="blur" />
            <feMergeNode in="SourceGraphic" />
          </feMerge>
        </filter>
        <filter id="cursor-shadow" x="-40%" y="-40%" width="200%" height="200%">
          <feDropShadow dx="0" dy="2.5" stdDeviation="2.5" flood-color="#000000" flood-opacity="0.65" />
        </filter>
      </defs>

      <!-- Beat 3: Subtle animated hover/selection highlight on top plan row -->
      <rect id="plan-row-highlight" x="224" y="388" width="1030" height="54" rx="10"
        fill="rgba(59, 130, 246, 0.14)" stroke="rgba(96, 165, 250, 0.42)" stroke-width="1.5" opacity="0" />

      <!-- Beat 4: Subtle task checkbox check-off glow on #T-2 -->
      <g id="task-check-group" opacity="0">
        <rect x="224" y="389" width="1018" height="80" rx="10"
          fill="rgba(16, 185, 129, 0.08)" stroke="rgba(52, 211, 153, 0.45)" stroke-width="1.5" />
        <circle id="task-check-halo" cx="244.5" cy="429" r="14"
          fill="rgba(16, 185, 129, 0.25)" filter="url(#green-glow)" />
        <circle cx="244.5" cy="429" r="8.2" fill="#10b981" stroke="#34d399" stroke-width="1.4" />
        <path id="task-check-mark" d="M 240.3 429.2 L 243.4 432.3 L 249.2 426.0"
          fill="none" stroke="#ffffff" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round" />
      </g>

      <!-- Highlight ring (glow back + crisp front) -->
      <g id="ring-group" opacity="0">
        <path id="ring-glow-path" fill="rgba(236, 72, 153, 0.06)" stroke="url(#ring-grad)" stroke-width="6" stroke-linecap="round" stroke-linejoin="round" filter="url(#ring-glow)" opacity="0.55" />
        <path id="ring-main-path" fill="none" stroke="url(#ring-grad)" stroke-width="3.2" stroke-linecap="round" stroke-linejoin="round" />
      </g>

      <!-- Click ripples -->
      <g id="ripples-layer"></g>

      <!-- macOS style cursor -->
      <g id="cursor-group" filter="url(#cursor-shadow)">
        <path
          d="M 0 0 L 0 21.5 L 5.2 16.8 L 8.9 24.4 L 11.9 23.0 L 8.2 15.5 L 15.2 15.5 Z"
          fill="#0b0f19"
          stroke="#ffffff"
          stroke-width="1.8"
          stroke-linejoin="round"
        />
      </g>
    </svg>
  </div>

  <!-- Screen-space curved arrow connecting callout card to world-space highlight -->
  <svg id="screen-svg" viewBox="0 0 ${WIDTH} ${HEIGHT}">
    <defs>
      <linearGradient id="arrow-grad" x1="0%" y1="0%" x2="100%" y2="100%">
        <stop offset="0%" stop-color="#f97316" />
        <stop offset="100%" stop-color="#ec4899" />
      </linearGradient>
      <filter id="arrow-glow" x="-30%" y="-30%" width="160%" height="160%">
        <feGaussianBlur stdDeviation="3" result="blur" />
        <feMerge>
          <feMergeNode in="blur" />
          <feMergeNode in="SourceGraphic" />
        </feMerge>
      </filter>
    </defs>
    <g id="arrow-group" opacity="0">
      <path id="arrow-path" fill="none" stroke="url(#arrow-grad)" stroke-width="3.2" stroke-linecap="round" filter="url(#arrow-glow)" />
      <path id="arrow-head" fill="none" stroke="#ec4899" stroke-width="3.2" stroke-linecap="round" stroke-linejoin="round" filter="url(#arrow-glow)" />
      <circle id="arrow-dot" r="4.5" fill="#f97316" stroke="#ffffff" stroke-width="1.5" />
    </g>
  </svg>

  <!-- Floating tutorial callout card -->
  <div id="callout">
    <div class="callout-top">
      <span class="step-pill" id="callout-step">1 / 6</span>
      <div class="callout-title" id="callout-title"></div>
    </div>
    <div class="callout-body" id="callout-body"></div>
  </div>

  <!-- Top progress bar -->
  <div id="progress-track"><div id="progress-fill"></div></div>
</div>

<script>
(() => {
  const W = ${WIDTH};
  const H = ${HEIGHT};
  const DURATION = ${DURATION};

  // Easing helpers
  const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
  const lerp = (a, b, t) => a + (b - a) * t;
  const invLerp = (a, b, v) => (b === a ? 0 : clamp((v - a) / (b - a), 0, 1));
  const easeOutCubic = (t) => 1 - Math.pow(1 - clamp(t, 0, 1), 3);
  const easeInOutCubic = (t) => {
    const x = clamp(t, 0, 1);
    return x < 0.5 ? 4 * x * x * x : 1 - Math.pow(-2 * x + 2, 3) / 2;
  };
  const easeOutBack = (t) => {
    const x = clamp(t, 0, 1);
    const c1 = 1.4;
    const c3 = c1 + 1;
    return 1 + c3 * Math.pow(x - 1, 3) + c1 * Math.pow(x - 1, 2);
  };

  function roundedRectPath(x, y, w, h, r) {
    const rx = Math.min(r, w / 2, h / 2);
    return [
      \`M \${x + rx} \${y}\`,
      \`L \${x + w - rx} \${y}\`,
      \`Q \${x + w} \${y} \${x + w} \${y + rx}\`,
      \`L \${x + w} \${y + h - rx}\`,
      \`Q \${x + w} \${y + h} \${x + w - rx} \${y + h}\`,
      \`L \${x + rx} \${y + h}\`,
      \`Q \${x} \${y + h} \${x} \${y + h - rx}\`,
      \`L \${x} \${y + rx}\`,
      \`Q \${x} \${y} \${x + rx} \${y}\`,
      'Z'
    ].join(' ');
  }

  function quadPoint(p0, p1, p2, t) {
    const u = 1 - t;
    return {
      x: u * u * p0.x + 2 * u * t * p1.x + t * t * p2.x,
      y: u * u * p0.y + 2 * u * t * p1.y + t * t * p2.y,
    };
  }
  function quadTangent(p0, p1, p2, t) {
    return {
      x: 2 * (1 - t) * (p1.x - p0.x) + 2 * t * (p2.x - p1.x),
      y: 2 * (1 - t) * (p1.y - p0.y) + 2 * t * (p2.y - p1.y),
    };
  }

  function cubicPoint(p0, p1, p2, p3, t) {
    const u = 1 - t;
    const tt = t * t;
    const uu = u * u;
    const uuu = uu * u;
    const ttt = tt * t;
    return {
      x: uuu * p0.x + 3 * uu * t * p1.x + 3 * u * tt * p2.x + ttt * p3.x,
      y: uuu * p0.y + 3 * uu * t * p1.y + 3 * u * tt * p2.y + ttt * p3.y,
    };
  }

  // Screen schedule (cross-fade duration 0.32s)
  const screens = [
    { id: 'img-home', start: 0.0, end: 6.0 },
    { id: 'img-chat', start: 6.0, end: 15.5 },
    { id: 'img-plans', start: 15.5, end: 21.0 },
    { id: 'img-tasks', start: 21.0, end: 26.0 },
    { id: 'img-agents', start: 26.0, end: 40.5 },
  ];

  // Camera keyframes: [t, scale, fx, fy, dx, dy, liftY]
  // World (fx, fy) maps to screen (dx, dy). liftY raises the bottom of the app window
  // cleanly above the HTML5 video player controls (y = 615).
  const cameraKeys = [
    // Beat 1 (0.0s - 6.0s): Daily Wrap-Up
    [0.0,  1.00, 640, 360, 640, 360, 0],
    [0.8,  1.01, 660, 260, 660, 260, 0],
    [2.1,  1.05, 680, 255, 660, 250, 0],
    [5.25, 1.07, 710, 245, 670, 245, 0],
    [5.95, 1.00, 640, 360, 640, 360, 0],

    // Beat 2a (6.0s - 10.5s): Zoom gently toward top-right Steps & Files + sliding checklist pane
    [6.3,  1.01, 1020, 180, 1000, 180, 0],
    [7.4,  1.08, 1060, 175, 1020, 175, 0],
    [10.2, 1.12, 1090, 210, 1035, 200, 0],

    // Beat 2b (10.5s - 15.5s): Glide camera toward Continue with Claude + lift cleanly above y = 615
    [11.7, 1.08, 520, 610, 500, 496, 102],
    [14.7, 1.10, 540, 595, 510, 484, 108],
    [15.45,1.00, 640, 360, 640, 360, 0],

    // Beat 3 (15.5s - 21.0s): Plans & shared memory
    [15.8, 1.01, 680, 440, 670, 430, 12],
    [17.0, 1.06, 695, 445, 675, 425, 24],
    [20.2, 1.08, 715, 438, 685, 420, 28],
    [20.95,1.00, 640, 360, 640, 360, 0],

    // Beat 4 (21.0s - 26.0s): Shared Tasks + live check-off
    [21.3, 1.01, 680, 420, 670, 415, 0],
    [22.4, 1.06, 690, 425, 675, 415, 12],
    [25.2, 1.08, 710, 415, 685, 405, 16],
    [25.95,1.00, 640, 360, 640, 360, 0],

    // Beat 5 (26.0s - 33.0s): Parallel Agents + Review Gate (lift active agent card cleanly above y = 615)
    [26.3, 1.01, 720, 560, 700, 502, 52],
    [27.5, 1.05, 735, 570, 705, 480, 82],
    [32.1, 1.07, 755, 565, 715, 472, 86],

    // Beat 6 (33.0s - 40.0s): Mac-to-Phone Handoff Finale (return to 1.0x framing so iPhone sits crisply on right)
    [33.15,1.00, 640, 360, 640, 360, 0],
    [40.0, 1.00, 640, 360, 640, 360, 0],
  ];

  function getCamera(t) {
    let i = 0;
    while (i < cameraKeys.length - 2 && t >= cameraKeys[i + 1][0]) i++;
    const a = cameraKeys[i];
    const b = cameraKeys[i + 1];
    const u = easeInOutCubic(invLerp(a[0], b[0], t));
    const scale = lerp(a[1], b[1], u);
    const fx = lerp(a[2], b[2], u);
    const fy = lerp(a[3], b[3], u);
    const dx = lerp(a[4], b[4], u);
    const dy = lerp(a[5], b[5], u);
    const liftY = lerp(a[6], b[6], u);
    let tx = dx - fx * scale;
    let ty = dy - fy * scale;
    tx = clamp(tx, W - W * scale, 0);
    ty = clamp(ty, H - H * scale - liftY, 0);
    return { scale, tx, ty };
  }

  function worldToScreen(pt, cam) {
    return {
      x: pt.x * cam.scale + cam.tx,
      y: pt.y * cam.scale + cam.ty,
    };
  }

  // Cursor segments: [t0, t1, x0, y0, cx1, cy1, cx2, cy2, x1, y1]
  const cursorSegments = [
    // Beat 1: Dashboard -> Daily Wrap-Up -> gentle scan -> sidebar Chat
    [0.0,  0.35, 110, 178, 110, 178, 110, 178, 110, 178],
    [0.35, 1.15, 110, 178, 240, 160, 410, 210, 520, 240],
    [1.15, 5.00, 520, 240, 580, 242, 650, 246, 710, 244],
    [5.00, 5.90, 710, 244, 460, 260, 210, 225, 85,  216],

    // Beat 2a: Sidebar Chat -> Steps & Files top-right -> click to open -> glide onto live checklist
    [5.90, 6.20, 85,  216, 85,  216, 85,  216, 85,  216],
    [6.20, 7.05, 85,  216, 460, 120, 880, 75,  1186, 50],
    [7.05, 7.85, 1186, 50, 1186, 50, 1186, 50, 1186, 50],
    [7.85, 9.85, 1186, 50, 1150, 175, 1085, 310, 1035, 395],
    [9.85, 10.50,1035, 395,1035, 395,1035, 395,1035, 395],

    // Beat 2b: Open checklist -> Continue with Claude -> pop menu -> select Continue with Codex -> sidebar Plans
    [10.50,12.10,1035, 395, 810, 480, 670, 610, 590, 664],
    [12.10,12.50,590, 664, 590, 664, 590, 664, 590, 664],
    [12.50,13.20,590, 664, 596, 628, 604, 596, 610, 578],
    [13.20,14.55,610, 578, 616, 578, 622, 578, 626, 578],
    [14.55,15.40,626, 578, 390, 490, 180, 340, 85,  254],

    // Beat 3: Sidebar Plans -> top plan row -> gentle hover scan -> sidebar Tasks
    [15.40,15.80,85,  254, 85,  254, 85,  254, 85,  254],
    [15.80,16.75,85,  254, 210, 290, 310, 370, 410, 414],
    [16.75,20.05,410, 414, 445, 414, 485, 414, 520, 414],
    [20.05,20.90,520, 414, 310, 380, 175, 320, 85,  292],

    // Beat 4: Sidebar Tasks -> click #T-2 checkbox -> step aside so green check glows -> sidebar Agents
    [20.90,21.30,85,  292, 85,  292, 85,  292, 85,  292],
    [21.30,22.20,85,  292, 145, 345, 198, 402, 245, 429],
    [22.20,22.65,245, 429, 245, 429, 245, 429, 245, 429],
    [22.65,25.05,245, 429, 290, 429, 345, 428, 395, 428],
    [25.05,25.90,395, 428, 250, 390, 155, 350, 85,  330],

    // Beat 5: Sidebar Agents -> Active running agent card -> gentle scan across card
    [25.90,26.35,85,  330, 85,  330, 85,  330, 85,  330],
    [26.35,27.25,85,  330, 220, 400, 370, 520, 520, 558],
    [27.25,32.50,520, 558, 600, 556, 680, 552, 748, 550],

    // Beat 6: Glide cleanly onto running agent card inside iPhone frame -> click -> gentle rest
    [32.50,33.55,748, 550, 748, 500, 760, 440, 780, 410],
    [33.55,34.55,780, 410, 845, 360, 915, 332, 978, 326],
    [34.55,35.10,978, 326, 978, 326, 978, 326, 978, 326],
    [35.10,40.00,978, 326, 1005, 326, 1030, 328, 1052, 328],
  ];

  function getCursor(t) {
    for (const s of cursorSegments) {
      if (t >= s[0] && t <= s[1]) {
        const u = easeInOutCubic(invLerp(s[0], s[1], t));
        return cubicPoint(
          { x: s[2], y: s[3] },
          { x: s[4], y: s[5] },
          { x: s[6], y: s[7] },
          { x: s[8], y: s[9] },
          u
        );
      }
    }
    const last = cursorSegments[cursorSegments.length - 1];
    return { x: last[8], y: last[9] };
  }

  // Click events: [time, x, y]
  const clicks = [
    [1.20,  520, 240],  // Daily Wrap-Up
    [5.95,  85,  216],  // Sidebar Chat
    [7.10,  1186, 50],  // Steps & Files toggle
    [12.15, 590, 664],  // Continue with Claude menu trigger
    [13.35, 610, 578],  // Pick Continue with Codex
    [15.45, 85,  254],  // Sidebar Plans
    [16.80, 410, 414],  // Top plan row
    [20.95, 85,  292],  // Sidebar Tasks
    [22.25, 245, 429],  // Task #T-2 checkbox
    [25.95, 85,  330],  // Sidebar Agents
    [27.30, 520, 558],  // Running agent card
    [34.60, 978, 326],  // Running agent card inside iPhone frame
  ];

  // Tutorial beats: ring (world coords), callout (screen coords), arrow (auto-anchored flush on card edge -> world target)
  const beats = [
    {
      step: '1 / 6',
      title: 'Local workspace, Daily Wrap-Up',
      body: 'Runs on your own computer with your existing AI accounts. See tasks, agents, and plans in one view.',
      ringStart: 1.25, ringDrawEnd: 1.95, fadeOutStart: 5.25, fadeOutEnd: 5.65,
      cardStart: 1.40, cardInEnd: 1.85,
      ring: { x: 222, y: 168, w: 1034, h: 142, rx: 14 },
      card: { x: 668, y: 26, w: 500 },
      arrowEdge: 'left',
      arrowOffsetY: 66,
      arrowToWorld: { x: 560, y: 168 },
      arrowBend: { dx: -35, dy: -12 },
    },
    {
      step: '2 / 6',
      title: 'Steps & Files',
      body: 'Keep your live plan checklist and files open right beside your chat.',
      ringStart: 7.20, ringDrawEnd: 7.80, fadeOutStart: 10.10, fadeOutEnd: 10.45,
      cardStart: 7.30, cardInEnd: 7.75,
      ring: { x: 1136, y: 34, w: 102, h: 32, rx: 14 },
      card: { x: 416, y: 344, w: 432 },
      arrowEdge: 'top',
      arrowOffsetX: 382,
      arrowToWorld: { x: 1138, y: 66 },
      arrowBend: { dx: -65, dy: -105 },
    },
    {
      step: '2 / 6',
      title: 'Continue with another AI',
      body: 'Start a new chat with your recent messages. The original stays put.',
      ringStart: 12.20, ringDrawEnd: 12.80, fadeOutStart: 14.65, fadeOutEnd: 15.05,
      cardStart: 12.30, cardInEnd: 12.75,
      ring: { x: 443, y: 643, w: 168, h: 41, rx: 10 },
      card: { x: 710, y: 244, w: 468 },
      arrowEdge: 'bottom',
      arrowOffsetX: 90,
      arrowToWorld: { x: 615, y: 648 },
      arrowBend: { dx: 25, dy: 45 },
    },
    {
      step: '3 / 6',
      title: 'Plans and memory that stick',
      body: 'Use /plan to Approve, Revise, or Reject before bigger changes. Plans and memory stay saved locally.',
      ringStart: 16.85, ringDrawEnd: 17.50, fadeOutStart: 20.20, fadeOutEnd: 20.60,
      cardStart: 16.95, cardInEnd: 17.40,
      ring: { x: 222, y: 382, w: 1036, h: 204, rx: 12 },
      card: { x: 716, y: 118, w: 504 },
      arrowEdge: 'bottom',
      arrowOffsetX: 205,
      arrowToWorld: { x: 785, y: 380 },
      arrowBend: { dx: -50, dy: 28 },
    },
    {
      step: '4 / 6',
      title: 'One shared task list',
      body: 'Every chat and agent works from the same local task list on your computer.',
      ringStart: 22.30, ringDrawEnd: 22.95, fadeOutStart: 25.20, fadeOutEnd: 25.60,
      cardStart: 22.40, cardInEnd: 22.85,
      ring: { x: 220, y: 298, w: 1026, h: 266, rx: 12 },
      card: { x: 734, y: 98, w: 486 },
      arrowEdge: 'bottom',
      arrowOffsetX: 205,
      arrowToWorld: { x: 805, y: 296 },
      arrowBend: { dx: -45, dy: 24 },
    },
    {
      step: '5 / 6',
      title: 'Parallel agents + Review Gate',
      body: 'File-editing agents work in their own copy of your project. Turn on Review Gate for a second AI check before merge.',
      ringStart: 27.35, ringDrawEnd: 28.00, fadeOutStart: 32.10, fadeOutEnd: 32.60,
      cardStart: 27.45, cardInEnd: 27.90,
      ring: { x: 220, y: 508, w: 1036, h: 152, rx: 12 },
      card: { x: 714, y: 146, w: 506 },
      arrowEdge: 'bottom',
      arrowOffsetX: 210,
      arrowToWorld: { x: 805, y: 506 },
      arrowBend: { dx: -55, dy: 30 },
    },
    {
      step: '6 / 6',
      title: 'Check in from your phone',
      body: 'Same live agents and chats over Tailscale (mobile web today, iPhone app in TestFlight). Final review decisions stay on your computer.',
      ringStart: 34.65, ringDrawEnd: 35.30, fadeOutStart: 39.45, fadeOutEnd: 39.95,
      cardStart: 34.75, cardInEnd: 35.20,
      ring: { x: 842, y: 256, w: 358, h: 230, rx: 14 },
      card: { x: 72, y: 176, w: 500 },
      arrowEdge: 'right',
      arrowOffsetY: 94,
      arrowToWorld: { x: 840, y: 340 },
      arrowBend: { dx: 0, dy: -28 },
    },
  ];

  // DOM references
  const cameraEl = document.getElementById('camera');
  const screensLayer = document.getElementById('screens-layer');
  const screenEls = screens.map((s) => ({ ...s, el: document.getElementById(s.id) }));
  const stepsBackdrop = document.getElementById('steps-backdrop');
  const stepsDrawer = document.getElementById('steps-drawer');
  const continueMenu = document.getElementById('continue-menu');
  const cmCodex = document.getElementById('cm-codex');
  const cmCodexTag = document.getElementById('cm-codex-tag');
  const phoneStage = document.getElementById('phone-stage');
  const planRowHighlight = document.getElementById('plan-row-highlight');
  const taskCheckGroup = document.getElementById('task-check-group');
  const taskCheckHalo = document.getElementById('task-check-halo');
  const ringGroup = document.getElementById('ring-group');
  const ringGlowPath = document.getElementById('ring-glow-path');
  const ringMainPath = document.getElementById('ring-main-path');
  const ripplesLayer = document.getElementById('ripples-layer');
  const cursorGroup = document.getElementById('cursor-group');
  const arrowGroup = document.getElementById('arrow-group');
  const arrowPath = document.getElementById('arrow-path');
  const arrowHead = document.getElementById('arrow-head');
  const arrowDot = document.getElementById('arrow-dot');
  const calloutEl = document.getElementById('callout');
  const calloutStep = document.getElementById('callout-step');
  const calloutTitle = document.getElementById('callout-title');
  const calloutBody = document.getElementById('callout-body');
  const progressFill = document.getElementById('progress-fill');

  let activeBeatKey = '';

  window.renderFrame = function renderFrame(t) {
    // 1. Progress bar
    progressFill.style.width = \`\${clamp(t / DURATION, 0, 1) * 100}%\`;

    // 2. Cross-fade screens
    const fadeDur = 0.32;
    const screenOps = {};
    for (let i = 0; i < screenEls.length; i++) {
      const s = screenEls[i];
      let op = 0;
      if (i === 0) {
        op = t < s.end ? 1 : 1 - easeInOutCubic(invLerp(s.end, s.end + fadeDur, t));
      } else {
        const fadeIn = easeInOutCubic(invLerp(s.start - 0.04, s.start + fadeDur, t));
        const fadeOut = i === screenEls.length - 1 ? 0 : easeInOutCubic(invLerp(s.end, s.end + fadeDur, t));
        op = clamp(fadeIn * (1 - fadeOut), 0, 1);
      }
      s.el.style.opacity = op.toFixed(4);
      screenOps[s.id] = op;
    }

    // 2b. Beat 2a: Steps & Files starts closed, slides smoothly open on click at 7.10s..7.80s
    const chatOp = screenOps['img-chat'] || 0;
    const drawerOpen = easeInOutCubic(invLerp(7.10, 7.80, t));
    if (chatOp > 0.001 && drawerOpen < 0.999) {
      stepsBackdrop.style.opacity = chatOp.toFixed(4);
      stepsDrawer.style.opacity = chatOp.toFixed(4);
      const slideX = lerp(373, 0, drawerOpen);
      stepsDrawer.style.transform = \`translateX(\${slideX.toFixed(2)}px)\`;
    } else {
      stepsBackdrop.style.opacity = '0';
      stepsDrawer.style.opacity = '0';
    }

    // 2c. Beat 2b: Live "Continue with another AI" dropdown menu above the button
    const menuIn = easeOutBack(invLerp(12.17, 12.49, t));
    const menuOut = 1 - easeInOutCubic(invLerp(14.60, 14.95, t));
    const menuOp = clamp(invLerp(12.17, 12.35, t) * menuOut * chatOp, 0, 1);
    if (menuOp > 0.001) {
      const mScale = lerp(0.92, 1.0, clamp(menuIn, 0, 1.04));
      const mY = lerp(10, 0, easeOutCubic(invLerp(12.17, 12.47, t)));
      continueMenu.style.opacity = menuOp.toFixed(4);
      continueMenu.style.transform = \`translateY(\${mY.toFixed(2)}px) scale(\${mScale.toFixed(4)})\`;
      const codexHover = easeOutCubic(invLerp(12.85, 13.20, t));
      const codexClick = easeOutCubic(invLerp(13.35, 13.55, t));
      const bgAlpha = lerp(0.0, 0.24, codexHover) + lerp(0.0, 0.08, codexClick);
      const borderAlpha = lerp(0.0, 0.55, codexHover);
      cmCodex.style.background = \`rgba(59, 130, 246, \${bgAlpha.toFixed(3)})\`;
      cmCodex.style.borderColor = \`rgba(96, 165, 250, \${borderAlpha.toFixed(3)})\`;
      cmCodex.style.color = codexHover > 0.4 ? '#ffffff' : '#cbd5e1';
      cmCodexTag.style.opacity = codexHover.toFixed(3);
    } else {
      continueMenu.style.opacity = '0';
    }

    // 2d. Beat 3: Subtle animated row hover/selection highlight on top plan row
    const plansOp = screenOps['img-plans'] || 0;
    const planHiIn = easeOutCubic(invLerp(16.65, 17.00, t));
    const planHiOut = 1 - easeInOutCubic(invLerp(20.15, 20.55, t));
    planRowHighlight.setAttribute('opacity', (plansOp * planHiIn * planHiOut).toFixed(4));

    // 2e. Beat 4: Task #T-2 checkbox green check-off + soft glow
    const tasksOp = screenOps['img-tasks'] || 0;
    const checkIn = easeOutCubic(invLerp(22.25, 22.55, t));
    const checkOut = 1 - easeInOutCubic(invLerp(25.25, 25.65, t));
    const checkOp = clamp(tasksOp * checkIn * checkOut, 0, 1);
    taskCheckGroup.setAttribute('opacity', checkOp.toFixed(4));
    if (checkOp > 0.001) {
      const haloR = lerp(10, 17, easeOutCubic(invLerp(22.25, 22.75, t))) + 1.2 * Math.sin((t - 22.5) * 4.5);
      taskCheckHalo.setAttribute('r', haloR.toFixed(2));
    }

    // 2f. Beat 6: Mac-to-Phone backdrop dim/blur + sleek iPhone slide-in from right
    const bgDimP = easeInOutCubic(invLerp(32.85, 33.75, t));
    if (bgDimP > 0.001) {
      const blurPx = lerp(0, 4.5, bgDimP);
      const bright = lerp(1.0, 0.44, bgDimP);
      screensLayer.style.filter = \`blur(\${blurPx.toFixed(2)}px) brightness(\${bright.toFixed(3)})\`;
    } else {
      screensLayer.style.filter = 'none';
    }

    const phoneIn = easeOutCubic(invLerp(33.00, 34.05, t));
    const phoneOp = clamp(invLerp(33.00, 33.45, t), 0, 1);
    if (phoneOp > 0.001) {
      const slideX = lerp(490, 0, phoneIn);
      phoneStage.style.opacity = phoneOp.toFixed(4);
      phoneStage.style.transform = \`translateX(\${slideX.toFixed(2)}px)\`;
    } else {
      phoneStage.style.opacity = '0';
    }

    // 3. Camera transform
    const cam = getCamera(t);
    cameraEl.style.transform = \`translate(\${cam.tx.toFixed(2)}px, \${cam.ty.toFixed(2)}px) scale(\${cam.scale.toFixed(4)})\`;

    // 4. Cursor + click press scale
    const cur = getCursor(t);
    let pressScale = 1.0;
    for (const [ct] of clicks) {
      const dt = t - ct;
      if (dt >= -0.05 && dt <= 0.16) {
        if (dt < 0.04) {
          pressScale = lerp(1.0, 0.84, invLerp(-0.05, 0.04, dt));
        } else {
          pressScale = lerp(0.84, 1.0, easeOutCubic(invLerp(0.04, 0.16, dt)));
        }
      }
    }
    cursorGroup.setAttribute(
      'transform',
      \`translate(\${cur.x.toFixed(2)}, \${cur.y.toFixed(2)}) scale(\${pressScale.toFixed(3)})\`
    );

    // 5. Click ripples
    let ripplesHtml = '';
    for (const [ct, cx, cy] of clicks) {
      const dt = t - ct;
      if (dt >= 0 && dt <= 0.65) {
        const p1 = easeOutCubic(invLerp(0, 0.55, dt));
        const r1 = lerp(6, 36, p1);
        const op1 = (1 - p1) * 0.85;

        const p2 = easeOutCubic(invLerp(0.08, 0.65, dt));
        const r2 = lerp(4, 26, p2);
        const op2 = (1 - p2) * 0.55;

        ripplesHtml += \`<circle cx="\${cx}" cy="\${cy}" r="\${r1.toFixed(2)}" fill="rgba(236,72,153,\${(op1 * 0.22).toFixed(3)})" stroke="#ec4899" stroke-width="2.4" opacity="\${op1.toFixed(3)}" />\`;
        if (dt >= 0.08) {
          ripplesHtml += \`<circle cx="\${cx}" cy="\${cy}" r="\${r2.toFixed(2)}" fill="none" stroke="#f97316" stroke-width="1.8" opacity="\${op2.toFixed(3)}" />\`;
        }
      }
    }
    ripplesLayer.innerHTML = ripplesHtml;

    // 6. Active beat (highlight ring + callout card + curved arrow)
    const beat = beats.find((b) => t >= b.ringStart && t <= b.fadeOutEnd);
    if (!beat) {
      ringGroup.setAttribute('opacity', '0');
      arrowGroup.setAttribute('opacity', '0');
      calloutEl.style.opacity = '0';
      return;
    }

    const fadeOut = 1 - easeInOutCubic(invLerp(beat.fadeOutStart, beat.fadeOutEnd, t));

    // Highlight ring draw-on
    const dStr = roundedRectPath(beat.ring.x, beat.ring.y, beat.ring.w, beat.ring.h, beat.ring.rx);
    ringGlowPath.setAttribute('d', dStr);
    ringMainPath.setAttribute('d', dStr);
    const totalLen = ringMainPath.getTotalLength();
    const drawP = easeOutCubic(invLerp(beat.ringStart, beat.ringDrawEnd, t));
    const dashOffset = totalLen * (1 - drawP);

    ringMainPath.style.strokeDasharray = \`\${totalLen.toFixed(1)}\`;
    ringMainPath.style.strokeDashoffset = \`\${dashOffset.toFixed(1)}\`;
    ringGlowPath.style.strokeDasharray = \`\${totalLen.toFixed(1)}\`;
    ringGlowPath.style.strokeDashoffset = \`\${dashOffset.toFixed(1)}\`;
    const pulse = 1 + 0.08 * Math.sin((t - beat.ringDrawEnd) * 4.5);
    ringGroup.setAttribute('opacity', (fadeOut * clamp(drawP * 3, 0, 1)).toFixed(4));
    ringGlowPath.setAttribute('opacity', (0.48 * pulse).toFixed(3));

    // Callout card
    const beatKey = beat.step + ':' + beat.title;
    if (activeBeatKey !== beatKey) {
      activeBeatKey = beatKey;
      calloutStep.textContent = beat.step;
      calloutTitle.textContent = beat.title;
      calloutBody.textContent = beat.body;
      calloutEl.style.left = \`\${beat.card.x}px\`;
      calloutEl.style.top = \`\${beat.card.y}px\`;
      calloutEl.style.width = \`\${beat.card.w}px\`;
    }

    const cardIn = invLerp(beat.cardStart, beat.cardInEnd, t);
    const cardScale = lerp(0.92, 1.0, easeOutBack(cardIn));
    const cardY = lerp(12, 0, easeOutCubic(cardIn));
    const cardOp = clamp(easeOutCubic(cardIn) * fadeOut, 0, 1);
    calloutEl.style.opacity = cardOp.toFixed(4);
    calloutEl.style.transform = \`translateY(\${cardY.toFixed(2)}px) scale(\${cardScale.toFixed(4)})\`;

    // Curved screen-space arrow from exact card edge to world-space ring edge
    const arrowIn = easeOutCubic(invLerp(beat.cardStart + 0.12, beat.cardInEnd + 0.25, t));
    if (arrowIn <= 0.001) {
      arrowGroup.setAttribute('opacity', '0');
    } else {
      const cardRect = calloutEl.getBoundingClientRect();
      let p0;
      if (beat.arrowEdge === 'left') {
        p0 = { x: cardRect.left, y: cardRect.top + (beat.arrowOffsetY || cardRect.height / 2) };
      } else if (beat.arrowEdge === 'right') {
        p0 = { x: cardRect.right, y: cardRect.top + (beat.arrowOffsetY || cardRect.height / 2) };
      } else {
        p0 = {
          x: beat.card.x + (beat.arrowOffsetX || beat.card.w / 2),
          y: beat.arrowEdge === 'top' ? cardRect.top : cardRect.bottom,
        };
      }
      const p2 = worldToScreen(beat.arrowToWorld, cam);
      const midX = (p0.x + p2.x) / 2 + beat.arrowBend.dx;
      const midY = (p0.y + p2.y) / 2 + beat.arrowBend.dy;
      const p1 = { x: midX, y: midY };

      const arrowD = \`M \${p0.x.toFixed(1)} \${p0.y.toFixed(1)} Q \${p1.x.toFixed(1)} \${p1.y.toFixed(1)} \${p2.x.toFixed(1)} \${p2.y.toFixed(1)}\`;
      arrowPath.setAttribute('d', arrowD);
      const aLen = arrowPath.getTotalLength();
      arrowPath.style.strokeDasharray = \`\${aLen.toFixed(1)}\`;
      arrowPath.style.strokeDashoffset = \`\${(aLen * (1 - arrowIn)).toFixed(1)}\`;

      arrowDot.setAttribute('cx', p0.x.toFixed(1));
      arrowDot.setAttribute('cy', p0.y.toFixed(1));

      const tip = quadPoint(p0, p1, p2, arrowIn);
      const tan = quadTangent(p0, p1, p2, arrowIn);
      const angle = Math.atan2(tan.y, tan.x);
      const headLen = 12;
      const spread = 0.48;
      const h1x = tip.x - headLen * Math.cos(angle - spread);
      const h1y = tip.y - headLen * Math.sin(angle - spread);
      const h2x = tip.x - headLen * Math.cos(angle + spread);
      const h2y = tip.y - headLen * Math.sin(angle + spread);
      arrowHead.setAttribute(
        'd',
        \`M \${h1x.toFixed(1)} \${h1y.toFixed(1)} L \${tip.x.toFixed(1)} \${tip.y.toFixed(1)} L \${h2x.toFixed(1)} \${h2y.toFixed(1)}\`
      );
      arrowHead.setAttribute('opacity', clamp(arrowIn * 2.5, 0, 1).toFixed(3));
      arrowGroup.setAttribute('opacity', fadeOut.toFixed(4));
    }
  };
})();
</script>
</body>
</html>`;
}

async function main() {
  const images = {
    home: loadImageDataUri('home-v4.webp'),
    chat: loadImageDataUri('chat-workspace-v4.webp'),
    plans: loadImageDataUri('plans-v4.webp'),
    tasks: loadImageDataUri('tasks-v4.webp'),
    agents: loadImageDataUri('agents-v4.webp'),
    phone: loadImageDataUri('agents-phone-v4.webp'),
  };

  const browser = await chromium.launch({ headless: true });
  const page = await browser.newPage({
    viewport: { width: WIDTH, height: HEIGHT },
    deviceScaleFactor: 1,
  });

  await page.setContent(buildHtml(images), { waitUntil: 'load' });
  await page.evaluate(async () => {
    const imgs = Array.from(document.querySelectorAll('img'));
    await Promise.all(imgs.map((img) => img.decode().catch(() => {})));
  });

  if (IS_PREVIEW) {
    fs.mkdirSync(PREVIEW_DIR, { recursive: true });
    for (const t of PREVIEW_TIMES) {
      await page.evaluate((sec) => window.renderFrame(sec), t);
      const outFile = path.join(PREVIEW_DIR, `verify-${t.toFixed(1)}s.png`);
      await page.screenshot({ path: outFile, type: 'png' });
      console.log(`Saved preview frame: ${outFile}`);
    }
    await browser.close();
    return;
  }

  fs.mkdirSync(path.dirname(OUTPUT_MP4), { recursive: true });

  const ffmpeg = spawn('/opt/homebrew/bin/ffmpeg', [
    '-y',
    '-framerate', String(FPS),
    '-f', 'image2pipe',
    '-vcodec', 'png',
    '-i', '-',
    '-c:v', 'libx264',
    '-profile:v', 'high',
    '-level', '4.0',
    '-pix_fmt', 'yuv420p',
    '-preset', 'slow',
    '-crf', '24',
    '-movflags', '+faststart',
    OUTPUT_MP4,
  ], {
    stdio: ['pipe', 'inherit', 'pipe'],
  });

  let stderrBuf = '';
  ffmpeg.stderr.on('data', (chunk) => {
    stderrBuf += chunk.toString();
  });

  const ffmpegDone = new Promise((resolve, reject) => {
    ffmpeg.on('error', reject);
    ffmpeg.on('close', (code) => {
      if (code === 0) resolve();
      else reject(new Error(`ffmpeg exited with code ${code}:\n${stderrBuf.slice(-1500)}`));
    });
  });

  const t0 = Date.now();
  for (let frame = 0; frame < TOTAL_FRAMES; frame++) {
    const t = frame / FPS;
    await page.evaluate((sec) => window.renderFrame(sec), t);
    const png = await page.screenshot({ type: 'png' });
    if (!ffmpeg.stdin.write(png)) {
      await new Promise((resolve) => ffmpeg.stdin.once('drain', resolve));
    }
    if ((frame + 1) % 150 === 0 || frame === TOTAL_FRAMES - 1) {
      const elapsed = ((Date.now() - t0) / 1000).toFixed(1);
      console.log(`Rendered ${frame + 1}/${TOTAL_FRAMES} frames (${elapsed}s)`);
    }
  }

  ffmpeg.stdin.end();
  await ffmpegDone;
  await browser.close();

  const stat = fs.statSync(OUTPUT_MP4);
  console.log(`Done: ${OUTPUT_MP4} (${(stat.size / (1024 * 1024)).toFixed(2)} MB)`);
}

main().catch((err) => {
  console.error(err);
  process.exit(1);
});
