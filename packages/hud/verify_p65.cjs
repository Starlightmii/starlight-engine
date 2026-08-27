// P65 — circadian backdrop. Her sky now knows the hour: night stars + aurora
// lift + cool tint between 22:00-04:00, smooth dusk (20-22) and dawn (04-06)
// ramps, day = 0. Probe forces the hour deterministically and asserts uNight
// tracks: 23:00 → ~1, 12:00 → ~0, 21:00 → ~0.5 (dusk ramp midpoint).
const { chromium } = require("playwright");
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

(async () => {
  const browser = await chromium.launch({
    headless: true,
    args: ["--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--enable-webgl", "--ignore-gpu-blocklist"],
  });
  const page = await browser.newPage({ viewport: { width: 1280, height: 800 } });
  await page.route("**/*fonts.googleapis.com/**", (r) => r.abort());
  await page.route("**/*fonts.gstatic.com/**", (r) => r.abort());
  await page.addInitScript(() => { localStorage.clear(); });

  let booted = false;
  for (let attempt = 0; attempt < 5 && !booted; attempt++) {
    try {
      await page.goto("http://localhost:4173/?simulate=1&noauto=1", { waitUntil: "domcontentloaded", timeout: 20000 });
      await page.waitForTimeout(600);
      await page.keyboard.press("Enter");
      await page.waitForFunction(() => typeof window.__holo_probe_backdrop === "object" && window.__holo_probe_backdrop !== null, { timeout: 12000 });
      booted = true;
    } catch {
      await page.reload({ waitUntil: "domcontentloaded" }).catch(() => {});
      await page.waitForTimeout(800);
    }
  }
  if (!booted) { console.log("P65 VERIFY: FAIL (boot / probe hook unavailable)"); process.exit(1); }

  await sleep(2500); // settle

  const readNight = () => page.evaluate(() => window.__holo_probe_backdrop.uNight.value);
  // poll until predicate or timeout (low headless fps slows the cross-fade)
  const pollUntil = async (pred, timeoutMs = 8000) => {
    const t0 = Date.now();
    while (Date.now() - t0 < timeoutMs) {
      const v = await readNight();
      if (pred(v)) return v;
      await sleep(150);
    }
    return readNight();
  };

  const r = {};

  // 1. night (23:00) → uNight → ~1
  await page.evaluate(() => window.__holo_probe_set_hour(23));
  r.night = await pollUntil((v) => v > 0.85);

  // 2. day (12:00) → uNight → ~0
  await page.evaluate(() => window.__holo_probe_set_hour(12));
  r.day = await pollUntil((v) => v < 0.15);

  // 3. dusk midpoint (21:00) → uNight → ~0.5
  await page.evaluate(() => window.__holo_probe_set_hour(21));
  r.dusk = await pollUntil((v) => v > 0.35 && v < 0.65);

  // 4. dawn midpoint (05:00) → uNight → ~0.5
  await page.evaluate(() => window.__holo_probe_set_hour(5));
  r.dawn = await pollUntil((v) => v > 0.35 && v < 0.65);

  await browser.close();
  console.log(JSON.stringify(r, null, 2));

  const checks = {
    nightIsOne: r.night > 0.85,
    dayIsZero: r.day < 0.15,
    duskMidpoint: r.dusk > 0.35 && r.dusk < 0.65,
    dawnMidpoint: r.dawn > 0.35 && r.dawn < 0.65,
  };
  const pass = Object.values(checks).every(Boolean);
  console.log(JSON.stringify(checks, null, 2));
  console.log(pass
    ? "P65 VERIFY: PASS — her sky knows the hour (circadian uNight tracks night/day/dusk/dawn)"
    : "P65 VERIFY: FAIL");
  process.exit(pass ? 0 : 1);
})();
