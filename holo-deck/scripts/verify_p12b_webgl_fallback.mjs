#!/usr/bin/env node
// P12b: prove the WebGL-blocklisted fallback — launch Chromium with WebGL
// HARD-DISABLED (like Firefox AllowWebgl2:false), assert the app still boots
// to the ASCII avatar + live HUD with ZERO page errors.
import { chromium } from 'playwright';

const browser = await chromium.launch({
  headless: true,
  args: ['--disable-webgl', '--disable-webgl2', '--disable-3d-apis'],
});
const page = await browser.newPage({ viewport: { width: 1280, height: 800 } });
const pageErrors = [];
const consoleErrors = [];
page.on('pageerror', e => pageErrors.push(String(e).slice(0, 200)));
page.on('console', m => { if (m.type() === 'error') consoleErrors.push(m.text().slice(0, 200)); });

await page.goto('http://127.0.0.1:5177/', { waitUntil: 'load' });
await page.waitForTimeout(9000); // boot sequence + settle

const r = await page.evaluate(() => {
  const probe = s => !!document.querySelector(s);
  const gl = (() => { try { const c = document.createElement('canvas'); return !!(c.getContext('webgl2') || c.getContext('webgl')); } catch { return false; } })();
  const body = document.body.innerText;
  return {
    webglReallyOff: gl === false,
    bootGone: !probe('.boot'),
    hud: probe('.hud'),
    asciiVisible: body.includes('MEMORY') && body.includes('MOONLIGHT'),
    live: body.includes('LIVE') || body.includes('OBSERVER'),
    firstLines: body.split('\n').slice(0, 12).join(' | ').slice(0, 200),
  };
});

console.log(JSON.stringify({ ...r, pageErrors, consoleErrors: consoleErrors.slice(0, 5) }, null, 2));
await browser.close();
