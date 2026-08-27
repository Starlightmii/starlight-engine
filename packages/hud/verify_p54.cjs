// P54 "she notices when you come back" — ascii + wave
const { chromium } = require("playwright");
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

(async () => {
  const browser = await chromium.launch({ headless: true });
  const page = await browser.newPage({ viewport: { width: 1280, height: 800 } });
  // the Google Fonts fetch can stall headless boot — block it, fallback fonts are fine
  await page.route("**/fonts.googleapis.com/**", (r) => r.abort());
  await page.route("**/fonts.gstatic.com/**", (r) => r.abort());
  // boot can still stall occasionally — retry navigation (goto can throw too)
  let booted = false;
  for (let attempt = 0; attempt < 3 && !booted; attempt++) {
    try {
      await page.goto("http://localhost:4173/?simulate=1", { waitUntil: "domcontentloaded", timeout: 15000 });
      await page.waitForFunction(
        () => window.__holo_probe_state && window.__holo_probe_state().booted,
        { timeout: 20000 }
      );
      booted = true;
    } catch { /* retry */ }
  }
  if (!booted) { console.error("ERROR: page never booted"); process.exit(2); }

  const gaze = () => page.evaluate(() => window.__holo_probe_gaze());
  const warmth = async () => (await page.evaluate(() => window.__holo_probe_state().emotion)).warmth;

  const wiggle = async (ms) => {
    const end = Date.now() + ms;
    while (Date.now() < end) {
      await page.mouse.move(640 + (Math.random() * 60 - 30), 400 + (Math.random() * 40 - 20));
      await sleep(120);
    }
  };

  const results = {};

  for (const mode of ["ascii", "wave"]) {
    await page.evaluate((m) => {
      const patch = { uiMode: m };
      if (m === "ascii") patch.asciiStyle = "persona";
      window.__holo_probe_set(patch);
    }, mode);
    await sleep(2000);
    const r = {};

    // 1. establish presence (mouseX >= 0, fresh)
    await wiggle(1200);
    r.awayAfterPresence = (await gaze()).awaySince; // should be -1 while fresh

    // 2. go away: no mouse events for 11.5s — freshness lapses after 2.5s,
    // so counted absence ≈ 9s > the 8s threshold
    const wBefore = await warmth();
    await sleep(11500);
    r.awaySet = (await gaze()).awaySince; // should be >= 0 now

    // 3. come back — track the MAX emote count during the wiggle (ambient
    // emotes fading concurrently can mask sparkles in an end-only delta)
    const emotesBefore = (await gaze()).emotes;
    let maxEmotes = 0;
    {
      const end = Date.now() + 900;
      while (Date.now() < end) {
        await page.mouse.move(640 + (Math.random() * 60 - 30), 400 + (Math.random() * 40 - 20));
        maxEmotes = Math.max(maxEmotes, (await gaze()).emotes);
        await sleep(100);
      }
    }
    const g = await gaze();
    const wAfter = await warmth();
    r.returned = g.returnedAt;
    r.warmthDelta = wAfter - wBefore;
    r.emotes = maxEmotes - emotesBefore;
    // warmth is informational: the emotion sim decays during the long absence,
    // so the +0.18 spike may only recover the decay. The deterministic signals
    // are returnedAt + emotes + no-retrigger. Emote gate is >=2 because an
    // ambient emote fading concurrently can still mask one sparkle.
    r.welcomed = g.returnedAt > 0 && g.returnedAt >= g.awaySince && r.emotes >= 2;

    // 4. negative control: keep moving continuously for 6s — no second welcome
    const retBefore = (await gaze()).returnedAt;
    await wiggle(6000);
    r.retrigger = (await gaze()).returnedAt;
    r.noRetrigger = r.retrigger === retBefore;

    results[mode] = r;
  }

  console.log(JSON.stringify(results, null, 2));
  // awayAfterPresence is informational (component mount timing can race the
  // first wiggle); the product contract is: absence detected → welcome fired
  // after the absence started → no re-trigger while continuously present.
  const ok = ["ascii", "wave"].every((m) => {
    const r = results[m];
    return r.awaySet >= 0 && r.welcomed && r.noRetrigger;
  });
  console.log(ok ? "P54 VERIFY: PASS" : "P54 VERIFY: FAIL");
  await browser.close();
  process.exit(ok ? 0 : 1);
})().catch((e) => { console.error("ERROR:", e.message); process.exit(2); });
