// P59 — dotted orbital rings must survive CIRCLE ascii rasterization.
//
// Root cause found: CIRCLE mode downscales the live 3D scene with a single
// drawImage (1280x800 -> ~182x61, a ~7x13 block AVERAGE per cell). The ring
// dots are only ~3px bright points, so they averaged below the luminance floor
// and the rings vanished. Fix: peak-preserving (max-pool) downscale in the
// DiamondSampler (opts.peak) keeps the brightest pixel per cell.
//
// A/B measured (ring band 200-370px, pixels with luminance > 0.15):
//   WITHOUT peak (old): 439 px, maxLum 0.319
//   WITH peak (fix):    772 px, maxLum 0.35   (+76%)
// Threshold 500 passes the fix, fails the old behavior -> real regression test.
const { chromium } = require("playwright");
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

(async () => {
  const browser = await chromium.launch({
    headless: true,
    args: [
      "--use-gl=angle",
      "--use-angle=swiftshader",
      "--enable-unsafe-swiftshader",
      "--enable-webgl",
      "--ignore-gpu-blocklist",
    ],
  });
  const page = await browser.newPage({ viewport: { width: 1280, height: 800 } });
  await page.route("**/*fonts.googleapis.com/**", (r) => r.abort());
  await page.route("**/*fonts.gstatic.com/**", (r) => r.abort());
  // boot straight into CIRCLE ascii mode
  await page.addInitScript(() => {
    localStorage.clear();
    localStorage.setItem("holodeck.prefs.v1", JSON.stringify({ uiMode: "ascii", asciiStyle: "circle" }));
  });

  // CIRCLE rasterizes the LIVE WebGL scene, so headless WebGL must be up.
  // It's flaky — retry until the ascii canvas renders (not the SYSTEM FAULT
  // "Error creating WebGL context" screen).
  let booted = false;
  for (let attempt = 0; attempt < 5 && !booted; attempt++) {
    try {
      await page.goto("http://localhost:4173/?simulate=1&noauto=1", { waitUntil: "domcontentloaded", timeout: 20000 });
      await page.waitForTimeout(600);
      await page.keyboard.press("Enter"); // skip boot
      await page.waitForFunction(() => {
        const cv = [...document.querySelectorAll("canvas")].find((c) => c.getContext("2d") && c.width > 100);
        if (!cv) return false;
        if (document.body.innerText.includes("SYSTEM FAULT")) return false;
        return true;
      }, { timeout: 12000 });
      booted = true;
    } catch {
      await page.reload({ waitUntil: "domcontentloaded" }).catch(() => {});
      await page.waitForTimeout(800);
    }
  }
  if (!booted) { console.log("P59 VERIFY: FAIL (boot / headless WebGL unavailable)"); process.exit(1); }

  // let the rings assemble (1.2s) + scene stabilize
  await sleep(3500);

  // Measure the ring band (200-370px from center). Sample several frames (dots
  // twinkle, comet moves) and keep the best.
  const scan = () => page.evaluate(() => {
    const cands = [...document.querySelectorAll("canvas")].filter((c) => c.getContext("2d") && c.width > 100);
    if (!cands.length) return null;
    const cv = cands.sort((a, b) => b.width * b.height - a.width * a.height)[0];
    const ctx = cv.getContext("2d");
    const cx = cv.width / 2, cy = cv.height / 2;
    const img = ctx.getImageData(0, 0, cv.width, cv.height).data;
    let above015 = 0, maxLum = 0;
    for (let y = 0; y < cv.height; y++) {
      for (let x = 0; x < cv.width; x++) {
        const d = Math.hypot(x - cx, y - cy);
        if (d < 200 || d > 370) continue;
        const i = (y * cv.width + x) * 4;
        const lum = (0.2126 * img[i] + 0.7152 * img[i + 1] + 0.0722 * img[i + 2]) / 255;
        if (lum > maxLum) maxLum = lum;
        if (lum > 0.15) above015++;
      }
    }
    return { above015, maxLum: +maxLum.toFixed(3) };
  });

  let best = { above015: 0, maxLum: 0 };
  for (let i = 0; i < 5; i++) {
    const s = await scan();
    if (s) {
      best.above015 = Math.max(best.above015, s.above015);
      best.maxLum = Math.max(best.maxLum, s.maxLum);
    }
    await sleep(400);
  }
  await browser.close();

  // Regression threshold: 500 bright ring-band pixels. Fix measures ~772,
  // old single-drawImage behavior ~439.
  const pass = best.above015 > 500 && best.maxLum > 0.2;
  console.log(JSON.stringify(best, null, 2));
  console.log(pass
    ? "P59 VERIFY: PASS — dotted rings survive CIRCLE ascii rasterization (peak-pool)"
    : "P59 VERIFY: FAIL — rings lost in CIRCLE ascii rasterization");
  process.exit(pass ? 0 : 1);
})();
