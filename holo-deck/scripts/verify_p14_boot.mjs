// P14-T6: boot reads the doc §16 line set (STARLIGHT OS v0.4 …) and a click
// mid-boot skips it immediately.
// Usage: node scripts/verify_p14_boot.mjs
import { chromium } from "playwright";

const URL = process.env.HOLO_URL || "http://127.0.0.1:5177/?mock=1&noauto=1";
const EXPECT = [
  "STARLIGHT OS v0.4",
  "wake cores… OK",
  "voice cores… OK",
  "biometric gate… ARMED",
  "gesture bus… STANDBY",
];
const browser = await chromium.launch({
  args: ["--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"],
});
const page = await browser.newPage({ viewport: { width: 1280, height: 800 } });
const errors = [];
page.on("pageerror", (e) => errors.push(String(e)));

let ok = true;
const fail = (m) => { console.error("FAIL: " + m); ok = false; };

// fresh load — boot starts automatically; lines must match the doc set
await page.goto(URL, { waitUntil: "domcontentloaded", timeout: 30000 });
const bootText = () => page.evaluate(() => document.querySelector(".boot")?.textContent ?? "");
// wait for the boot component to mount BEFORE the fixed cadence wait —
// cold vite transform can delay the mount past our window (wall lesson).
await page.waitForFunction(() => !!document.querySelector(".boot"), null, { timeout: 15000 });
await page.waitForTimeout(1800); // 5 lines × 170ms + render headroom
const t1 = await bootText();
console.log("boot text:", JSON.stringify(t1.slice(0, 160)));
for (const line of EXPECT) {
  if (!t1.includes(line)) fail("boot line missing: " + JSON.stringify(line));
}
if (t1.includes("HOLO-DECK v0.1")) fail("old HOLO-DECK v0.1 line still present");

// auto-finish path: fades on its own
await page.waitForFunction(() => !document.querySelector(".boot"), null, { timeout: 8000 }).catch(() => {});
const autoDone = await page.evaluate(() => window.__holoAppStore.getState().booted);
console.log("auto booted:", autoDone);
if (!autoDone) fail("boot did not auto-finish");

// fresh reload — click mid-boot skips instantly
await page.goto(URL, { waitUntil: "domcontentloaded", timeout: 30000 });
await page.waitForTimeout(500); // mid-boot (lines still appearing)
const hasBoot = await page.evaluate(() => !!document.querySelector(".boot"));
console.log("boot visible mid-sequence:", hasBoot);
if (!hasBoot) fail("boot not visible to skip — timing");
await page.mouse.click(640, 400);
await page.waitForTimeout(250);
const skipped = await page.evaluate(() => ({
  bootGone: !document.querySelector(".boot"),
  booted: window.__holoAppStore.getState().booted,
}));
console.log("skipped:", JSON.stringify(skipped));
if (!skipped.bootGone) fail("click did not skip the boot overlay");
if (!skipped.booted) fail("store not booted after skip");

if (errors.length) fail("pageerrors: " + errors.join(" | "));
await browser.close();
console.log(ok ? "BOOT OK" : "BOOT FAILED");
process.exit(ok ? 0 : 1);
