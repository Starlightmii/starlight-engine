// P68 — wave-field parity with the rings (P63): emotional moments ripple the
// wave field. Before, WavePersona tracked emotion/phase/mouth but NOT
// momentFlare — noticeCreation / noticeReturn / projectObject left the field
// still. Now the same ~1.2s ease-out envelope swells (amp +0.5) and brightens
// (bright +0.7) the filaments. Probe: baseline ~0, trigger → peak, decay.
const { chromium } = require("playwright");
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

(async () => {
  const browser = await chromium.launch({ headless: true });
  const page = await browser.newPage({ viewport: { width: 1280, height: 800 } });
  await page.route("**/*fonts.googleapis.com/**", (r) => r.abort());
  await page.route("**/*fonts.gstatic.com/**", (r) => r.abort());
  await page.addInitScript(() => {
    localStorage.clear();
    localStorage.setItem("holodeck.prefs.v1", JSON.stringify({ uiMode: "wave" }));
  });

  let booted = false;
  for (let attempt = 0; attempt < 5 && !booted; attempt++) {
    try {
      await page.goto("http://localhost:4173/?simulate=1&noauto=1", { waitUntil: "domcontentloaded", timeout: 20000 });
      await page.waitForTimeout(600);
      await page.keyboard.press("Enter");
      await page.waitForFunction(() => typeof window.__holo_probe_wave_trigger === "function", { timeout: 12000 });
      booted = true;
    } catch {
      await page.reload({ waitUntil: "domcontentloaded" }).catch(() => {});
      await page.waitForTimeout(800);
    }
  }
  if (!booted) { console.log("P68 VERIFY: FAIL (boot / probe hook unavailable)"); process.exit(1); }

  await sleep(2500); // field settles

  const readMoment = () => page.evaluate(() => window.__holo_probe_wave_moment ?? 0);

  const r = {};
  // the simulate demo fires its own emotional moments during boot (object
  // share / welcome) — wait for the envelope to settle before baseline
  let baseline = 1;
  for (let i = 0; i < 40 && baseline >= 0.05; i++) {
    await sleep(150);
    baseline = await readMoment();
  }
  r.baseline = baseline;

  // trigger an emotional moment, then POLL for the peak (low headless fps)
  await page.evaluate(() => window.__holo_probe_wave_trigger());
  let peak = 0;
  for (let i = 0; i < 25; i++) {
    await sleep(100);
    peak = Math.max(peak, await readMoment());
  }
  r.peak = peak;
  await sleep(1500); // well past the 1.2s window
  r.after = await readMoment();

  await browser.close();
  console.log(JSON.stringify(r, null, 2));

  const checks = {
    baselineZero: r.baseline < 0.05,
    flares: r.peak > 0.5,
    decays: r.after < 0.15,
  };
  const pass = Object.values(checks).every(Boolean);
  console.log(JSON.stringify(checks, null, 2));
  console.log(pass
    ? "P68 VERIFY: PASS — emotional moments ripple the wave field (envelope flares + decays)"
    : "P68 VERIFY: FAIL");
  process.exit(pass ? 0 : 1);
})();
