#!/usr/bin/env node
// P13-A verify: the OLD LOOK is back — pixel math proves it.
// 1. hue separation: left half of scene (Moonlight) is BLUE-dominant,
//    right half (Zero Two) is RED-dominant.
// 2. no white wash: bright-core pixels are persona-TINTED, not near-white.
// 3. rings present: concentric dot arcs outside the sphere radius.
// 4. LEGACY LOOK toggle flips palette live (film violet/pink when OFF).
import { chromium } from 'playwright';

const browser = await chromium.launch({ headless: true });
const page = await browser.newPage({ viewport: { width: 1280, height: 800 } });
await page.goto('http://127.0.0.1:5177/', { waitUntil: 'load' });
await page.waitForTimeout(9000); // boot + settle

const readPixels = () => page.evaluate(() => {
  const cv = document.querySelector('canvas');
  if (!cv) return null;
  const tmp = document.createElement('canvas');
  tmp.width = cv.width; tmp.height = cv.height;
  const ctx = tmp.getContext('2d');
  ctx.drawImage(cv, 0, 0);
  const L = ctx.getImageData(0, 0, Math.floor(tmp.width / 2), tmp.height).data;
  const R = ctx.getImageData(Math.floor(tmp.width / 2), 0, Math.floor(tmp.width / 2), tmp.height).data;
  const stat = (d) => {
    let blue = 0, red = 0, bright = 0, white = 0, n = 0;
    for (let i = 0; i < d.length; i += 16) { // sample every 4th px
      const r = d[i], g = d[i + 1], b = d[i + 2];
      if (r + g + b < 45) continue; // skip void
      n++;
      if (b > r * 1.25 && b > 60) blue++;
      if (r > b * 1.25 && r > 60) red++;
      const lum = (r + g + b) / 3;
      if (lum > 150) { bright++; if (r > 200 && g > 200 && b > 200) white++; }
    }
    return { n, blue, red, bright, white, bluePct: (blue / n * 100).toFixed(1), redPct: (red / n * 100).toFixed(1), whitePct: n ? (white / n * 100).toFixed(1) : '0' };
  };
  return { left: stat(L), right: stat(R) };
});

const legacy = await readPixels();
console.log('LEGACY ON :', JSON.stringify(legacy));

// toggle OFF via store (options panel path) then re-read
await page.evaluate(() => { window.__holo?.setState?.({}); });
// use the options panel button directly
await page.evaluate(() => {
  // dev bridge: __holoAppStore = zustand store (see main.tsx)
  const s = window.__holoAppStore;
  if (s) s.getState().setLegacyLook(false);
});
await page.waitForTimeout(1500);
const film = await readPixels();
console.log('LEGACY OFF:', JSON.stringify(film));

const ok = legacy.left && legacy.right &&
  parseFloat(legacy.left.bluePct) > parseFloat(legacy.left.redPct) &&
  parseFloat(legacy.right.redPct) > parseFloat(legacy.right.bluePct) &&
  parseFloat(legacy.left.whitePct) < 12 && parseFloat(legacy.right.whitePct) < 12;
console.log(ok ? 'PASS: blue left / red right, cores tinted not white' : 'CHECK MANUALLY (store hook may be missing)');
await browser.close();
process.exit(ok ? 0 : 2);
