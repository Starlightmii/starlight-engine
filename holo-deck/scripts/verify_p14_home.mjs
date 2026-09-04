// P14-T5: click empty space = eased return to core (pan/zoom/camY reset).
// Order matters: shift-pan FIRST (its trailing up-click lands inside the
// hover gate at zoom 1 — ripple only), THEN wheel-out (corner becomes true
// empty space), then the corner click triggers the eased return.
// Usage: node scripts/verify_p14_home.mjs
import { chromium } from "playwright";

const URL = process.env.HOLO_URL || "http://127.0.0.1:5177/?mock=1&noauto=1&nodrift=1";
const browser = await chromium.launch({
  args: ["--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"],
});
const page = await browser.newPage({ viewport: { width: 1280, height: 800 } });
const errors = [];
page.on("pageerror", (e) => errors.push(String(e)));

await page.goto(URL, { waitUntil: "domcontentloaded", timeout: 30000 });
await page.evaluate(() => { window.__holoMockPaused = true; });
await page.waitForTimeout(2500);

let ok = true;
const fail = (m) => { console.error("FAIL: " + m); ok = false; };
const cam = () => page.evaluate(() => window.__holoSceneCam?.());
const near = (a, b, eps) => a !== undefined && b !== undefined && Math.abs(a - b) < eps;

// 1) shift-pan away (trailing up-click at zoom 1 lands inside hover gate → ripple, no reset)
await page.mouse.move(640, 400);
await page.keyboard.down("Shift");
await page.mouse.down();
await page.mouse.move(940, 330, { steps: 8 });
await page.mouse.up();
await page.keyboard.up("Shift");
await page.waitForTimeout(1000);
const panned = await cam();
console.log("panned cam:", JSON.stringify(panned));
if (panned && Math.abs(panned.x) < 0.5) fail("pan did not move camera x");

// 2) wheel-out (camZ grows; corner leaves the hover gate → true empty space)
await page.mouse.move(640, 400);
await page.mouse.wheel(0, 900);
// wait for the zoom ease to run its course (swiftshader ticks slow)
for (let i = 0; i < 40; i++) {
  const c = await cam();
  if (c && c.z > 20.5) break;
  await page.waitForTimeout(250);
}
const away = await cam();
console.log("away cam:", JSON.stringify(away));
if (away && away.z < 20) fail("wheel-out did not grow camZ enough: " + away.z);
if (away && Math.abs(away.x - panned.x) > 0.05) fail("wheel-out lost the pan? x=" + away.x + " vs " + panned.x);

// 3) click far corner (empty) → eased return home
await page.mouse.move(30, 770);
await page.mouse.click(30, 770);
await page.waitForTimeout(600);
const mid = await cam();
console.log("mid cam (~0.6s):", JSON.stringify(mid));
// wait for the ease tail: z glides home at headless fps; poll to settle
// (was a fixed 2500ms — too short when swiftshader runs the tick slow).
let home;
for (let i = 0; i < 40; i++) {
  home = await cam();
  if (near(home?.z, 17, 0.6)) break;
  await page.waitForTimeout(250);
}
console.log("home cam:", JSON.stringify(home));
if (!near(home?.x, 0, 0.05)) fail("cam x did not return home: " + home?.x);
if (!near(home?.y, 2.6, 0.1)) fail("cam y did not return to 2.6: " + home?.y);
if (!near(home?.z, 17, 1.4)) fail("cam z did not return to ~17: " + home?.z);
if (mid && away && home) {
  const easedX = Math.abs(mid.x - away.x) > 0.1 && Math.abs(mid.x - home.x) > 0.05;
  console.log("eased return observed:", easedX);
}

if (errors.length) fail("pageerrors: " + errors.join(" | "));
await browser.close();
console.log(ok ? "HOME OK" : "HOME FAILED");
process.exit(ok ? 0 : 1);
