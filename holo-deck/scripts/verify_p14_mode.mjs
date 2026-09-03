// P14-T3: MODE badge shows GLOBAL when the mind graph is open (doc §4 list:
// SPHERE / GALAXY / ASCII / GLOBAL), including during the WARP transit, and
// returns to the sphere label during the return warp.
// Headless SwiftShader runs slow (~10fps) — warp is fixed-dt (16ms/frame × ~91
// frames), so wall time is ~9s: poll to completion, never fixed waits.
// Usage: node scripts/verify_p14_mode.mjs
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
await page.waitForTimeout(2500);

let ok = true;
const fail = (m) => { console.error("FAIL: " + m); ok = false; };

const mode = () => page.evaluate(() => {
  const spans = Array.from(document.querySelectorAll(".hud span"));
  const el = spans.find((s) => /^MODE /.test(s.textContent ?? ""));
  return el ? el.textContent.trim() : null;
});
const waitFor = async (fn, desc, timeout = 20000) => {
  const start = Date.now();
  for (;;) {
    const v = await fn();
    if (v) return v;
    if (Date.now() - start > timeout) throw new Error("timeout waiting for " + desc);
    await page.waitForTimeout(250);
  }
};

const m0 = await mode();
console.log("initial:", m0);
if (m0 !== "MODE SPHERE") fail("initial badge is " + JSON.stringify(m0) + ", expected MODE SPHERE");

await page.keyboard.press("g");
const mWarp = await waitFor(() => mode().then((m) => (m === "MODE GLOBAL" ? m : null)), "MODE GLOBAL during warp");
console.log("during warp:", mWarp);
const settled = await waitFor(
  () => page.evaluate(() => window.__holoAppStore.getState().graphView === "GLOBAL"),
  "graphView settles to GLOBAL",
);
console.log("settled global:", settled);
const mG = await mode();
if (mG !== "MODE GLOBAL") fail("settled GLOBAL badge is " + JSON.stringify(mG));

await page.keyboard.press("Escape");
// during the RETURN warp the destination is the sphere view again
let sawReturnWarp = false;
for (let i = 0; i < 60; i++) {
  const st = await page.evaluate(() => {
    const s = window.__holoAppStore.getState();
    const spans = Array.from(document.querySelectorAll(".hud span"));
    const el = spans.find((s) => /^MODE /.test(s.textContent ?? ""));
    return { gv: s.graphView, badge: el?.textContent.trim() };
  });
  if (st.gv === "WARP" && st.badge === "MODE SPHERE") { sawReturnWarp = true; break; }
  if (st.gv === "WARP") { /* keep polling — badge may flip on next frame */ }
  await page.waitForTimeout(150);
}
console.log("return warp showed MODE SPHERE:", sawReturnWarp);
if (!sawReturnWarp) fail("never observed MODE SPHERE during return warp");
await waitFor(() => page.evaluate(() => window.__holoAppStore.getState().graphView === "PERSONA"), "return to PERSONA");
const mEnd = await mode();
console.log("after return:", mEnd);
if (mEnd !== "MODE SPHERE") fail("after return badge is " + JSON.stringify(mEnd) + ", expected MODE SPHERE");

if (errors.length) fail("pageerrors: " + errors.join(" | "));
await browser.close();
console.log(ok ? "MODE BADGE OK" : "MODE BADGE FAILED");
process.exit(ok ? 0 : 1);
