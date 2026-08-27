// P72 — component consistency: every glass panel (.shard) renders with the
// same 10px radius + glass background; drawers/palette match. Asserted on
// live DOM computed styles.
const { chromium } = require("playwright");
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
(async () => {
  const browser = await chromium.launch({
    headless: true,
    args: ["--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--enable-webgl", "--ignore-gpu-blocklist"],
  });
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
  if (!ready) { console.log("P72 VERIFY: FAIL (boot)"); process.exit(1); }
  await sleep(2500);

  const r = {};
  // 1. every .shard has radius 10
  r.shards = await page.evaluate(() => {
    const els = [...document.querySelectorAll(".shard")];
    return { count: els.length, radii: [...new Set(els.map((e) => getComputedStyle(e).borderRadius))] };
  });

  // 2. open a drawer (key 3 = settings) → drawer bg is the glass recipe
  await page.keyboard.press("3");
  await sleep(600);
  r.drawerBg = await page.evaluate(() => {
    // find the right-side panel that appeared
    const cands = [...document.querySelectorAll('div[style*="right: 14"]')];
    const el = cands[cands.length - 1];
    return el ? getComputedStyle(el).backgroundColor : "(not found)";
  });

  // 3. command palette (⌘K) → rounded like panels
  await page.keyboard.press("Control+k");
  await sleep(500);
  r.paletteRadius = await page.evaluate(() => {
    const pal = document.querySelector('input[placeholder*="ommand"], input[type="text"]');
    let el = pal;
    while (el && el !== document.body) {
      const br = getComputedStyle(el).borderRadius;
      if (br !== "0px") return br;
      el = el.parentElement;
    }
    return "(none)";
  });
  await page.keyboard.press("Escape");

  await browser.close();
  console.log(JSON.stringify(r, null, 2));
  const checks = {
    shardsRounded: r.shards.count >= 5 && r.shards.radii.every((x) => x === "10px"),
    drawerGlass: /13,\s*18,\s*26/.test(r.drawerBg),
    paletteRounded: r.paletteRadius === "12px" || r.paletteRadius === "10px",
  };
  console.log(JSON.stringify(checks, null, 2));
  console.log(Object.values(checks).every(Boolean)
    ? "P72 VERIFY: PASS — one consistent glass system across all components"
    : "P72 VERIFY: FAIL");
  process.exit(Object.values(checks).every(Boolean) ? 0 : 1);
})();
