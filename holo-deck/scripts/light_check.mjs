// Snapshot the sphere in each shape mode for lighting inspection.
import { chromium } from "playwright";

const browser = await chromium.launch({
  args: ["--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"],
});
const page = await browser.newPage({ viewport: { width: 1280, height: 800 } });
await page.goto("http://127.0.0.1:5174/", { waitUntil: "domcontentloaded", timeout: 30000 });
await page.waitForFunction(() => !document.querySelector(".boot"), null, { timeout: 20000 });
await page.keyboard.press("h"); // hide UI chrome — sphere only
await page.waitForTimeout(1500);

// sample center-pixel brightness per shape (2=sphere)
for (const key of ["1", "2", "3", "4"]) {
  await page.keyboard.press(key);
  await page.waitForTimeout(1200);
  const stats = await page.evaluate(() => {
    const c = document.querySelector("canvas");
    if (!c) return null;
    const g = c.getContext("webgl2") || c.getContext("webgl");
    // readPixels center patch
    const w = c.width, h = c.height;
    const px = new Uint8Array(4 * 81); // 9x9 patch at center
    g.readPixels(Math.floor(w / 2) - 4, Math.floor(h / 2) - 4, 9, 9, g.RGBA, g.UNSIGNED_BYTE, px);
    let sum = 0, mx = 0;
    for (let i = 0; i < 81; i++) {
      const v = px[i * 4]; // red channel
      sum += v; if (v > mx) mx = v;
    }
    return { centerAvg: Math.round(sum / 81), centerMax: mx };
  });
  await page.screenshot({ path: `/tmp/sphere_light_${key}.png` });
  console.log(`shape ${key}:`, JSON.stringify(stats));
}
await browser.close();
