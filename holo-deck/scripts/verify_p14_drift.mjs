// P14-T8: camera idle drift (very slow, ±0.9 x / ±0.35 y, ~3.5min cycle)
// + speaking breath (camZ oscillation while SPEAKING — inherited behavior,
// assert it still exists). Drift must stay tiny — never dizzying.
// Usage: node scripts/verify_p14_drift.mjs
import { chromium } from "playwright";

const URL = process.env.HOLO_URL || "http://127.0.0.1:5177/?mock=1&noauto=1";
const browser = await chromium.launch({
  args: ["--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"],
});
const page = await browser.newPage({ viewport: { width: 1280, height: 800 } });
const errors = [];
page.on("pageerror", (e) => errors.push(String(e)));

await page.goto(URL, { waitUntil: "domcontentloaded", timeout: 30000 });
await page.evaluate(() => { window.__holoMockPaused = true; });
await page.waitForTimeout(3000);

let ok = true;
const fail = (m) => { console.error("FAIL: " + m); ok = false; };
const cam = () => page.evaluate(() => window.__holoSceneCam?.());

// idle: two reads several seconds apart differ, but drift stays within the
// tiny amplitude band around home (x:±0.9, y:2.6±0.35)
const a = await cam();
await page.waitForTimeout(6000);
const b = await cam();
console.log("idle a:", JSON.stringify(a));
console.log("idle b:", JSON.stringify(b));
if (a && b) {
  const moved = Math.abs(b.x - a.x) > 0.001 || Math.abs(b.y - a.y) > 0.001;
  console.log("drift moving:", moved);
  if (!moved) fail("camera is frozen — no idle drift");
  if (Math.abs(b.x) > 1.2) fail("drift x amplitude too large: " + b.x);
  if (Math.abs(b.y - 2.6) > 0.6) fail("drift y amplitude too large: " + b.y);
} else fail("__holoSceneCam missing");

// speaking: drive mock SPEAKING → camZ oscillates
await page.evaluate(() => {
  const s = window.__holoAppStore.getState();
  s.ingestEvent?.("StateChanged", { state: "SPEAKING" }, undefined, true);
  // direct belt-and-braces: set the store fields the tick reads
  window.__holoAppStore.setState({ lifeState: "SPEAKING", speaking: true });
});
await page.waitForTimeout(800);
const z1 = await cam();
await page.waitForTimeout(1200);
const z2 = await cam();
console.log("speaking z1:", z1?.z, "z2:", z2?.z);
if (z1 && z2) {
  const dz = Math.abs(z2.z - z1.z);
  console.log("speaking camZ delta:", dz.toFixed(4));
  if (dz < 0.005) fail("no speaking breath detected (dz=" + dz + ")");
}

if (errors.length) fail("pageerrors: " + errors.join(" | "));
await browser.close();
console.log(ok ? "DRIFT OK" : "DRIFT FAILED");
process.exit(ok ? 0 : 1);
