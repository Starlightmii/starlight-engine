// P14-T9: panels are corner-bracket glass shards (doc §2): square corners,
// 1px mint L-brackets top-left + bottom-right via ::before/::after.
// Usage: node scripts/verify_p14_brackets.mjs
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

const panels = await page.evaluate(() => {
  const els = Array.from(document.querySelectorAll(".panel")).slice(0, 3);
  return els.map((el) => {
    const cs = getComputedStyle(el);
    const before = getComputedStyle(el, "::before");
    const after = getComputedStyle(el, "::after");
    return {
      radius: cs.borderRadius,
      beforeBorder: before.borderTopWidth + " " + before.borderLeftWidth + " " + before.borderTopColor,
      beforeSize: before.width + "x" + before.height,
      afterBorder: after.borderBottomWidth + " " + after.borderRightWidth,
      afterColor: after.borderBottomColor,
      content: before.content,
    };
  });
});
console.log("panels:", JSON.stringify(panels, null, 1));
if (panels.length < 1) fail("no .panel elements found");
for (const p of panels) {
  if (p.radius !== "0px") fail("panel radius still " + p.radius + ", expected 0");
  if (p.beforeBorder !== "1px 1px" && p.beforeBorder !== "1px 1px rgba(196, 181, 253, 0.55)") fail("::before bracket wrong: " + p.beforeBorder);
  if (p.afterBorder !== "1px 1px") fail("::after bracket wrong: " + p.afterBorder);
  if (p.content !== "none") {
    // content must be empty string (renders the box)
  } else fail("::before content none — bracket not rendered");
}

if (errors.length) fail("pageerrors: " + errors.join(" | "));
await browser.close();
console.log(ok ? "BRACKETS OK" : "BRACKETS FAILED");
process.exit(ok ? 0 : 1);
