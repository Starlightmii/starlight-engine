// P101 — accessibility: icon-only buttons expose aria-labels; toggles expose
// aria-pressed/aria-expanded. Asserted on live DOM.
const { chromium } = require("playwright");
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
(async () => {
  const browser = await chromium.launch({ headless: true });
  const page = await browser.newPage({ viewport: { width: 1280, height: 800 } });
  await page.route("**/*fonts.googleapis.com/**", (r) => r.abort());
  await page.route("**/*fonts.gstatic.com/**", (r) => r.abort());
  await page.addInitScript(() => { localStorage.clear(); });
  let ready = false;
  for (let i = 0; i < 4 && !ready; i++) {
    try {
      await page.goto("http://localhost:4173/?simulate=1&noauto=1", { waitUntil: "domcontentloaded", timeout: 20000 });
      await page.waitForTimeout(600);
      await page.keyboard.press("Enter");
      await page.waitForSelector("button", { timeout: 10000 });
      ready = true;
    } catch { await page.reload({ waitUntil: "domcontentloaded" }).catch(() => {}); }
  }
  if (!ready) { console.log("P101 VERIFY: FAIL (boot)"); process.exit(1); }
  await sleep(2000);

  const r = {};
  // icon-only buttons (short glyph text) must have an accessible name
  r.unnamedIconButtons = await page.evaluate(() => {
    return [...document.querySelectorAll("button")].filter((b) => {
      const txt = b.textContent.trim();
      return txt.length <= 2 && !b.getAttribute("aria-label");
    }).map((b) => b.textContent.trim());
  });

  // drawer rail buttons have aria-pressed
  r.railPressed = await page.evaluate(() => {
    const b = [...document.querySelectorAll('button[aria-label*="drawer"]')];
    return b.length >= 5 && b.every((x) => x.getAttribute("aria-pressed") !== null);
  });

  // conversation toggle has aria-pressed that flips
  const before = await page.evaluate(() =>
    document.querySelector('button[aria-label="conversation history"]')?.getAttribute("aria-pressed"));
  await page.evaluate(() => {
    [...document.querySelectorAll("button")].find((x) => x.textContent.includes("💬"))?.click();
  });
  await sleep(400);
  const after = await page.evaluate(() =>
    document.querySelector('button[aria-label="conversation history"]')?.getAttribute("aria-pressed"));
  r.convoToggleFlips = before !== after && after === "true";

  // constructor has aria-expanded
  r.constructorExpanded = await page.evaluate(() =>
    document.querySelector('button[aria-label="object constructor"]')?.getAttribute("aria-expanded") !== null);

  await browser.close();
  console.log(JSON.stringify(r, null, 2));
  const checks = {
    noUnnamedIconButtons: Array.isArray(r.unnamedIconButtons) && r.unnamedIconButtons.length === 0,
    railPressed: r.railPressed === true,
    convoToggleFlips: r.convoToggleFlips === true,
    constructorExpanded: r.constructorExpanded === true,
  };
  console.log(JSON.stringify(checks, null, 2));
  console.log(Object.values(checks).every(Boolean)
    ? "P101 VERIFY: PASS — icon buttons named, toggle states exposed"
    : "P101 VERIFY: FAIL");
  process.exit(Object.values(checks).every(Boolean) ? 0 : 1);
})();
