// P96 — Esc closes drawers + conversation panel (keyboard consistency).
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
      await page.waitForSelector(".shard", { timeout: 10000 });
      ready = true;
    } catch { await page.reload({ waitUntil: "domcontentloaded" }).catch(() => {}); }
  }
  if (!ready) { console.log("P96 VERIFY: FAIL (boot)"); process.exit(1); }
  await sleep(2000);

  const drawerOpen = () => page.evaluate(() => {
    // the open drawer is the .shard panel at top:60 on the right side
    // (the rail is a separate always-present element at top:50%)
    return [...document.querySelectorAll('div[style*="right: 14"]')].some((el) =>
      el.className.includes("shard") && el.style.top === "60px");
  });

  const r = {};
  // open persona drawer, then Esc
  await page.keyboard.press("1");
  await sleep(400);
  r.drawerOpened = await drawerOpen();
  await page.keyboard.press("Escape");
  await sleep(350);
  r.escClosesDrawer = !(await drawerOpen());

  // open conversation, then Esc
  await page.evaluate(() => {
    const b = [...document.querySelectorAll("button")].find((x) => x.textContent.includes("💬"));
    if (b) b.click();
  });
  await sleep(400);
  r.convoOpened = await page.evaluate(() =>
    [...document.querySelectorAll('div[style*="left: 14"]')].length > 0);
  await page.keyboard.press("Escape");
  await sleep(350);
  r.escClosesConvo = await page.evaluate(() =>
    [...document.querySelectorAll('div[style*="left: 14"]')].length === 0);

  await browser.close();
  console.log(JSON.stringify(r, null, 2));
  const checks = {
    drawerOpened: r.drawerOpened === true,
    escClosesDrawer: r.escClosesDrawer === true,
    convoOpened: r.convoOpened === true,
    escClosesConvo: r.escClosesConvo === true,
  };
  console.log(JSON.stringify(checks, null, 2));
  console.log(Object.values(checks).every(Boolean)
    ? "P96 VERIFY: PASS — Esc closes drawers and the conversation panel"
    : "P96 VERIFY: FAIL");
  process.exit(Object.values(checks).every(Boolean) ? 0 : 1);
})();
