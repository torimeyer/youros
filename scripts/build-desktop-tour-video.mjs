#!/usr/bin/env node
/**
 * Deterministic 51-second (1530 frames @ 30fps, 1280x720) animated guided tutorial video
 * for https://getyouros.com/demo
 *
 * Usage:
 *   node scripts/build-desktop-tour-video.mjs              # render full 51s MP4
 *   node scripts/build-desktop-tour-video.mjs --preview    # render verification PNGs to /tmp/tour-v7-frames/
 */

import fs from 'node:fs';
import path from 'node:path';
import { spawn } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import { chromium } from '/Users/torimeyer/claude/torios/app/node_modules/playwright/index.mjs';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = path.resolve(__dirname, '..');
const APP_ASSETS_DIR = path.join(REPO_ROOT, 'marketing/getyouros/assets/app');
const OUTPUT_MP4 = path.join(REPO_ROOT, 'marketing/getyouros/assets/demo/youros-tour-v8.mp4');
const PREVIEW_DIR = '/tmp/tour-v8-frames';

const WIDTH = 1280;
const HEIGHT = 720;
const FPS = 30;
const DURATION = 51.0;
const TOTAL_FRAMES = Math.round(DURATION * FPS); // 1530 frames

const PREVIEW_TIMES = [3.0, 7.4, 13.2, 16.4, 18.6, 22.8, 28.0, 34.0, 40.0, 46.5];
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

  /* Beat 2c: Real switched Codex chat pane (exact middle column bounds: x 431..907, y 76..720) */
  #codex-chat-pane {
    position: absolute;
    left: 431px;
    top: 76px;
    width: 476px;
    height: 644px;
    background: #0c0f19;
    display: flex;
    flex-direction: column;
    opacity: 0;
    pointer-events: none;
    z-index: 10;
    overflow: hidden;
    will-change: opacity, transform;
  }
  .cc-header {
    display: flex;
    align-items: center;
    gap: 10px;
    padding: 13px 16px 12px 16px;
    border-bottom: 1px solid rgba(148, 163, 184, 0.14);
    background: rgba(12, 15, 25, 0.96);
    flex-shrink: 0;
  }
  .cc-model-pill {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    padding: 4px 10px;
    border-radius: 999px;
    font-size: 12px;
    font-weight: 600;
    color: #6ee7b7;
    background: rgba(16, 185, 129, 0.14);
    border: 1px solid rgba(52, 211, 153, 0.36);
    flex-shrink: 0;
  }
  .cc-header-meta {
    display: flex;
    flex-direction: column;
    min-width: 0;
  }
  .cc-title {
    font-size: 14px;
    font-weight: 650;
    color: #f8fafc;
    line-height: 1.25;
  }
  .cc-subtitle {
    font-size: 11.5px;
    color: #94a3b8;
    margin-top: 2px;
  }
  .cc-body {
    flex: 1;
    padding: 14px 16px 10px 16px;
    display: flex;
    flex-direction: column;
    gap: 12px;
    overflow: hidden;
  }
  .cc-handoff-banner {
    padding: 10px 12px;
    border-radius: 10px;
    background: rgba(30, 41, 59, 0.52);
    border: 1px solid rgba(148, 163, 184, 0.2);
    font-size: 12px;
    line-height: 1.42;
    color: #cbd5e1;
  }
  .cc-handoff-label {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    font-size: 11px;
    font-weight: 650;
    color: #fcd34d;
    margin-bottom: 4px;
  }
  .cc-msg-user {
    align-self: flex-end;
    max-width: 88%;
    padding: 11px 14px;
    border-radius: 14px;
    background: #172554;
    border: 1px solid rgba(96, 165, 250, 0.32);
    color: #f1f5f9;
    font-size: 13px;
    line-height: 1.45;
    opacity: 0;
    transform: translateY(10px);
  }
  .cc-msg-user-label {
    display: block;
    font-size: 10.5px;
    font-weight: 600;
    color: #93c5fd;
    margin-bottom: 3px;
  }
  .cc-msg-codex {
    align-self: flex-start;
    max-width: 94%;
    padding: 2px 2px;
    color: #e2e8f0;
    font-size: 13px;
    line-height: 1.48;
    opacity: 0;
    transform: translateY(8px);
  }
  .cc-msg-codex-head {
    display: flex;
    align-items: center;
    gap: 7px;
    font-size: 12px;
    font-weight: 650;
    color: #6ee7b7;
    margin-bottom: 5px;
  }
  .cc-status-chips {
    display: flex;
    flex-wrap: wrap;
    gap: 6px;
    margin-top: 8px;
  }
  .cc-chip {
    font-size: 11px;
    font-weight: 600;
    padding: 3px 8px;
    border-radius: 999px;
    color: #cbd5e1;
    background: rgba(30, 41, 59, 0.85);
    border: 1px solid rgba(148, 163, 184, 0.24);
  }
  .cc-composer-wrap {
    padding: 10px 16px 46px 16px;
    border-top: 1px solid rgba(148, 163, 184, 0.14);
    background: rgba(12, 15, 25, 0.98);
    flex-shrink: 0;
  }
  .cc-composer {
    display: flex;
    align-items: flex-end;
    gap: 10px;
    padding: 10px 12px;
    border-radius: 12px;
    background: #111827;
    border: 1px solid rgba(59, 130, 246, 0.48);
    box-shadow: 0 0 0 2px rgba(59, 130, 246, 0.14);
    min-height: 62px;
  }
  .cc-input-text {
    flex: 1;
    font-size: 13px;
    line-height: 1.42;
    color: #f8fafc;
    min-height: 38px;
  }
  .cc-placeholder {
    color: #64748b;
  }
  .cc-caret {
    display: inline-block;
    width: 2px;
    height: 14px;
    background: #60a5fa;
    vertical-align: -2px;
    margin-left: 1px;
  }
  .cc-send-btn {
    width: 32px;
    height: 32px;
    border-radius: 9px;
    background: #2563eb;
    color: #ffffff;
    display: flex;
    align-items: center;
    justify-content: center;
    font-size: 15px;
    font-weight: 700;
    flex-shrink: 0;
    box-shadow: 0 4px 12px rgba(37, 99, 235, 0.45);
  }

  /* Beat 6: Phone completion wrap-up card inside iPhone screen */
  #phone-handoff-card {
    position: absolute;
    left: 14px;
    right: 14px;
    top: 96px;
    padding: 12px 13px;
    border-radius: 16px;
    background: rgba(15, 23, 42, 0.97);
    border: 1.5px solid rgba(52, 211, 153, 0.55);
    box-shadow:
      0 18px 36px rgba(0, 0, 0, 0.72),
      0 0 0 1px rgba(16, 185, 129, 0.22),
      0 0 24px rgba(16, 185, 129, 0.16);
    color: #f8fafc;
    opacity: 0;
    transform: translateY(-10px);
    z-index: 6;
  }
  .phc-top {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    margin-bottom: 6px;
  }
  .phc-sender {
    display: flex;
    align-items: center;
    gap: 7px;
    font-size: 12px;
    font-weight: 700;
    color: #6ee7b7;
  }
  .phc-live-pill {
    font-size: 10.5px;
    font-weight: 700;
    padding: 2px 8px;
    border-radius: 999px;
    color: #ecfdf5;
    background: #059669;
  }
  .phc-title {
    font-size: 13.5px;
    font-weight: 700;
    color: #ffffff;
    margin-bottom: 4px;
  }
  .phc-body {
    font-size: 12px;
    line-height: 1.42;
    color: #cbd5e1;
  }
  .phc-pills {
    display: flex;
    flex-wrap: nowrap;
    gap: 5px;
    margin-top: 8px;
  }
  .phc-pill {
    font-size: 10px;
    font-weight: 600;
    padding: 2.5px 7px;
    border-radius: 999px;
    white-space: nowrap;
    color: #a7f3d0;
    background: rgba(16, 185, 129, 0.14);
    border: 1px solid rgba(52, 211, 153, 0.34);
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
      <img id="img-usage" class="screen-img" src="${images.usage}" alt="" />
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

    <!-- Beat 2c: Real switched Codex chat pane -->
    <div id="codex-chat-pane">
      <div class="cc-header">
        <span class="cc-model-pill"><span class="cm-dot cm-dot-codex"></span>Codex</span>
        <div class="cc-header-meta">
          <div class="cc-title">Build KeyCraft 65 keyboard studio</div>
          <div class="cc-subtitle">New chat · Continued from Claude · keycraft-65</div>
        </div>
      </div>
      <div class="cc-body">
        <div class="cc-handoff-banner">
          <div class="cc-handoff-label"><span class="cm-dot cm-dot-claude"></span>Context carried from Claude</div>
          <div>Built the KeyCraft 65 staggered layout and plate engraving preview. Next: centralized 48-combination pricing and contrast tests.</div>
        </div>
        <div class="cc-msg-user" id="cc-msg-user">
          <span class="cc-msg-user-label">You</span>
          Finish centralized build pricing, have Claude and Gemini review it, fix anything they catch, and deploy.
        </div>
        <div class="cc-msg-codex" id="cc-msg-codex">
          <div class="cc-msg-codex-head"><span class="cm-dot cm-dot-codex"></span>Codex</div>
          <div id="cc-codex-reply-text">On it. Finishing centralized 48-combination pricing now, then handing it to Claude and Gemini for review.</div>
          <div class="cc-status-chips">
            <span class="cc-chip">Pricing &amp; contrast</span>
            <span class="cc-chip">Claude + Gemini review</span>
            <span class="cc-chip">Auto-fix &amp; deploy</span>
          </div>
        </div>
      </div>
      <div class="cc-composer-wrap">
        <div class="cc-composer">
          <div class="cc-input-text" id="cc-input-text"><span class="cc-placeholder">Message Codex...</span></div>
          <div class="cc-send-btn" id="cc-send-btn">↑</div>
        </div>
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
          <div id="phone-handoff-card">
            <div class="phc-top">
              <span class="phc-sender"><span class="cm-dot cm-dot-codex"></span>Codex · KeyCraft 65</span>
              <span class="phc-live-pill">Live</span>
            </div>
            <div class="phc-title">KeyCraft 65 configurator shipped</div>
            <div class="phc-body">Claude and Gemini reviewed the changes and caught the colorway state-reset bug. I preserved plate engraving, verified all 48 build combinations, and deployed KeyCraft 65 live.</div>
            <div class="phc-pills">
              <span class="phc-pill">✓ Claude reviewed</span>
              <span class="phc-pill">✓ Gemini reviewed</span>
              <span class="phc-pill">✓ Deployed</span>
            </div>
          </div>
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
      <span class="step-pill" id="callout-step">1 / 7</span>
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
    { id: 'img-chat', start: 6.0, end: 19.8 },
    { id: 'img-plans', start: 19.8, end: 25.3 },
    { id: 'img-tasks', start: 25.3, end: 30.3 },
    { id: 'img-agents', start: 30.3, end: 37.3 },
    { id: 'img-usage', start: 37.3, end: 51.5 },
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

    // Beat 2b (10.5s - 13.55s): Glide camera toward Continue with Claude + lift cleanly above y = 615
    [11.7, 1.08, 520, 610, 500, 496, 102],
    [13.4, 1.08, 520, 610, 500, 496, 102],

    // Beat 2c (13.55s - 19.8s): Pull cleanly to full switched Codex chat pane (header at y=0, composer above y=605)
    [14.1, 1.00, 640, 436, 640, 360, 76],
    [19.1, 1.00, 640, 436, 640, 360, 76],
    [19.75,1.00, 640, 360, 640, 360, 0],

    // Beat 3 (19.8s - 25.3s): Plans & shared memory
    [20.1, 1.01, 680, 440, 670, 430, 12],
    [21.3, 1.06, 695, 445, 675, 425, 24],
    [24.5, 1.08, 715, 438, 685, 420, 28],
    [25.25,1.00, 640, 360, 640, 360, 0],

    // Beat 4 (25.3s - 30.3s): Shared Tasks + live check-off
    [25.6, 1.01, 680, 420, 670, 415, 0],
    [26.7, 1.06, 690, 425, 675, 415, 12],
    [29.5, 1.08, 710, 415, 685, 405, 16],
    [30.25,1.00, 640, 360, 640, 360, 0],

    // Beat 5 (30.3s - 37.3s): Parallel Agents + Review Gate (lift active agent card cleanly above y = 615)
    [30.6, 1.01, 720, 560, 700, 502, 52],
    [31.8, 1.05, 735, 570, 705, 480, 82],
    [36.4, 1.07, 755, 565, 715, 472, 86],
    [37.25,1.00, 640, 360, 640, 360, 0],

    // Beat 6 (37.3s - 42.3s): Plans & Usage in one place (keep AI Plan Limits card cleanly above y = 615)
    [37.6, 1.01, 740, 420, 730, 415, 0],
    [38.7, 1.05, 750, 425, 735, 410, 14],
    [41.5, 1.06, 765, 420, 745, 405, 16],

    // Beat 7 (42.3s - 51.0s): Mac-to-Phone Handoff Finale (return to 1.0x framing so iPhone sits crisply on right)
    [42.45,1.00, 640, 360, 640, 360, 0],
    [51.0, 1.00, 640, 360, 640, 360, 0],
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

    // Beat 2b: Open checklist -> Continue with Claude -> pop menu -> click Continue with Codex
    [10.50,12.10,1035, 395, 810, 480, 670, 610, 590, 664],
    [12.10,12.50,590, 664, 590, 664, 590, 664, 590, 664],
    [12.50,13.20,590, 664, 596, 628, 604, 596, 610, 578],
    [13.20,13.55,610, 578, 610, 578, 610, 578, 610, 578],

    // Beat 2c: Glide into Codex composer -> click & type prompt -> click Send -> sidebar Plans
    [13.55,14.10,610, 578, 602, 598, 596, 618, 592, 632],
    [14.10,17.05,592, 632, 612, 634, 635, 636, 655, 636],
    [17.05,17.50,655, 636, 725, 636, 800, 637, 863, 638],
    [17.50,18.95,863, 638, 863, 638, 863, 638, 863, 638],
    [18.95,19.75,863, 638, 560, 520, 260, 355, 85,  254],

    // Beat 3: Sidebar Plans -> top plan row -> gentle hover scan -> sidebar Tasks
    [19.75,20.10,85,  254, 85,  254, 85,  254, 85,  254],
    [20.10,21.05,85,  254, 210, 290, 310, 370, 410, 414],
    [21.05,24.35,410, 414, 445, 414, 485, 414, 520, 414],
    [24.35,25.20,520, 414, 310, 380, 175, 320, 85,  292],

    // Beat 4: Sidebar Tasks -> click #T-2 checkbox -> step aside so green check glows -> sidebar Agents
    [25.20,25.60,85,  292, 85,  292, 85,  292, 85,  292],
    [25.60,26.50,85,  292, 145, 345, 198, 402, 245, 429],
    [26.50,26.95,245, 429, 245, 429, 245, 429, 245, 429],
    [26.95,29.35,245, 429, 290, 429, 345, 428, 395, 428],
    [29.35,30.20,395, 428, 250, 390, 155, 350, 85,  330],

    // Beat 5: Sidebar Agents -> Active running agent card -> gentle scan across card -> sidebar Usage
    [30.20,30.65,85,  330, 85,  330, 85,  330, 85,  330],
    [30.65,31.55,85,  330, 220, 400, 370, 520, 520, 558],
    [31.55,36.45,520, 558, 600, 556, 680, 552, 748, 550],
    [36.45,37.25,748, 550, 520, 550, 260, 550, 85,  550],

    // Beat 6: Sidebar Usage -> AI Plan Limits cards -> gentle scan across Claude, Codex, Gemini
    [37.25,37.60,85,  550, 85,  550, 85,  550, 85,  550],
    [37.60,38.50,85,  550, 190, 515, 320, 465, 440, 445],
    [38.50,41.80,440, 445, 550, 445, 670, 445, 780, 445],

    // Beat 7: Glide cleanly onto finished review card inside iPhone frame -> click -> step to bottom-right edge
    [41.80,42.85,780, 445, 780, 390, 790, 340, 795, 310],
    [42.85,43.85,795, 310, 860, 275, 940, 275, 1020, 282],
    [43.85,44.35,1020, 282, 1020, 282, 1020, 282, 1020, 282],
    [44.35,51.00,1020, 282, 1075, 286, 1125, 290, 1164, 294],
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
    [14.15, 592, 632],  // Focus Codex composer
    [17.55, 863, 638],  // Send multi-AI review prompt
    [19.75, 85,  254],  // Sidebar Plans
    [21.10, 410, 414],  // Top plan row
    [25.25, 85,  292],  // Sidebar Tasks
    [26.55, 245, 429],  // Task #T-2 checkbox
    [30.25, 85,  330],  // Sidebar Agents
    [31.60, 520, 558],  // Running agent card
    [37.25, 85,  550],  // Sidebar Usage
    [38.55, 440, 445],  // AI Plan Limits card
    [43.90, 1020, 282],  // Finished review wrap-up inside iPhone frame
  ];

  // Tutorial beats: ring (world coords), callout (screen coords), arrow (auto-anchored flush on card edge -> world target)
  const beats = [
    {
      step: '1 / 7',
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
      step: '2 / 7',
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
      step: '2 / 7',
      title: 'Continue with another AI',
      body: 'Hand off to Codex with your recent messages. The original Claude chat stays put.',
      ringStart: 12.20, ringDrawEnd: 12.75, fadeOutStart: 13.48, fadeOutEnd: 13.78,
      cardStart: 12.28, cardInEnd: 12.70,
      ring: { x: 443, y: 643, w: 168, h: 41, rx: 10 },
      card: { x: 710, y: 244, w: 468 },
      arrowEdge: 'bottom',
      arrowOffsetX: 90,
      arrowToWorld: { x: 615, y: 648 },
      arrowBend: { dx: 25, dy: 45 },
    },
    {
      step: '2 / 7',
      title: 'Multi-AI review & deploy',
      body: 'Codex opens with your context ready. Tell it to have Claude and Gemini review, fix what they catch, and deploy.',
      ringStart: 14.00, ringDrawEnd: 14.60, fadeOutStart: 18.85, fadeOutEnd: 19.25,
      cardStart: 14.08, cardInEnd: 14.50,
      ring: { x: 435, y: 80, w: 468, h: 604, rx: 12 },
      card: { x: 944, y: 126, w: 316 },
      arrowEdge: 'left',
      arrowOffsetY: 66,
      arrowToWorld: { x: 904, y: 268 },
      arrowBend: { dx: 0, dy: -6 },
    },
    {
      step: '3 / 7',
      title: 'Plans and memory that stick',
      body: 'Use /plan to Approve, Revise, or Reject before bigger changes. Plans and memory stay saved locally.',
      ringStart: 21.15, ringDrawEnd: 21.80, fadeOutStart: 24.50, fadeOutEnd: 24.90,
      cardStart: 21.25, cardInEnd: 21.70,
      ring: { x: 222, y: 382, w: 1036, h: 204, rx: 12 },
      card: { x: 716, y: 118, w: 504 },
      arrowEdge: 'bottom',
      arrowOffsetX: 205,
      arrowToWorld: { x: 785, y: 380 },
      arrowBend: { dx: -50, dy: 28 },
    },
    {
      step: '4 / 7',
      title: 'One shared task list',
      body: 'Every chat and agent works from the same local task list on your computer.',
      ringStart: 26.60, ringDrawEnd: 27.25, fadeOutStart: 29.50, fadeOutEnd: 29.90,
      cardStart: 26.70, cardInEnd: 27.15,
      ring: { x: 220, y: 298, w: 1026, h: 266, rx: 12 },
      card: { x: 734, y: 98, w: 486 },
      arrowEdge: 'bottom',
      arrowOffsetX: 205,
      arrowToWorld: { x: 805, y: 296 },
      arrowBend: { dx: -45, dy: 24 },
    },
    {
      step: '5 / 7',
      title: 'Parallel agents + Review Gate',
      body: 'File-editing agents work in their own copy of your project. Turn on Review Gate for a second AI check before merge.',
      ringStart: 31.65, ringDrawEnd: 32.30, fadeOutStart: 36.40, fadeOutEnd: 36.90,
      cardStart: 31.75, cardInEnd: 32.20,
      ring: { x: 220, y: 508, w: 1036, h: 152, rx: 12 },
      card: { x: 714, y: 146, w: 506 },
      arrowEdge: 'bottom',
      arrowOffsetX: 210,
      arrowToWorld: { x: 805, y: 506 },
      arrowBend: { dx: -55, dy: 30 },
    },
    {
      step: '6 / 7',
      title: 'See your AI usage',
      body: 'See Claude and Codex limits, plus usage across all three AIs on your computer, with paid API fallback off by default.',
      ringStart: 38.60, ringDrawEnd: 39.25, fadeOutStart: 41.55, fadeOutEnd: 41.95,
      cardStart: 38.70, cardInEnd: 39.15,
      ring: { x: 252, y: 298, w: 1000, h: 276, rx: 14 },
      card: { x: 686, y: 88, w: 540 },
      arrowEdge: 'bottom',
      arrowOffsetX: 230,
      arrowToWorld: { x: 840, y: 296 },
      arrowBend: { dx: -35, dy: 24 },
    },
    {
      step: '7 / 7',
      title: 'Check in from your phone',
      body: 'See finished reviews, fixes, and live deploys right from your phone over Tailscale (mobile web today, iPhone app in TestFlight).',
      ringStart: 43.95, ringDrawEnd: 44.60, fadeOutStart: 50.35, fadeOutEnd: 50.90,
      cardStart: 44.05, cardInEnd: 44.50,
      ring: { x: 843, y: 147, w: 356, h: 164, rx: 18 },
      card: { x: 72, y: 176, w: 500 },
      arrowEdge: 'right',
      arrowOffsetY: 88,
      arrowToWorld: { x: 840, y: 230 },
      arrowBend: { dx: 0, dy: -22 },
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
  const codexChatPane = document.getElementById('codex-chat-pane');
  const ccInputText = document.getElementById('cc-input-text');
  const ccSendBtn = document.getElementById('cc-send-btn');
  const ccMsgUser = document.getElementById('cc-msg-user');
  const ccMsgCodex = document.getElementById('cc-msg-codex');
  const phoneStage = document.getElementById('phone-stage');
  const phoneHandoffCard = document.getElementById('phone-handoff-card');
  const planRowHighlight = document.getElementById('plan-row-highlight');

  const CODEX_PROMPT = 'Finish centralized build pricing, have Claude and Gemini review it, fix anything they catch, and deploy.';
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
    const menuOut = 1 - easeInOutCubic(invLerp(13.42, 13.68, t));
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

    // 2c-ii. Beat 2c: Real switched Codex chat pane + live typing + send + reply
    const codexPaneIn = easeOutCubic(invLerp(13.48, 13.92, t));
    const codexPaneOp = clamp(codexPaneIn * chatOp, 0, 1);
    if (codexPaneOp > 0.001) {
      codexChatPane.style.opacity = codexPaneOp.toFixed(4);
      codexChatPane.style.transform = \`translateY(\${lerp(14, 0, codexPaneIn).toFixed(2)}px)\`;

      const sent = t >= 17.56;
      if (!sent) {
        const typeP = invLerp(14.20, 17.10, t);
        const count = Math.floor(typeP * CODEX_PROMPT.length);
        const caretOn = Math.floor(t * 2.5) % 2 === 0;
        const caretHtml = t >= 14.12 && caretOn ? '<span class="cc-caret"></span>' : '';
        if (count === 0) {
          ccInputText.innerHTML = (t >= 14.12 ? caretHtml : '') + '<span class="cc-placeholder">Message Codex...</span>';
        } else {
          ccInputText.innerHTML = CODEX_PROMPT.slice(0, count) + caretHtml;
        }
        const sendHover = easeOutCubic(invLerp(17.18, 17.48, t));
        ccSendBtn.style.transform = \`scale(\${lerp(1.0, 1.08, sendHover).toFixed(3)})\`;
        ccSendBtn.style.background = sendHover > 0.4 ? '#3b82f6' : '#2563eb';
      } else {
        ccInputText.innerHTML = '<span class="cc-placeholder">Message Codex...</span>';
        ccSendBtn.style.transform = 'scale(1)';
        ccSendBtn.style.background = '#2563eb';
      }

      const userMsgIn = easeOutCubic(invLerp(17.56, 17.90, t));
      ccMsgUser.style.opacity = userMsgIn.toFixed(4);
      ccMsgUser.style.transform = \`translateY(\${lerp(12, 0, userMsgIn).toFixed(2)}px)\`;

      const codexMsgIn = easeOutCubic(invLerp(17.98, 18.42, t));
      ccMsgCodex.style.opacity = codexMsgIn.toFixed(4);
      ccMsgCodex.style.transform = \`translateY(\${lerp(10, 0, codexMsgIn).toFixed(2)}px)\`;
    } else {
      codexChatPane.style.opacity = '0';
    }

    // 2d. Beat 3: Subtle animated row hover/selection highlight on top plan row
    const plansOp = screenOps['img-plans'] || 0;
    const planHiIn = easeOutCubic(invLerp(20.95, 21.30, t));
    const planHiOut = 1 - easeInOutCubic(invLerp(24.45, 24.85, t));
    planRowHighlight.setAttribute('opacity', (plansOp * planHiIn * planHiOut).toFixed(4));

    // 2e. Beat 4: Task #T-2 checkbox green check-off + soft glow
    const tasksOp = screenOps['img-tasks'] || 0;
    const checkIn = easeOutCubic(invLerp(26.55, 26.85, t));
    const checkOut = 1 - easeInOutCubic(invLerp(29.55, 29.95, t));
    const checkOp = clamp(tasksOp * checkIn * checkOut, 0, 1);
    taskCheckGroup.setAttribute('opacity', checkOp.toFixed(4));
    if (checkOp > 0.001) {
      const haloR = lerp(10, 17, easeOutCubic(invLerp(26.55, 27.05, t))) + 1.2 * Math.sin((t - 26.8) * 4.5);
      taskCheckHalo.setAttribute('r', haloR.toFixed(2));
    }

    // 2f. Beat 7: Mac-to-Phone backdrop dim/blur + sleek iPhone slide-in + finished review card
    const bgDimP = easeInOutCubic(invLerp(42.15, 43.05, t));
    if (bgDimP > 0.001) {
      const blurPx = lerp(0, 4.5, bgDimP);
      const bright = lerp(1.0, 0.44, bgDimP);
      screensLayer.style.filter = \`blur(\${blurPx.toFixed(2)}px) brightness(\${bright.toFixed(3)})\`;
    } else {
      screensLayer.style.filter = 'none';
    }

    const phoneIn = easeOutCubic(invLerp(42.30, 43.35, t));
    const phoneOp = clamp(invLerp(42.30, 42.75, t), 0, 1);
    if (phoneOp > 0.001) {
      const slideX = lerp(490, 0, phoneIn);
      phoneStage.style.opacity = phoneOp.toFixed(4);
      phoneStage.style.transform = \`translateX(\${slideX.toFixed(2)}px)\`;

      const cardSlide = easeOutBack(invLerp(43.45, 44.05, t));
      const cardOp = clamp(invLerp(43.45, 43.80, t), 0, 1);
      phoneHandoffCard.style.opacity = cardOp.toFixed(4);
      phoneHandoffCard.style.transform = \`translateY(\${lerp(-14, 0, clamp(cardSlide, 0, 1.04)).toFixed(2)}px)\`;
    } else {
      phoneStage.style.opacity = '0';
      phoneHandoffCard.style.opacity = '0';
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
    home: loadImageDataUri('dashboard-v6.webp'),
    chat: loadImageDataUri('chat-workspace-v6.webp'),
    plans: loadImageDataUri('plans-v6.webp'),
    tasks: loadImageDataUri('tasks-v6.webp'),
    agents: loadImageDataUri('agents-v6.webp'),
    usage: loadImageDataUri('usage-overview-v6.webp'),
    phone: loadImageDataUri('agents-phone-v6.webp'),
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
