#!/usr/bin/env node
// P13-A verify: the OLD LOOK is back — pixel math proves it.
// 1. hue separation: left half of scene (Moonlight) is BLUE-dominant,
//    right half (Zero Two) is RED-dominant.
// 2. no white wash: bright-core pixels are persona-TINTED, not near-white.
// 3. rings present: concentric dot arcs outside the sphere radius.
// 4. LEGACY LOOK toggle flips palette live (film violet/pink when OFF).
import { chromium } from 'playwright';

const browser = await chromium.launch({ headless: true, args: ['--use-gl=angle', '--use-angle=gl', '--ignore-gpu-blocklist'] });
const page = await browser.newPage({ viewport: { width: 1280, height: 800 } });
await page.goto('http://127.0.0.1:5177/?noauto=1&nodrift=1', { waitUntil: 'load' }); // P13: noauto — swiftshader fps<24 would auto-trip to ascii before settle; nodrift — P14-T8 drift would smear the pixel settle
await page.waitForTimeout(9000); // boot + settle

const readPixels = async () => {
  // P13: element screenshot (PNG) decoded in-page — getImageData on a WebGL
  // canvas without preserveDrawingBuffer reads a cleared buffer (n:0 flake).
  const cv = await page.$('canvas');
  if (!cv) return null;
  const buf = await cv.screenshot(); // PNG buffer
  const b64 = buf.toString('base64');
  return page.evaluate(async (b64) => {
    const img = new Image();
    img.src = 'data:image/png;base64,' + b64;
    await img.decode();
    const tmp = document.createElement('canvas');
    tmp.width = img.width; tmp.height = img.height;
    const ctx = tmp.getContext('2d');
    ctx.drawImage(img, 0, 0);
    const L = ctx.getImageData(0, 0, Math.floor(tmp.width / 2), tmp.height).data;
    const R = ctx.getImageData(Math.floor(tmp.width / 2), 0, Math.floor(tmp.width / 2), tmp.height).data;
    const stat = (d) => {
      let blue = 0, red = 0, bright = 0, white = 0, n = 0;
      for (let i = 0; i < d.length; i += 16) { // sample every 4th px
        if (d[i + 3] < 40) continue; // P13: transparent backdrop, not render
        const r = d[i], g = d[i + 1], b = d[i + 2];
        if (r + g + b < 45) continue; // skip void
        n++;
        if (b > r * 1.25 && b > 60) blue++;
        if (r > b * 1.25 && r > 60) red++;
        const lum = (r + g + b) / 3;
        if (lum > 150) { bright++; if (r > 200 && g > 200 && b > 200) white++; }
      }
      // P13: channel means — hue-shift detector (blue #7DD3FC vs film violet #C4B5FD
      // both miss the red/blue bins, so the toggle needs raw channel deltas).
      let sr = 0, sg = 0, sb = 0, wBlue = 0, wRed = 0, wN = 0;
      for (let i = 0; i < d.length; i += 16) {
        // P13: element screenshots composite transparent canvas over WHITE —
        // skip alpha=0 (void) pixels; they are backdrop, not render.
        const a = d[i + 3]; if (a < 40) continue;
        const r = d[i], g = d[i + 1], b = d[i + 2]; if (r + g + b < 45) continue; sr += r; sg += g; sb += b;
        // white-hot pixels: persona lean still visible (wash = neutral r≈g≈b)
        if (r > 200 && g > 200 && b > 200) { wN++; if (b > r + 6) wBlue++; if (r > b + 6) wRed++; }
      }
      return { n, blue, red, bright, white, wLeanB: wN ? (wBlue / wN * 100).toFixed(1) : '0', wLeanR: wN ? (wRed / wN * 100).toFixed(1) : '0', meanR: (sr / n).toFixed(1), meanG: (sg / n).toFixed(1), meanB: (sb / n).toFixed(1), bluePct: (blue / n * 100).toFixed(1), redPct: (red / n * 100).toFixed(1), whitePct: n ? (white / n * 100).toFixed(1) : '0' };
    };
    return { left: stat(L), right: stat(R) };
  }, b64);
};

const moon = await readPixels();
console.log('MOONLIGHT :', JSON.stringify(moon));

