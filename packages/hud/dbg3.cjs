const { chromium } = require("playwright");
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
(async () => {
  const browser = await chromium.launch({ headless: true });
  const page = await browser.newPage({ viewport: { width: 1280, height: 800 } });
  await page.route("**/*fonts.googleapis.com/**", (r) => r.abort());
  await page.route("**/*fonts.gstatic.com/**", (r) => r.abort());
  await page.addInitScript(() => {
    localStorage.clear();
    // capture console errors
    window.__errs = [];
    window.addEventListener("error", (e) => window.__errs.push(String(e).slice(0,120)));
  });
  await page.goto("http://localhost:4173/?simulate=1&noauto=1", { waitUntil: "domcontentloaded", timeout: 20000 });
  await page.waitForTimeout(600);
  await page.keyboard.press("Enter");
  await sleep(2000);
  // toggle uiMode via V — known persisted key
  await page.keyboard.press("v");
  await sleep(400);
  console.log("after V:", await page.evaluate(() => localStorage.getItem("holodeck.prefs.v1")));
  // now click calm via a direct store write through exposed hook? check store presence
  const hasBtn = await page.evaluate(() => {
    window.dispatchEvent(new KeyboardEvent("keydown", { key: "3" }));
    return true;
  });
  await sleep(400);
  console.log("drawer after '3':", await page.evaluate(() =>
    [...document.querySelectorAll('div[style*="right: 14"]')].some((el) => el.className.includes("shard"))));
  console.log("errors:", await page.evaluate(() => window.__errs));
  await browser.close();
})();
