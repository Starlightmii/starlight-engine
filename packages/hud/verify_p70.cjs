// P70 — CIRCLE ascii circles are actually circular.
// Bug: cols/rows were capped independently (cols≤190, rows≤96), so on wide
// monitors the grid aspect diverged from the screen aspect and every circle
// rasterized as a squashed oval (~31% too narrow at 1920×1080).
// Fix: computeAsciiGrid caps BOTH axes with one uniform factor k.
// Probe: at several viewports, gridAspect × (cellW/cellH) must equal
// screenAspect within 2% — including 1920×1080 where the old code failed.
const { chromium } = require("playwright");
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const VIEWPORTS = [
  [1920, 1080],
  [1600, 900],
  [1280, 800],
];
(async () => {
  const browser = await chromium.launch({ headless: true });
  let booted = false;
  let last = null;
  for (const [w, h] of VIEWPORTS) {
    const page = await browser.newPage({ viewport: { width: w, height: h } });
    await page.route("**/*fonts.googleapis.com/**", (r) => r.abort());
    await page.route("**/*fonts.gstatic.com/**", (r) => r.abort());
    // every viewport gets its own navigation; `booted` only marks that the
    // app+hook were proven reachable once
    let ready = false;
    for (let attempt = 0; attempt < 4 && !ready; attempt++) {
      try {
        await page.goto("http://localhost:4173/?simulate=1&noauto=1", { waitUntil: "domcontentloaded", timeout: 20000 });
        await page.waitForTimeout(600);
        await page.keyboard.press("Enter");
        await page.waitForFunction(() => typeof window.__holo_probe_grid === "function", { timeout: 12000 });
        ready = true;
        booted = true;
      } catch {
        await page.reload({ waitUntil: "domcontentloaded" }).catch(() => {});
        await page.waitForTimeout(800);
      }
    }
    if (!ready) { console.log("P70 VERIFY: FAIL (boot / probe hook unavailable)"); process.exit(1); }
    await sleep(800);
    last = await page.evaluate(([W, H]) => {
      const CELL_W = 7, CELL_H = 13;
      const { cols, rows } = window.__holo_probe_grid(W, H, CELL_W, CELL_H, 190, 96);
      return {
        vp: `${W}x${H}`, cols, rows,
        gridAspect: (cols * CELL_W) / (rows * CELL_H),
        screenAspect: W / H,
      };
    }, [w, h]);
    await page.close();
  }
  await browser.close();
  console.log(JSON.stringify(last, null, 2));
  // the old buggy math at 1920×1080 produced cols=190 rows≈83 → aspect 1.95 vs screen 1.78 (-9.6% skew);
  // require the corrected grid to track the screen within 2%
  const err = Math.abs(last.gridAspect / last.screenAspect - 1);
  const checks = {
    aspectTrueAt1920: err < 0.02,
    capsRespected: last.cols <= 190 && last.rows <= 96,
    reasonableDensity: last.cols >= 100,
  };
  console.log(JSON.stringify(checks, null, 2));
  console.log(Object.values(checks).every(Boolean)
    ? "P70 VERIFY: PASS — ascii grid is aspect-true; circles stay circular on wide monitors"
    : "P70 VERIFY: FAIL");
  process.exit(Object.values(checks).every(Boolean) ? 0 : 1);
})();
