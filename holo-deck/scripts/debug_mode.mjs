// Debug: why does graphView never settle to GLOBAL after 'g' in p14_mode's
// exact conditions (mock+noauto, paused, swiftshader)?
import { chromium } from "playwright";

const URL = "http://127.0.0.1:5177/?mock=1&noauto=1";
const browser = await chromium.launch({
  args: ["--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"],
});
const page = await browser.newPage({ viewport: { width: 1280, height: 800 } });
const errors = [];
page.on("pageerror", (e) => errors.push(String(e)));
await page.goto(URL, { waitUntil: "domcontentloaded", timeout: 30000 });
await page.evaluate(() => { window.__holoMockPaused = true; });
await page.waitForTimeout(2500);
await page.keyboard.press("g");
for (let i = 0; i < 14; i++) {
  const s = await page.evaluate(() => ({
    gv: window.__holoAppStore.getState().graphView,
    view: window.__holoAppStore.getState().view,
    fps: window.__holoAppStore.getState().fps,
    tier: window.__holoAppStore.getState().tier,
    caption: window.__holoAppStore.getState().warpCaption,
    raf: typeof window.__holoRaf,
  }));
  console.log(i + ":", JSON.stringify(s));
  await page.waitForTimeout(1000);
}
console.log("errors:", errors);
await browser.close();
