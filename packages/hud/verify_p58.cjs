// P58 clickable mode controls — buttons in CONTROLS panel switch uiMode and
// asciiStyle (previously hotkey-only). Verifies: buttons render, clicking
// WAVE/ASCII/HOLO changes uiMode, ascii style row appears in ascii mode and
// clicking PERSONA/CIRCLE changes asciiStyle.
const { chromium } = require("playwright");
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

(async () => {
  const browser = await chromium.launch({ headless: true });
  const page = await browser.newPage({ viewport: { width: 1280, height: 800 } });
  await page.route("**/*fonts.googleapis.com/**", (r) => r.abort());
  await page.route("**/*fonts.gstatic.com/**", (r) => r.abort());
  await page.addInitScript(() => { localStorage.clear(); });

  let booted = false;
  for (let attempt = 0; attempt < 3 && !booted; attempt++) {
    try {
      await page.goto("http://localhost:4173/?simulate=1&noauto=1", { waitUntil: "domcontentloaded", timeout: 20000 });
      await page.waitForTimeout(600);
      await page.keyboard.press("Enter"); // skip boot screen
      await page.waitForFunction(() => window.__holo_probe_state && window.__holo_probe_state().booted, { timeout: 15000 });
      booted = true;
    } catch {
      await page.reload({ waitUntil: "domcontentloaded" }).catch(() => {});
    }
  }
  if (!booted) { console.log("P58 VERIFY: FAIL (boot)"); process.exit(1); }

  const r = {};
  const mode = () => page.evaluate(() => window.__holo_probe_state().uiMode);
  const style = () => page.evaluate(() => window.__holo_probe_state().asciiStyle);

  // 1. mode buttons render in the CONTROLS panel
  const btnCount = await page.locator("button", { hasText: /^(HOLO|ASCII|WAVE)$/ }).count();
  r.modeButtons = btnCount;

  // 2. click WAVE → uiMode becomes wave
  await page.locator("button", { hasText: /^WAVE$/ }).first().click();
  await sleep(300);
  r.afterWave = await mode();

  // 3. click ASCII → uiMode becomes ascii + style row appears
  await page.locator("button", { hasText: /^ASCII$/ }).first().click();
  await sleep(300);
  r.afterAscii = await mode();
  r.styleButtons = await page.locator("button", { hasText: /^(CIRCLE|PERSONA)$/ }).count();

  // 4. click PERSONA → asciiStyle becomes persona
  await page.locator("button", { hasText: /^PERSONA$/ }).first().click();
  await sleep(300);
  r.afterPersona = await style();

  // 5. click CIRCLE → asciiStyle becomes circle
  await page.locator("button", { hasText: /^CIRCLE$/ }).first().click();
  await sleep(300);
  r.afterCircle = await style();

  // 6. click HOLO → back to holo, style row disappears
  await page.locator("button", { hasText: /^HOLO$/ }).first().click();
  await sleep(300);
  r.afterHolo = await mode();
  r.styleButtonsInHolo = await page.locator("button", { hasText: /^(CIRCLE|PERSONA)$/ }).count();

  r.buttonsOk = r.modeButtons === 3;
  r.waveOk = r.afterWave === "wave";
  r.asciiOk = r.afterAscii === "ascii" && r.styleButtons === 2;
  r.styleOk = r.afterPersona === "persona" && r.afterCircle === "circle";
  r.holoOk = r.afterHolo === "holo" && r.styleButtonsInHolo === 0;
  const pass = r.buttonsOk && r.waveOk && r.asciiOk && r.styleOk && r.holoOk;
  console.log(JSON.stringify(r, null, 2));
  console.log(pass ? "P58 VERIFY: PASS" : "P58 VERIFY: FAIL");
  await browser.close();
  process.exit(pass ? 0 : 1);
})();
