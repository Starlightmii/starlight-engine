import { chromium } from "playwright";

const browser = await chromium.launch({ headless: true });
const page = await browser.newPage({ viewport: { width: 1280, height: 800 } });
const errs = [];
page.on("pageerror", (e) => errs.push("PE:" + e.message));
page.on("console", (m) => {
  if (m.type() === "error" && !/resource|500|404/i.test(m.text())) errs.push("CE:" + m.text());
});

await page.goto("http://127.0.0.1:5199/?noauto=1", { waitUntil: "networkidle" }).catch(() => {});
await page.waitForTimeout(2500);

// sample center pixel brightness of the current 2d canvas(es)
async function sample() {
  return await page.evaluate(() => {
    const cs = [...document.querySelectorAll("canvas")];
    const out = [];
    for (const c of cs) {
      let ctx;
      try { ctx = c.getContext("2d"); } catch { ctx = null; }
      if (!ctx) { out.push({ cls: c.className, has2d: false, w: c.width, h: c.height }); continue; }
      // brightness across a horizontal strip through center
      let sum = 0, n = 0;
      const y = c.height >> 1;
      const img = ctx.getImageData(0, y, Math.min(c.width, 400), 1).data;
      for (let x = 0; x < img.length; x += 4) { sum += img[x] + img[x + 1] + img[x + 2]; n += 3; }
      const avg = n ? sum / n : 0;
      out.push({ cls: c.className, has2d: true, w: c.width, h: c.height, centerStripAvg: Math.round(avg) });
    }
    return out;
  });
}

// ASCII mode
await page.keyboard.press("a");
await page.waitForTimeout(1200);
console.log("ASCII:", JSON.stringify(await sample()));
await page.screenshot({ path: "/tmp/p1a_ascii_circle.png" });
// persona style
await page.keyboard.press("t");
await page.waitForTimeout(1500);
console.log("ASCII-persona:", JSON.stringify(await sample()));
await page.screenshot({ path: "/tmp/p1a_ascii_field.png" });

// WAVE mode
await page.keyboard.press("w");
await page.waitForTimeout(2000);
console.log("WAVE:", JSON.stringify(await sample()));
await page.screenshot({ path: "/tmp/p1a_wave.png" });

console.log("\nREAL ERRORS (" + errs.length + "):");
for (const e of errs.slice(0, 20)) console.log("  " + e.slice(0, 250));

await browser.close();
process.exit(errs.length === 0 ? 0 : 2);