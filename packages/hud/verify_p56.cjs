// P56 unified glow aesthetic — waveform ring tilt + dotted mic ripples.
// Risk under test: new GLSL shaders must compile (no console/page errors)
// and the scene must stay alive through a LISTENING phase (ripples spawn).
const { chromium } = require("playwright");
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

(async () => {
  const browser = await chromium.launch({ headless: true });
  const page = await browser.newPage({ viewport: { width: 1280, height: 800 } });
  const errors = [];
  page.on("pageerror", (e) => errors.push(String(e).slice(0, 200)));
  page.on("console", (m) => {
    if (m.type() === "error") errors.push(m.text().slice(0, 200));
  });
  // clean slate + block fonts (headless boot stalls on them)
  await page.addInitScript(() => localStorage.clear());
  await page.route("**/fonts.googleapis.com/**", (r) => r.abort());
  await page.route("**/fonts.gstatic.com/**", (r) => r.abort());

  let booted = false;
  for (let attempt = 0; attempt < 3 && !booted; attempt++) {
    try {
      await page.goto("http://localhost:4173/?simulate=1&noauto=1", { waitUntil: "domcontentloaded", timeout: 20000 });
      await page.waitForTimeout(600);
      await page.keyboard.press("Enter"); // skip boot (headless throttles its interval)
      await page.waitForFunction(() => window.__holo_probe_state && window.__holo_probe_state().booted, { timeout: 15000 });
      booted = true;
    } catch {
      await page.reload({ waitUntil: "domcontentloaded" }).catch(() => {});
    }
  }
  if (!booted) { console.log("P56 VERIFY: FAIL (boot)"); process.exit(1); }

  // 1. idle — scene renders, shaders compiled (no errors), fps alive
  await sleep(2500);
  const fpsIdle = await page.evaluate(() => window.__holo_probe_state().fps);

  // 2. LISTENING — dotted mic ripples spawn; scene must stay alive
  await page.evaluate(() => window.__holo_probe_state().ingest("WakeDetected", {}));
  await sleep(2500);
  const phase = await page.evaluate(() => window.__holo_probe_state().phase);
  const fpsListen = await page.evaluate(() => window.__holo_probe_state().fps);

  // 3. SPEAKING — waveform ring active; still alive
  await page.evaluate(() => window.__holo_probe_state().ingest("TTSStarted", {}));
  await sleep(2500);
  const fpsSpeak = await page.evaluate(() => window.__holo_probe_state().fps);

  // filter benign resource errors (blocked fonts) — keep real errors
  const realErrors = errors.filter((e) => !e.includes("ERR_FAILED") && !e.includes("fonts"));

  const results = { fpsIdle, phase, fpsListen, fpsSpeak, errors: realErrors.slice(0, 5) };
  console.log(JSON.stringify(results, null, 2));
  const ok = fpsIdle > 0 && fpsListen > 0 && fpsSpeak > 0 && realErrors.length === 0;
  console.log(ok ? "P56 VERIFY: PASS" : "P56 VERIFY: FAIL");
  await browser.close();
  process.exit(ok ? 0 : 1);
})();
