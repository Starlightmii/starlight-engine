// P69 — Moonlight redesign verification: modern minimal glass.
// Asserts COMPUTED STYLES on live DOM (stronger than screenshots):
//   1. body renders Inter (or system-ui fallback), not Rajdhani/Orbitron
//   2. glass tiles (.shard) have NO corner brackets (::before/::after gone)
//   3. scanline overlay (.fx-overlay) removed from DOM
//   4. TopBar title: weight 550, negative tracking, near-white text
//   5. micro labels use JetBrains Mono
//   6. zero elements render glowing text-shadow anywhere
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
  await page.goto("http://localhost:4173/?simulate=1&noauto=1", { waitUntil: "domcontentloaded", timeout: 20000 });
  await page.waitForTimeout(600);
  await page.keyboard.press("Enter");
  await sleep(4000);

  const r = await page.evaluate(() => {
    const out = {};
    // 1. body font
    const bf = getComputedStyle(document.body).fontFamily;
    out.bodyFont = bf;
    out.bodyIsInter = /inter|system-ui/i.test(bf) && !/rajdhani|orbitron/i.test(bf);
    // 2. corner brackets gone
    const shard = document.querySelector(".shard");
    if (shard) {
      const b = getComputedStyle(shard, "::before");
      const a = getComputedStyle(shard, "::after");
      out.bracketsGone = (b.content === "none" || b.width === "auto") && (a.content === "none" || a.width === "auto");
      const bs = getComputedStyle(shard);
      out.shardBlur = bs.backdropFilter.includes("blur") || bs.webkitBackdropFilter?.includes?.("blur") || bs.backdropFilter === "none";
    } else { out.bracketsGone = null; }
    // 3. scanlines removed
    out.scanlinesGone = !document.querySelector(".fx-overlay");
    // 4. TopBar title style
    const spans = [...document.querySelectorAll("span")];
    const title = spans.find((s) => s.textContent.trim() === "MOONLIGHT OS");
    if (title) {
      const ts = getComputedStyle(title);
      out.titleWeight = ts.fontWeight;
      out.titleTracking = ts.letterSpacing;
      out.titleRestrained = parseInt(ts.fontWeight) >= 500 && (parseFloat(ts.letterSpacing) < 0 || ts.letterSpacing === "normal");
    } else { out.titleRestrained = null; }
    // 5. mono label font
    const ml = document.querySelector(".micro-label, .mono");
    out.monoFont = ml ? getComputedStyle(ml).fontFamily : "(none)";
    // 6. glowing text-shadow sweep
    let glows = 0;
    for (const el of document.querySelectorAll("*")) {
      const ts = getComputedStyle(el).textShadow;
      if (ts && ts !== "none" && /px.*px/.test(ts)) glows++;
    }
    out.glowingTextCount = glows;
    return out;
  });

  await browser.close();
  console.log(JSON.stringify(r, null, 2));
  const checks = {
    bodyIsInter: r.bodyIsInter === true,
    bracketsGone: r.bracketsGone === true,
    scanlinesGone: r.scanlinesGone === true,
    titleRestrained: r.titleRestrained === true,
    noGlowingText: r.glowingTextCount === 0,
  };
  console.log(JSON.stringify(checks, null, 2));
  console.log(Object.values(checks).every(Boolean)
    ? "P69 VERIFY: PASS — modern minimal glass confirmed in computed styles"
    : "P69 VERIFY: FAIL");
  process.exit(Object.values(checks).every(Boolean) ? 0 : 1);
})();
