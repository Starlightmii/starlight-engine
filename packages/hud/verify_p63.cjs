// P63 — emotional moments ripple the rings. Before, the rings flared only on
// wake; noticeCreation (P53) / noticeReturn (P54) / projectObject spiked her
// emotion but the rings stayed still. Now a monotonic momentFlare counter
// drives a gentle ~1.2s ease-out bloom (uMoment) in the 3D rings, and the
// PERSONA ascii halo tracks the same envelope (parity).
//
// NOTE v2: headless SwiftShader runs at ~2-3 fps, so single-shot reads race
// the render loop. We POLL uMoment for its peak over 2.5s instead.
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
  await page.addInitScript(() => { localStorage.clear(); }); // default holo mode

  let booted = false;
  for (let attempt = 0; attempt < 5 && !booted; attempt++) {
    try {
      await page.goto("http://localhost:4173/?simulate=1&noauto=1", { waitUntil: "domcontentloaded", timeout: 20000 });
      await page.waitForTimeout(600);
      await page.keyboard.press("Enter"); // skip boot
      await page.waitForFunction(() => typeof window.__holo_probe_ring0 === "object" && window.__holo_probe_ring0 !== null, { timeout: 12000 });
      booted = true;
    } catch {
      await page.reload({ waitUntil: "domcontentloaded" }).catch(() => {});
      await page.waitForTimeout(800);
    }
  }
  if (!booted) { console.log("P63 VERIFY: FAIL (boot / probe hook unavailable)"); process.exit(1); }

  await sleep(3500); // rings assemble + settle

  const readMoment = () => page.evaluate(() => window.__holo_probe_ring0.uMoment.value);

  const r = {};
  r.baseline = await readMoment();

  // trigger an emotional moment (noticeCreation bumps momentFlare), then
  // POLL for the peak — low headless fps means the flare can start late
  await page.evaluate(() => window.__holo_probe_moment());
  let peak = 0;
  for (let i = 0; i < 25; i++) {
    await sleep(100);
    peak = Math.max(peak, await readMoment());
  }
  r.peak = peak;
  await sleep(800); // well past the 1.2s window + decay
  r.after = await readMoment();

  // ── ASCII parity: deterministic unit check of computeAsciiRingDots ──
  // (moment param must swell + brighten the halo like the 3D uMoment does)
  r.ascii = await page.evaluate(() => {
    const fn = window.__holo_probe_ascii_rings;
    if (typeof fn !== "function") return null;
    const cx = 640, cy = 400, halfW = 200, t = 10;
    const all = (res) => [...res.back, ...res.front];
    const avg = (dots, k) => dots.reduce((a, d) => a + d[k], 0) / dots.length;
    const lo = all(fn(cx, cy, halfW, t, "IDLE", 0, 0.5, 0, 0.3, 0.4, 0));
    const hi = all(fn(cx, cy, halfW, t, "IDLE", 0, 0.5, 0, 0.3, 0.4, 1));
    return { sizeRatio: avg(hi, "size") / avg(lo, "size"), alphaRatio: avg(hi, "alpha") / avg(lo, "alpha") };
  });

  await browser.close();
  console.log(JSON.stringify(r, null, 2));

  const checks = {
    baselineZero: r.baseline < 0.05,
    // uMoment peaks high after the moment (envelope starts at 1.0)
    flares: r.peak > 0.6,
    // …and decays back down after the 1.2s window
    decays: r.after < 0.15,
    // ascii halo parity: moment swells + brightens
    asciiSwells: r.ascii !== null && r.ascii.sizeRatio > 1.2,
    asciiBrightens: r.ascii !== null && r.ascii.alphaRatio > 1.2,
  };
  const pass = Object.values(checks).every(Boolean);
  console.log(JSON.stringify(checks, null, 2));
  console.log(pass
    ? "P63 VERIFY: PASS — emotional moments ripple the rings (3D flare + ascii parity)"
    : "P63 VERIFY: FAIL");
  process.exit(pass ? 0 : 1);
})();
