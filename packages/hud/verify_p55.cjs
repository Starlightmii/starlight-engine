// P55 dotted orbital rings — render + assemble + wake flare + comet motion
const { chromium } = require("playwright");
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

(async () => {
  const browser = await chromium.launch({ headless: true });
  const page = await browser.newPage({ viewport: { width: 1280, height: 800 } });
  // clean slate — a prior run may have persisted ascii mode / autoAscii
  await page.addInitScript(() => localStorage.clear());
  // the Google Fonts fetch can stall headless boot — block it
  await page.route("**/fonts.googleapis.com/**", (r) => r.abort());
  await page.route("**/fonts.gstatic.com/**", (r) => r.abort());

  let booted = false;
  for (let attempt = 0; attempt < 3 && !booted; attempt++) {
    try {
      await page.goto("http://localhost:4173/?simulate=1&noauto=1", { waitUntil: "domcontentloaded", timeout: 20000 });
      // headless Chrome throttles the boot interval — boot is skippable by
      // design (any key), so skip it like a user would
      await page.waitForTimeout(600);
      await page.keyboard.press("Enter");
      await page.waitForFunction(() => window.__holo_probe_state && window.__holo_probe_state().booted, { timeout: 15000 });
      booted = true;
    } catch {
      await page.reload({ waitUntil: "domcontentloaded" }).catch(() => {});
    }
  }
  if (!booted) { console.log("P55 VERIFY: FAIL (boot)"); process.exit(1); }

  const rings = () => page.evaluate(() => window.__holo_probe_rings ? window.__holo_probe_rings() : null);

  // 1. rings assemble after boot (1.2s ease) — wait for assemble → 1
  await page.waitForFunction(() => {
    const r = window.__holo_probe_rings && window.__holo_probe_rings();
    return r && r.assemble >= 0.99;
  }, { timeout: 10000 });
  const r1 = await rings();

  // 2. comet advances + spin nonzero (motion is alive)
  await sleep(1200);
  const r2 = await rings();
  const cometMoved = r2.cometT > r1.cometT + 0.3;
  const spinning = Math.abs(r2.spin) > 0;

  // 3. wake flare — synthetic wake → flash spikes then decays
  await page.evaluate(() => window.__holo_probe_state && window.__holo_probe_state().ingest("WakeDetected", {}));
  await sleep(120);
  const rFlash = await rings();
  await sleep(700);
  const rAfter = await rings();
  const flared = rFlash.flash > 0.5;
  const decayed = rAfter.flash < rFlash.flash;

  // 4. scene alive: fps reported, no crash
  const fps = await page.evaluate(() => window.__holo_probe_state().fps);

  const results = {
    assemble: r1.assemble,
    cometMoved, spinning,
    cometT1: +r1.cometT.toFixed(2), cometT2: +r2.cometT.toFixed(2),
    flared, flashPeak: +rFlash.flash.toFixed(2), decayed,
    fps,
  };
  console.log(JSON.stringify(results, null, 2));
  const ok = r1.assemble >= 0.99 && cometMoved && spinning && flared && decayed && fps > 0;
  console.log(ok ? "P55 VERIFY: PASS" : "P55 VERIFY: FAIL");
  await browser.close();
  process.exit(ok ? 0 : 1);
})();
