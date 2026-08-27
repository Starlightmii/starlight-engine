// P67 — per-persona ascii halo character (parity with the 3D rings, P66).
// Before, the ascii halo structure was identical for both personas — only
// color differed. Now each persona has her own halo character: moonlight
// keeps calm balanced orbits; zero_two gets bolder tilts, a denser inner
// ring, faster comets, reversed spin directions.
// Deterministic unit test of computeAsciiRingDots (exposed via temp hook):
// asserts dot counts differ per persona and match the defined structures.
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
      await page.keyboard.press("Enter");
      await page.waitForFunction(() => typeof window.__holo_probe_ascii_rings === "function", { timeout: 12000 });
      booted = true;
    } catch {
      await page.reload({ waitUntil: "domcontentloaded" }).catch(() => {});
      await page.waitForTimeout(800);
    }
  }
  if (!booted) { console.log("P67 VERIFY: FAIL (boot / probe hook unavailable)"); process.exit(1); }

  const r = await page.evaluate(() => {
    const fn = window.__holo_probe_ascii_rings;
    const cx = 640, cy = 400, halfW = 200, t = 10;
    const count = (persona) => {
      const res = fn(cx, cy, halfW, t, "IDLE", 0, 0.5, 0, 0.3, 0.4, 0, persona);
      return [...res.back, ...res.front].length;
    };
    return {
      moonlight: count("moonlight"),
      zero_two: count("zero_two"),
    };
  });

  await browser.close();
  console.log(JSON.stringify(r, null, 2));

  // moonlight: 26+34+42 = 102; zero_two: 30+36+40 = 106
  const checks = {
    moonlightCount: r.moonlight === 102,
    zeroTwoCount: r.zero_two === 106,
    personasDiffer: r.moonlight !== r.zero_two,
  };
  const pass = Object.values(checks).every(Boolean);
  console.log(JSON.stringify(checks, null, 2));
  console.log(pass
    ? "P67 VERIFY: PASS — each persona has her own ascii halo character (structure differs)"
    : "P67 VERIFY: FAIL");
  process.exit(pass ? 0 : 1);
})();
