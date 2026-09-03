// P14-T2: TopBar shows the MOONLIGHT brand wordmark always, with a secondary
// persona tag that reads ZERO TWO ONLINE / MOONLIGHT ONLINE; wordmark keeps its
// persona-tinted color and re-tints on persona swap.
// Usage: node scripts/verify_p14_topbar.mjs
import { chromium } from "playwright";

const URL = process.env.HOLO_URL || "http://127.0.0.1:5177/?mock=1";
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

const read = () => page.evaluate(() => {
  const head = document.querySelector(".hud .head-font");
  const tag = document.querySelector(".hud .head-font + .mono");
  return {
    word: head?.textContent ?? null,
    tag: tag?.textContent ?? null,
    color: head ? getComputedStyle(head).color : null,
  };
});

const a = await read();
console.log("persona=moonlight:", JSON.stringify(a));
if (a.word !== "MOONLIGHT") fail("wordmark is " + JSON.stringify(a.word) + ", expected MOONLIGHT");
if (a.tag !== "MOONLIGHT ONLINE") fail("tag is " + JSON.stringify(a.tag) + ", expected MOONLIGHT ONLINE");

await page.evaluate(() => window.__holoAppStore.getState().togglePersona());
await page.waitForTimeout(1200); // 0.8s color transition
const b = await read();
console.log("persona=zero_two:", JSON.stringify(b));
if (b.word !== "MOONLIGHT") fail("wordmark changed with persona — must stay MOONLIGHT, got " + JSON.stringify(b.word));
if (b.tag !== "ZERO TWO ONLINE") fail("tag is " + JSON.stringify(b.tag) + ", expected ZERO TWO ONLINE");
if (b.color === a.color) fail("wordmark color did not re-tint on persona swap");

if (errors.length) fail("pageerrors: " + errors.join(" | "));
await browser.close();
console.log(ok ? "TOPBAR OK" : "TOPBAR FAILED");
process.exit(ok ? 0 : 1);
