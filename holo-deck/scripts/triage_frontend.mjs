#!/usr/bin/env node
// P12 frontend triage: full app in headless Chromium with GPU, capture ALL console
// errors + pageerrors, then probe key DOM/UI states. Read-only against engine.
import { chromium } from 'playwright';

const url = 'http://127.0.0.1:5177/';
const browser = await chromium.launch({ headless: true, args: ['--use-gl=angle', '--use-angle=gl', '--ignore-gpu-blocklist', '--enable-unsafe-swiftshader'] });
const page = await browser.newPage({ viewport: { width: 1280, height: 800 } });

const consoleErrors = [];
const pageErrors = [];
const failedReqs = [];
page.on('console', m => { if (m.type() === 'error') consoleErrors.push(m.text().slice(0, 300)); });
page.on('pageerror', e => pageErrors.push(String(e).slice(0, 300)));
page.on('requestfailed', r => failedReqs.push(`${r.method()} ${r.url().slice(0, 90)} :: ${r.failure()?.errorText}`));

await page.goto(url, { waitUntil: 'networkidle' });
await page.waitForTimeout(9500); // boot ~2.2s + settle

// boot done? canvas alive? HUD present?
const probe = await page.evaluate(() => {
  const $ = s => document.querySelector(s);
  const canvases = [...document.querySelectorAll('canvas')];
  return {
    title: document.title,
    bodyText: document.body.innerText.slice(0, 500),
    bootGone: !$('.boot'),
    canvasCount: canvases.length,
    canvasSize: canvases.map(c => `${c.width}x${c.height}`),
    hud: !!$('.hud'),
    topbar: !!document.querySelector('.hud .mono') || !!$('.hud'),
    optionsOpen: !!$('.options'),
    rootChildren: document.getElementById('root')?.childElementCount,
  };
});

// WebGL context loss?
const ctxLost = await page.evaluate(() => {
  const c = document.querySelector('canvas');
  if (!c) return 'no-canvas';
  const gl = c.getContext('webgl2') || c.getContext('webgl');
  return gl ? 'ctx-ok' : 'CTX-LOST';
});

// sleep ticker firing? (P11a idle timer)
const storeState = await page.evaluate(() => {
  const h = window.__HOLO_DEBUG__; // if exposed
  return h ? JSON.stringify(h).slice(0, 400) : 'no-debug-hook';
});

console.log(JSON.stringify({ probe, ctxLost, storeState, consoleErrors: consoleErrors.slice(0, 12), pageErrors: pageErrors.slice(0, 6), failedReqs: failedReqs.slice(0, 8) }, null, 2));
await browser.close();
