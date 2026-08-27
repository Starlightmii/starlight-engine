// P66 — per-persona ring character. Before, the rings differed by persona
// only in color + motion speed; the STRUCTURE (radius, dots, tilt, comet,
// spin direction) was identical for both. Now each persona has her own ring
// character: moonlight keeps calm balanced orbits; zero_two gets bolder
// tilts, a denser inner ring, faster comets, reversed spin directions.
// Probe: reads the RENDERED dot counts from the scene graph for each persona
// (proves the remount actually happened, not just the data).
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
  await page.addInitScript(() => { localStorage.clear(); }); // default holo mode

  let booted = false;
  for (let attempt = 0; attempt < 5 && !booted; attempt++) {
    try {
      await page.goto("http://localhost:4173/?simulate=1&noauto=1", { waitUntil: "domcontentloaded", timeout: 20000 });
      await page.waitForTimeout(600);
      await page.keyboard.press("Enter");
      await page.waitForFunction(() => typeof window.__holo_probe_rendered_dots === "function", { timeout: 12000 });
      booted = true;
    } catch {
      await page.reload({ waitUntil: "domcontentloaded" }).catch(() => {});
      await page.waitForTimeout(800);
    }
  }
  if (!booted) { console.log("P66 VERIFY: FAIL (boot / probe hook unavailable)"); process.exit(1); }

  await sleep(3000); // rings assemble

  const readDots = () => page.evaluate(() => window.__holo_probe_rendered_dots());
  const eq = (a, b) => Array.isArray(a) && a.length === b.length && a.every((v, i) => v === b[i]);
  // poll until the rendered structure matches (demo loop toggles persona on
  // every wake, so a single read could catch a transient remount)
  const pollStructure = async (expected, timeoutMs = 8000) => {
    const t0 = Date.now();
    let last = null;
    while (Date.now() - t0 < timeoutMs) {
      last = await readDots();
      if (eq(last, expected)) return last;
      await sleep(120);
    }
    return last;
  };

  const r = {};
  const MOON = [84, 110, 140];
  const ZT = [96, 120, 132];

  // 1. moonlight → her own structure
  await page.evaluate(() => window.__holo_probe_set_persona("moonlight"));
  r.moonlight = await pollStructure(MOON);

  // 2. zero_two → a DIFFERENT structure
  await page.evaluate(() => window.__holo_probe_set_persona("zero_two"));
  r.zero_two = await pollStructure(ZT);

  // 3. switch back → moonlight's structure returns
  await page.evaluate(() => window.__holo_probe_set_persona("moonlight"));
  r.back = await pollStructure(MOON);

  await browser.close();
  console.log(JSON.stringify(r, null, 2));

  const checks = {
    moonlightStructure: eq(r.moonlight, MOON),
    zeroTwoStructure: eq(r.zero_two, ZT),
    personasDiffer: !eq(r.moonlight, r.zero_two),
    restoresOnSwitchBack: eq(r.back, MOON),
  };
  const pass = Object.values(checks).every(Boolean);
  console.log(JSON.stringify(checks, null, 2));
  console.log(pass
    ? "P66 VERIFY: PASS — each persona has her own ring character (rendered structure differs + remounts on switch)"
    : "P66 VERIFY: FAIL");
  process.exit(pass ? 0 : 1);
})();
