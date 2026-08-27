// P64 — listening-level feedback. Before, YouSpeaking rendered NOTHING until
// a transcript partial existed, so there was no sign she was hearing you in
// the first moments of speaking. Now a live level meter (wake.rms) pulses
// under the YOU label during LISTENING, before any words are transcribed.
// Probe: idle→hidden; LISTENING+no words→meter visible; high rms→bars light;
// partial→words shown; back to idle→hidden.
const { chromium } = require("playwright");
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

(async () => {
  const browser = await chromium.launch({ headless: true });
  const page = await browser.newPage({ viewport: { width: 1280, height: 800 } });
  await page.route("**/*fonts.googleapis.com/**", (r) => r.abort());
  await page.route("**/*fonts.gstatic.com/**", (r) => r.abort());
  await page.addInitScript(() => { localStorage.clear(); });

  let booted = false;
  for (let attempt = 0; attempt < 5 && !booted; attempt++) {
    try {
      await page.goto("http://localhost:4173/?simulate=1&noauto=1", { waitUntil: "domcontentloaded", timeout: 20000 });
      await page.waitForTimeout(600);
      await page.keyboard.press("Enter"); // skip boot
      await page.waitForFunction(() => typeof window.__holo_probe_listen === "function", { timeout: 12000 });
      booted = true;
    } catch {
      await page.reload({ waitUntil: "domcontentloaded" }).catch(() => {});
      await page.waitForTimeout(800);
    }
  }
  if (!booted) { console.log("P64 VERIFY: FAIL (boot / probe hook unavailable)"); process.exit(1); }

  await sleep(2500); // settle

  // helper: count meter bars (width:3px divs) + lit bars (cyan bg) + YOU label
  const readMeter = () => page.evaluate(() => {
    const bars = [...document.querySelectorAll("div")].filter((d) => d.style.width === "3px");
    const lit = bars.filter((d) => d.style.background && d.style.background.includes("cyan") && !d.style.background.includes("0.16"));
    const youLabel = [...document.querySelectorAll(".micro-label")].some((el) => el.textContent.includes("YOU"));
    const listeningLabel = [...document.querySelectorAll(".micro-label")].some((el) => el.textContent.includes("LISTENING"));
    const monoText = [...document.querySelectorAll(".mono")].map((el) => el.textContent).join(" ");
    return { barCount: bars.length, litCount: lit.length, youLabel, listeningLabel, monoText };
  });

  const r = {};

  // 1. idle → hidden
  await page.evaluate(() => window.__holo_probe_idle());
  await sleep(300);
  r.idle = await readMeter();

  // 2. LISTENING, no words, low rms → meter visible, no words
  await page.evaluate(() => window.__holo_probe_listen(0.02, ""));
  await sleep(400);
  r.listeningQuiet = await readMeter();

  // 3. LISTENING, loud rms → center bars light up
  await page.evaluate(() => window.__holo_probe_listen(0.5, ""));
  await sleep(500); // let the smoothed meter rise
  r.listeningLoud = await readMeter();

  // 4. LISTENING + partial → words shown alongside meter
  await page.evaluate(() => window.__holo_probe_listen(0.3, "hello moonlight"));
  await sleep(400);
  r.withWords = await readMeter();

  // 5. back to idle → hidden again
  await page.evaluate(() => window.__holo_probe_idle());
  await sleep(300);
  r.idleAgain = await readMeter();

  await browser.close();
  console.log(JSON.stringify(r, null, 2));

  const checks = {
    // idle: no meter, no YOU label
    idleHidden: r.idle.barCount === 0 && !r.idle.youLabel,
    // listening quiet: 14 bars present, YOU label shown, no words yet
    meterAppears: r.listeningQuiet.barCount === 14 && r.listeningQuiet.youLabel,
    listeningLabelShown: r.listeningQuiet.listeningLabel,
    // loud: some bars light up (center-out)
    barsLight: r.listeningLoud.litCount >= 3,
    // words: partial text rendered
    wordsShown: r.withWords.monoText.includes("hello"),
    // returns to hidden on idle
    hidesOnIdle: r.idleAgain.barCount === 0,
  };
  const pass = Object.values(checks).every(Boolean);
  console.log(JSON.stringify(checks, null, 2));
  console.log(pass
    ? "P64 VERIFY: PASS — listening-level meter shows she's hearing you before words arrive"
    : "P64 VERIFY: FAIL");
  process.exit(pass ? 0 : 1);
})();
