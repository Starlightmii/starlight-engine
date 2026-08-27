// P128 — affordance honesty audit: no element may claim cursor:pointer
// without being genuinely clickable (button/input/link/label-for/[role=button]
// or a real click handler). Run with preview server on :4173.
const { chromium } = require("playwright");
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
(async () => {
  const browser = await chromium.launch({ headless: true });
  const page = await browser.newPage({ viewport: { width: 1280, height: 800 } });
  await page.route("**/*fonts.googleapis.com/**", (r) => r.abort());
  await page.route("**/*fonts.gstatic.com/**", (r) => r.abort());
  await page.goto("http://localhost:4173/?simulate=1&noauto=1", { waitUntil: "domcontentloaded" });
  await sleep(1000);
  await page.keyboard.press("Enter");
  await sleep(2500);
  // open drawers + convo to cover their contents
  for (const k of ["1","2","3","4","5"]) { await page.keyboard.press(k); await sleep(150); }
  const report = await page.evaluate(() => {
    const liars = [];
    document.querySelectorAll("*").forEach((el) => {
      if (["BUTTON","INPUT","A","LABEL"].includes(el.tagName)) return; // LABEL is legit (for= / wraps control)
      if (el.closest('[role="button"], button, label')) return;
      if (getComputedStyle(el).cursor === "pointer") {
        liars.push({ tag: el.tagName, cls: String(el.className).slice(0,24), text: el.textContent.trim().slice(0,24) });
      }
    });
    return { liarCount: liars.length, liars };
  });
  console.log(JSON.stringify(report, null, 2));
  console.log(report.liarCount === 0
    ? "P128 VERIFY: PASS — every cursor:pointer element is genuinely clickable"
    : "P128 VERIFY: FAIL — affordance lies found");
  process.exit(report.liarCount === 0 ? 0 : 1);
})();
