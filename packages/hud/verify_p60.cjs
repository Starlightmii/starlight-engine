// P60 — clickable help overlay. The [?] shortcuts overlay was hotkey-only;
// now a "?" button in the TopBar opens it too. Verifies:
//   1. "?" button exists in the TopBar
//   2. clicking it opens the KEYBOARD overlay
//   3. Escape closes it
//   4. the [?] hotkey still opens it (regression)
//   5. clicking the backdrop closes it
const { chromium } = require("playwright");
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

(async () => {
  const browser = await chromium.launch({
    headless: true,
    args: ["--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"],
  });
  const page = await browser.newPage({ viewport: { width: 1280, height: 800 } });
  await page.route("**/*fonts.googleapis.com**", (r) => r.abort());

  let booted = false;
  for (let attempt = 0; attempt < 3 && !booted; attempt++) {
    try {
      await page.goto("http://localhost:4173/?simulate=1&noauto=1", { waitUntil: "domcontentloaded", timeout: 20000 });
      await page.evaluate(() => localStorage.clear());
      await page.reload({ waitUntil: "domcontentloaded" });
      await page.keyboard.press("Enter"); // skip boot
      await page.waitForFunction(() => {
        const st = window.__holo_probe_state ? window.__holo_probe_state() : null;
        return st ? st.booted : document.querySelectorAll("canvas").length > 0;
      }, { timeout: 15000 }).catch(() => {});
      booted = true;
    } catch (e) { console.log("boot attempt", attempt, e.message); }
  }
  await sleep(1500);

  const r = {};

  // 1. "?" button exists
  const btn = page.locator("button[title='keyboard shortcuts [?]']");
  r.btnExists = (await btn.count()) === 1;

  // 2. click opens overlay
  const overlayVisible = () => page.evaluate(() =>
    [...document.querySelectorAll("div")].some((d) => d.textContent === "KEYBOARD" && d.className.includes("head-font")));
  r.openBefore = await overlayVisible();
  if (r.btnExists) await btn.click();
  await sleep(300);
  r.openAfterClick = await overlayVisible();

  // 3. Escape closes
  await page.keyboard.press("Escape");
  await sleep(300);
  r.closedAfterEsc = !(await overlayVisible());

  // 4. [?] hotkey still opens (regression)
  await page.keyboard.press("?");
  await sleep(300);
  r.openAfterHotkey = await overlayVisible();

  // 5. backdrop click closes
  await page.mouse.click(100, 100);
  await sleep(300);
  r.closedAfterBackdrop = !(await overlayVisible());

  // 6. shortcut list rendered — overlay was closed by the backdrop click in
  //    step 5, so reopen it first, then count the key badges (14 entries)
  await page.keyboard.press("?");
  await sleep(300);
  r.shortcutRows = await page.evaluate(() =>
    [...document.querySelectorAll("span")].filter((d) => d.className.includes("mono") && d.style.width === "40px").length);

  await browser.close();

  const pass = r.btnExists && !r.openBefore && r.openAfterClick && r.closedAfterEsc
    && r.openAfterHotkey && r.closedAfterBackdrop && r.shortcutRows >= 14;
  console.log(JSON.stringify(r, null, 2));
  console.log(pass ? "P60 VERIFY: PASS" : "P60 VERIFY: FAIL");
  process.exit(pass ? 0 : 1);
})();
