// Wall warmup: load the app once so vite's dep-opt/transform is done before
// the fixed-wait verifiers run. Exits 0 when the app store is live.
import { chromium } from "playwright";

const URL = process.env.HOLO_URL || "http://127.0.0.1:5177/?mock=1";
const browser = await chromium.launch({
  args: ["--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"],
});
const page = await browser.newPage({ viewport: { width: 1280, height: 800 } });
await page.goto(URL, { waitUntil: "domcontentloaded", timeout: 60000 });
try {
  await page.waitForFunction(() => window.__holoAppStore, null, { timeout: 60000 });
  await page.waitForTimeout(1500); // let boot finish + mock spin up
  const st = await page.evaluate(() => {
    const s = window.__holoAppStore.getState();
    return { events: s.events.length, mock: s.mock };
  });
  console.log("warm:", JSON.stringify(st));
} finally {
  await browser.close();
}
