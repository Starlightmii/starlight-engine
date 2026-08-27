// P53 "she notices when you look at her creation" — ascii + wave
const { chromium } = require("playwright");
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

(async () => {
  const browser = await chromium.launch({ headless: true });
  const page = await browser.newPage({ viewport: { width: 1280, height: 800 } });
  // the Google Fonts fetch can stall headless boot — block it, fallback fonts are fine
  await page.route("**/fonts.googleapis.com/**", (r) => r.abort());
  await page.route("**/fonts.gstatic.com/**", (r) => r.abort());
  await page.goto("http://localhost:4173/?simulate=1", { waitUntil: "domcontentloaded" });
  await page.waitForFunction(
    () => window.__holo_probe_state && window.__holo_probe_state().booted,
    { timeout: 30000 }
  );

  const gaze = () => page.evaluate(() => window.__holo_probe_gaze());
  const state = () => page.evaluate(() => {
    const s = window.__holo_probe_state();
    return { projected: s.projected, warmth: s.emotion.warmth, humor: s.emotion.humor };
  });
  const summon = (id) => page.evaluate((o) => window.__holo_probe_state().summonObject(o), id);
  const clearObj = () => page.evaluate(() => window.__holo_probe_state().clearObject());

  // object hover points (viewport 1280x800)
  const OBJ = {
    ascii: { x: 1100, y: 200 },  // preview at vw-pcols*7-40, vh*0.16
    wave:  { x: 1200, y: 400 },  // wave form at vw-oDisp-20, vh*0.5-oDisp*0.4
  };
  const AWAY = { x: 200, y: 650 };

  const hover = async (p, ms) => {
    const out = [];
    const end = Date.now() + ms;
    while (Date.now() < end) {
      await page.mouse.move(p.x + (Math.random() * 10 - 5), p.y + (Math.random() * 10 - 5));
      out.push({ g: await gaze(), s: await state() });
      await sleep(150);
    }
    return out;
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

    // summon + wait for present to commit
    await clearObj(); await sleep(800);
    await summon("rose");
    let pres = 0;
    for (let i = 0; i < 30 && pres < 0.55; i++) { await sleep(200); pres = (await gaze()).present; }
    r.present = pres;

    // baseline emotion
    const base = await state();
    r.warmthBefore = base.warmth;

    // ── A: hover the creation → she notices (spike + hearts + cooldown)
    const A = await hover(OBJ[mode], 1000);
    r.maxNoticeCd = Math.max(...A.map((a) => a.g.noticeCd));
    r.maxEmotes = Math.max(...A.map((a) => a.g.emotes));
    r.warmthAfter = A[A.length - 1].s.warmth;
    // warmth check is lenient: if baseline is already high the spike clamps
    r.noticed = r.maxNoticeCd > 2 && r.maxEmotes >= 5 &&
      (r.warmthAfter > r.warmthBefore + 0.05 || r.warmthBefore > 0.8);

    // ── B: gaze flick — move away right after; eyes should follow YOU
    // (not the object) while the notice window is open despite present > 0.5
    const B = await hover(AWAY, 1400);
    r.flickMinX = Math.min(...B.slice(0, 6).map((b) => b.g.gazeX));
    r.flick = r.flickMinX < -0.2;

    // ── C: negative control — let the cooldown drain, then cursor fresh but
    // away from object for 5s: no re-trigger (noticeCd stays 0)
    let cd = 1;
    for (let i = 0; i < 40 && cd > 0; i++) { await sleep(200); cd = (await gaze()).noticeCd; }
    const C = await hover(AWAY, 5000);
    r.retrigger = Math.max(...C.map((c) => c.g.noticeCd));
    r.noRetrigger = r.retrigger === 0;

    results[mode] = r;
    await clearObj(); await sleep(1500);
  }

  console.log(JSON.stringify(results, null, 2));
  const ok = ["ascii", "wave"].every((m) => {
    const r = results[m];
    return r.present > 0.5 && r.noticed && r.flick && r.noRetrigger;
  });
  console.log(ok ? "P53 VERIFY: PASS" : "P53 VERIFY: FAIL");
  await browser.close();
  process.exit(ok ? 0 : 1);
})().catch((e) => { console.error("ERROR:", e.message); process.exit(2); });
