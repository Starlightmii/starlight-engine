// P57 dotted orbital rings in PERSONA ascii mode.
// Verifies: dots computed (back+front), dots actually painted on the canvas
// (bright pixels in the ring band outside the face), wake flare, comet motion.
const { chromium } = require("playwright");
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

(async () => {
  const browser = await chromium.launch({ headless: true });
  const page = await browser.newPage({ viewport: { width: 1280, height: 800 } });
  await page.route("**/*fonts.googleapis.com/**", (r) => r.abort());
  await page.route("**/*fonts.gstatic.com/**", (r) => r.abort());
  // boot straight into PERSONA ascii mode
  await page.addInitScript(() => {
    localStorage.clear();
    localStorage.setItem("holodeck.prefs.v1", JSON.stringify({ uiMode: "ascii", asciiStyle: "persona" }));
  });

  let booted = false;
  for (let attempt = 0; attempt < 3 && !booted; attempt++) {
    try {
      await page.goto("http://localhost:4173/?simulate=1&noauto=1", { waitUntil: "domcontentloaded", timeout: 20000 });
      // headless Chrome throttles the boot interval — boot is skippable by
      // design (any key), so skip it like a user would
      await page.waitForTimeout(600);
      await page.keyboard.press("Enter");
      await page.waitForFunction(() => !!window.__holo_probe_ascii_rings, { timeout: 15000 });
      booted = true;
    } catch {
      await page.reload({ waitUntil: "domcontentloaded" }).catch(() => {});
    }
  }
  if (!booted) { console.log("P57 VERIFY: FAIL (boot)"); process.exit(1); }

  const r = {};
  // 1. dot counts — 26+34+42 = 102 total, split back/front
  const counts = await page.evaluate(() => window.__holo_probe_ascii_rings());
  r.totalDots = counts.back + counts.front;
  r.backDots = counts.back;
  r.frontDots = counts.front;
  r.halfW = counts.halfW;

  // 2. canvas pixels — scan the LEFT annular ring band. Face half-width ≈295px,
  //    ring dots live roughly cx±300..cx±570. Dots twinkle and the comet moves,
  //    so a single frame can catch a dim phase — sample several frames over ~1s
  //    and take the MAX bright count (robust to the animation we're testing).
  const scan = () => page.evaluate(() => {
    let cv = null, ctx = null;
    for (const c of document.querySelectorAll("canvas")) {
      const g = c.getContext("2d");
      if (g) { cv = c; ctx = g; break; }
    }
    if (!cv || !ctx) return { bright: 0, centroid: 0, maxG: 0 };
    const cx = Math.floor(cv.width / 2), cy = Math.floor(cv.height / 2) - 10;
    const x0 = cx - 450, w = 180, y0 = cy - 350, h = 700;
    const img = ctx.getImageData(x0, y0, w, h).data;
    let bright = 0, sumX = 0, maxG = 0;
    for (let py = 0; py < h; py += 2) {
      for (let px = 0; px < w; px += 2) {
        const i = (py * w + px) * 4;
        const g = img[i + 1];
        if (g > maxG) maxG = g;
        if (g > 45 && g > img[i] + 12 && g > img[i + 2] + 12) { bright++; sumX += x0 + px; }
      }
    }
    return { bright, centroid: bright ? sumX / bright : 0, maxG };
  });
  // multi-frame sampling for the paint check
  let maxBright = 0, maxGOverall = 0, lastCentroid = 0, firstCentroid = 0, samples = 0;
  for (let i = 0; i < 5; i++) {
    const s = await scan();
    if (s.bright > maxBright) maxBright = s.bright;
    if (s.maxG > maxGOverall) maxGOverall = s.maxG;
    if (s.bright > 0) { if (samples === 0) firstCentroid = s.centroid; lastCentroid = s.centroid; samples++; }
    await sleep(220);
  }
  r.bandBrightMax = maxBright;
  r.maxG = maxGOverall;
  r.centroidShift = samples >= 2 ? Math.abs(lastCentroid - firstCentroid) : 0;

  // 4. wake flare — trigger a shockwave, wakeFlash should spike then decay
  await page.evaluate(() => window.__holo_set_shock && window.__holo_set_shock());
  await sleep(120); // let one frame register the shock
  const flashPeak = await page.evaluate(() => window.__holo_probe_ascii_rings().wakeFlash);
  await sleep(1400); // flare decays over 1.2s
  const flashAfter = await page.evaluate(() => window.__holo_probe_ascii_rings().wakeFlash);
  r.wakeFlashPeak = flashPeak;
  r.wakeFlashAfter = flashAfter;
  r.wakeOk = flashPeak > 0.5 && flashAfter < flashPeak;

  r.dotsOk = r.totalDots === 102 && r.backDots > 0 && r.frontDots > 0;
  r.paintedOk = r.bandBrightMax > 8 && r.maxG > 45;
  r.cometOk = r.centroidShift > 1;
  const pass = r.dotsOk && r.paintedOk && r.cometOk && r.wakeOk;
  console.log(JSON.stringify(r, null, 2));
  console.log(pass ? "P57 VERIFY: PASS" : "P57 VERIFY: FAIL");
  await browser.close();
  process.exit(pass ? 0 : 1);
})();
