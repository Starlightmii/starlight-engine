// P61 — rings are a live multi-axis emotional instrument.
// Before: rings only reacted to warmth. Now:
//   • emotion.energy  → dot swell (uEnergy in vertex+fragment) + spin lift
//   • emotion.curiosity → comet sweep speed (curiosityBoost 1 + c*1.4)
// Probe: read ring0 uniforms at baseline, drive energy/curiosity to 1,
// assert uEnergy rises and uCometSpeed increases by the expected factor.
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
  await page.addInitScript(() => {
    localStorage.clear(); // default holo mode
  });

  let booted = false;
  for (let attempt = 0; attempt < 5 && !booted; attempt++) {
    try {
      await page.goto("http://localhost:4173/?simulate=1&noauto=1", { waitUntil: "domcontentloaded", timeout: 20000 });
      await page.waitForTimeout(600);
      await page.keyboard.press("Enter"); // skip boot
      await page.waitForFunction(() => {
        if (document.body.innerText.includes("SYSTEM FAULT")) return false;
        return typeof window.__holo_probe_ring0 === "object" && window.__holo_probe_ring0 !== null;
      }, { timeout: 12000 });
      booted = true;
    } catch {
      await page.reload({ waitUntil: "domcontentloaded" }).catch(() => {});
      await page.waitForTimeout(800);
    }
  }
  if (!booted) { console.log("P61 VERIFY: FAIL (boot / probe hook unavailable)"); process.exit(1); }

  // let rings assemble (1.2s) + uniforms settle toward default emotion
  await sleep(3500);

  const readUniforms = () => page.evaluate(() => {
    const u = window.__holo_probe_ring0;
    return {
      uEnergy: u.uEnergy.value,
      uWarmth: u.uWarmth.value,
      uCometSpeed: u.uCometSpeed.value,
      uDim: u.uDim.value,
    };
  });

  const r = {};
  r.baseline = await readUniforms();

  // drive energy + curiosity to max — re-pin every 400ms so the 2Hz emotion
  // sim (which eases toward its own phase target) can't fight the hold
  const hold = async (e) => {
    for (let i = 0; i < 5; i++) {
      await page.evaluate((ev) => window.__holo_probe_hold_emotion(ev), e);
      await sleep(400);
    }
  };

  await hold({ energy: 1, curiosity: 1 });
  r.high = await readUniforms();

  await hold({ energy: 0.02, curiosity: 0.02 });
  r.low = await readUniforms();

  await browser.close();

  console.log(JSON.stringify(r, null, 2));

  // assertions — the three real feature checks. (uDim/brightness is driven by
  // backend online state, which the connection poller resets in simulate mode;
  // that's pre-existing environmental behavior, not part of this feature.)
  const checks = {
    // energy uniform tracks emotion.energy (absolute rise…)
    energyRises: r.high.uEnergy > 0.75,
    // …and falls back (relative — headless fps slows the per-frame lerp, so
    // compare against the high reading rather than a fixed floor)
    energyFalls: r.low.uEnergy < r.high.uEnergy * 0.5,
    // curiosity boosts comet speed: factor (1 + c*1.4) → 2.4x at c=1 vs ~1.03x at c=0.02
    cometRises: r.high.uCometSpeed > r.low.uCometSpeed * 1.5,
    // rings are actually rendering (uDim > 0, not culled)
    rendering: r.high.uDim > 0.05,
  };
  const pass = Object.values(checks).every(Boolean);
  console.log(JSON.stringify(checks, null, 2));
  console.log(pass
    ? "P61 VERIFY: PASS — rings react to energy (swell) + curiosity (comet speed)"
    : "P61 VERIFY: FAIL");
  process.exit(pass ? 0 : 1);
})();
