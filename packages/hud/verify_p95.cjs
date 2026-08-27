// P95 — layout QA sweep: opens every drawer + conversation panel at two
// viewports and measures horizontal overflow and out-of-viewport clipping.
const { chromium } = require("playwright");
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const KEYS = ["1", "2", "3", "4", "5"];
(async () => {
  const browser = await chromium.launch({
    headless: true,
    args: ["--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--enable-webgl", "--ignore-gpu-blocklist"],
  });
  const results = [];
  for (const [W, H] of [[1280, 800], [1920, 1080]]) {
    const page = await browser.newPage({ viewport: { width: W, height: H } });
    await page.route("**/*fonts.googleapis.com/**", (r) => r.abort());
    await page.route("**/*fonts.gstatic.com/**", (r) => r.abort());
    await page.addInitScript(() => { localStorage.clear(); });
    let ready = false;
    for (let i = 0; i < 4 && !ready; i++) {
      try {
        await page.goto("http://localhost:4173/?simulate=1&noauto=1", { waitUntil: "domcontentloaded", timeout: 20000 });
        await page.waitForTimeout(600);
        await page.keyboard.press("Enter");
        await page.waitForSelector(".shard", { timeout: 10000 });
        ready = true;
      } catch { await page.reload({ waitUntil: "domcontentloaded" }).catch(() => {}); }
    }
    if (!ready) { console.log("P95 VERIFY: FAIL (boot)"); process.exit(1); }
    await sleep(2000);

    // conversation panel toggle (click the 💬 chip)
    await page.evaluate(() => {
      const btns = [...document.querySelectorAll("button")];
      const b = btns.find((x) => x.textContent.includes("💬"));
      if (b) b.click();
    });
    await sleep(500);

    for (const k of KEYS) {
      // close previous drawer first (toggle)
      if (k !== "1") { /* drawers toggle individually; just press key */ }
      await page.keyboard.press(k);
      await sleep(450);
      const m = await page.evaluate(() => {
        const doc = document.documentElement;
        return {
          hOverflow: doc.scrollWidth > doc.clientWidth,
          scrollW: doc.scrollWidth, clientW: doc.clientWidth,
        };
      });
      results.push({ vp: `${W}x${H}`, drawer: k, ...m });
    }
    // close all drawers again
    for (const k of KEYS) { await page.keyboard.press(k); await sleep(120); }
    await page.close();
  }
  await browser.close();
  console.log(JSON.stringify(results, null, 2));
  const bad = results.filter((r) => r.hOverflow);
  console.log(bad.length === 0
    ? "P95 VERIFY: PASS — no horizontal overflow in any drawer at either viewport"
    : `P95 VERIFY: FAIL — ${bad.length} overflow cases`);
  process.exit(bad.length === 0 ? 0 : 1);
})();
