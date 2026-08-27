// P62 — PERSONA ascii ring halo reaches parity with the 3D rings (P61).
// Before: the ascii halo only reacted to warmth. Now energy drives dot swell
// + spin lift + glow, and curiosity races the comet arc — same axes as 3D.
// This is a DETERMINISTIC unit test of computeAsciiRingDots (exposed via a
// temp probe hook) with controlled inputs — no emotion-sim interference.
const { chromium } = require("playwright");
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

(async () => {
  const browser = await chromium.launch({ headless: true });
  const page = await browser.newPage({ viewport: { width: 1280, height: 800 } });
  await page.route("**/*fonts.googleapis.com/**", (r) => r.abort());
  await page.route("**/*fonts.gstatic.com/**", (r) => r.abort());
  await page.addInitScript(() => {
    localStorage.clear();
    localStorage.setItem("holodeck.prefs.v1", JSON.stringify({ uiMode: "ascii", asciiStyle: "persona" }));
  });

  let booted = false;
  for (let attempt = 0; attempt < 5 && !booted; attempt++) {
    try {
      await page.goto("http://localhost:4173/?simulate=1&noauto=1", { waitUntil: "domcontentloaded", timeout: 20000 });
      await page.waitForTimeout(600);
      await page.keyboard.press("Enter"); // skip boot
      await page.waitForFunction(() => typeof window.__holo_probe_ascii_rings === "function", { timeout: 12000 });
      booted = true;
    } catch {
      await page.reload({ waitUntil: "domcontentloaded" }).catch(() => {});
      await page.waitForTimeout(800);
    }
  }
  if (!booted) { console.log("P62 VERIFY: FAIL (boot / probe hook unavailable)"); process.exit(1); }

  const r = await page.evaluate(() => {
    const fn = window.__holo_probe_ascii_rings;
    const cx = 640, cy = 400, halfW = 200, t = 10;
    const base = { phase: "IDLE", mouth: 0, warmth: 0.5, wakeFlash: 0 };
    const all = (res) => [...res.back, ...res.front];
    const avg = (dots, k) => dots.reduce((a, d) => a + d[k], 0) / dots.length;

    // ── ENERGY: dot swell + glow (same t/phase/mouth/warmth, vary energy) ──
    const loE = all(fn(cx, cy, halfW, t, base.phase, base.mouth, base.warmth, base.wakeFlash, 0.02, 0.4));
    const hiE = all(fn(cx, cy, halfW, t, base.phase, base.mouth, base.warmth, base.wakeFlash, 1.0, 0.4));
    const energySizeRatio = avg(hiE, "size") / avg(loE, "size");
    const energyAlphaRatio = avg(hiE, "alpha") / avg(loE, "alpha");

    // ── CURIOSITY: comet arc races (vary curiosity, track comet-head angle) ──
    // Isolate ring 1 (r=1.32) by distance; alpha-weighted circular-mean angle
    // is pulled toward the comet head, so its advance over dt ∝ comet speed.
    const ringBand = (dots) => dots.filter((d) => {
      const dist = Math.hypot(d.x - cx, d.y - cy);
      return dist > halfW * 1.15 && dist < halfW * 1.5;
    });
    const weightedAngle = (dots) => {
      let sx = 0, sy = 0;
      for (const d of dots) { sx += Math.cos(Math.atan2(d.y - cy, d.x - cx)) * d.alpha; sy += Math.sin(Math.atan2(d.y - cy, d.x - cx)) * d.alpha; }
      return Math.atan2(sy, sx);
    };
    const advance = (curiosity) => {
      const dt = 0.6;
      const a1 = weightedAngle(ringBand(all(fn(cx, cy, halfW, t, base.phase, base.mouth, base.warmth, base.wakeFlash, 0.3, curiosity))));
      const a2 = weightedAngle(ringBand(all(fn(cx, cy, halfW, t + dt, base.phase, base.mouth, base.warmth, base.wakeFlash, 0.3, curiosity))));
      let d = a2 - a1;
      while (d > Math.PI) d -= 2 * Math.PI;
      while (d < -Math.PI) d += 2 * Math.PI;
      return Math.abs(d);
    };
    const advLo = advance(0.02);
    const advHi = advance(1.0);
    const curiosityRatio = advHi / Math.max(advLo, 1e-6);

    return {
      dotCount: all(fn(cx, cy, halfW, t, base.phase, 0, 0.5, 0, 0.3, 0.4)).length,
      energySizeRatio, energyAlphaRatio, advLo, advHi, curiosityRatio,
    };
  });

  await browser.close();
  console.log(JSON.stringify(r, null, 2));

  const checks = {
    // 102 dots total (26+34+42) — structure unchanged
    dotCount: r.dotCount === 102,
    // energy swells dots (audio term +0.55*energy) → size ratio > 1.2
    energySwells: r.energySizeRatio > 1.2,
    // energy brightens halo (glow term +0.3*energy) → alpha ratio > 1.1
    energyBrightens: r.energyAlphaRatio > 1.1,
    // curiosity races the comet: advance ratio should approach (1+1*1.4)/(1+0.02*1.4) ≈ 2.33
    curiosityRaces: r.curiosityRatio > 1.5,
  };
  const pass = Object.values(checks).every(Boolean);
  console.log(JSON.stringify(checks, null, 2));
  console.log(pass
    ? "P62 VERIFY: PASS — ascii halo tracks energy (swell+glow) + curiosity (comet speed)"
    : "P62 VERIFY: FAIL");
  process.exit(pass ? 0 : 1);
})();