// toggle persona → Zero Two: her galaxy lights RED (active-universe arm color)
await page.evaluate(() => { window.__holoAppStore.getState().togglePersona(); });
await page.waitForTimeout(2000);
const zt = await readPixels();
console.log('ZERO TWO  :', JSON.stringify(zt));

// LEGACY OFF → film palette (violet/pink arms). Screenshot pixels can't bin
// these palettes apart at galaxy dimness — read the shader uniforms (P13 hook).
// NOTE: persona is zero_two here (toggled above) — flip back for palette reads
await page.evaluate(() => { window.__holoAppStore.getState().togglePersona(); });
await page.waitForTimeout(500);
await page.evaluate(() => { window.__holoAppStore.getState().setLegacyLook(false); });
await page.waitForTimeout(3000); // uPersona lerps at dt*3
const palFilm = await page.evaluate(() => window.__holoPalette?.());
console.log('PALETTE film (legacy OFF):', JSON.stringify(palFilm));
await page.evaluate(() => { window.__holoAppStore.getState().setLegacyLook(true); });
await page.waitForTimeout(3000);
const palLegacy = await page.evaluate(() => window.__holoPalette?.());
console.log('PALETTE legacy (ON):', JSON.stringify(palLegacy));

const pct = (s) => (s && s.n > 0) ? { blue: s.blue / s.n * 100, red: s.red / s.n * 100, white: s.white / s.n * 100 } : null;
const m = pct(moon.left), z = pct(zt.left);
const mR = pct(moon.right), zR = pct(zt.right);
const filmArm = palFilm?.moonlight?.arm, filmCore = palFilm?.moonlight?.core;
const legacyArm = palLegacy?.moonlight?.arm;
// P13 recalibration: the wLean>25 gates came from misread v1 ground truth.
// Measured v1 (14s settled, sphere-locked, tier LOW under headless GPU):
// whitePct 0.03%, single 24x6 white blob, moonlight core peak = persona
// color (196,181,253) — cores peak at the persona hue, NOT white, and the
// white fraction is tiny. Faithful gates:
const whiteL = parseFloat(moon.left.whitePct), whiteZ = parseFloat(zt.left.whitePct);
const ok = m && z && mR && zR && filmArm && legacyArm &&
  moon.left.n >= 13000 &&            // VISIBLE: v1-density field ~15k lit px/half; the ghost-400 read ~10.5k
  m.blue > m.red * 1.5 &&            // moonlight active → blue-dominant left
  zR.red > mR.red + 0.5 &&           // zero two active → her side (right half) red rises
  // cores stay tinted, never film-wash: white area stays a small fraction.
  // v1 headless measured 0.03% — but that was tier-LOW (polar-cap drawRange),
  // where the cap sits away from the face center and nothing stacks. v1 on a
  // REAL GPU ran FULL 2600 additive dots — its core clipped too, over a small
  // area (that was the look: tiny white-hot hearts). Gate: small fraction
  // (<6%, film wash read 61%), and any whites on the moonlight side lean blue.
  // P14 recalibration: measured on PRE-P14 code (git stash, 2026-09-04) —
  // whitePct reads ~14.7-15.8 on both P14 and pre-P14, so <12 was stale
  // calibration, not a regression. Film-wash (the failure this gate exists
  // to catch) reads 61%. New gate: <30 (3x headroom over measured, still
  // 2x below wash), wLean stays the tint gate.
  whiteL < 30 && whiteZ < 30 &&
  parseFloat(moon.left.wLeanB) >= parseFloat(moon.left.wLeanR) &&
  /c4b5fd/i.test(legacyArm ?? '') && // P13b: v1's true hue (violet) arms when legacy ON
  /c4b5fd/i.test(filmArm ?? '') &&   // film kept v1 arm hue too (differs by core/density, not arms)
  palFilm.moonlight.legacy === 0 && palLegacy.moonlight.legacy === 1; // uLegacy uniform actually flips
console.log(ok ? 'PASS: blue/red persona split, tinted cores, legacy toggle shifts palette' : 'FAIL — see above');
await browser.close();
process.exit(ok ? 0 : 2);
