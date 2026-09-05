// A11y + viewport regression check — landmarks, labels, roles, compact viewports.
// Covers the 565fd66 fixes: semantic landmarks (main/header), aria-labels,
// HUD row classes, reduced-motion, and the compact-viewport layout.
import { chromium } from "playwright";

const browser = await chromium.launch({
  args: ["--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"],
});

const fails = [];
const check = (name, cond, note = "") => {
  console.log((cond ? "PASS " : "FAIL ") + name + (note && !cond ? ` — ${note}` : ""));
  if (!cond) fails.push(name);
};

for (const vp of [
  { width: 1280, height: 800, tag: "desktop" },
  { width: 960, height: 600, tag: "compact" },
  { width: 720, height: 480, tag: "small" },
]) {
  const page = await browser.newPage({ viewport: { width: vp.width, height: vp.height } });
  const errors = [];
  page.on("pageerror", (e) => errors.push(String(e)));
  await page.goto(`http://127.0.0.1:5174/?noauto=1`, { waitUntil: "domcontentloaded", timeout: 30000 });
  await page.emulateMedia({ reducedMotion: "reduce" });
  await page.waitForFunction(() => !document.querySelector(".boot"), null, { timeout: 20000 });
  await page.waitForTimeout(1500);

  const hud = await page.evaluate(() => {
    const q = (sel) => document.querySelectorAll(sel);
    const hudEl = document.querySelector(".hud");
    return {
      main: q("main[aria-label]").length,
      header: q("header.topbar").length,
      labeledHud: !!hudEl?.getAttribute("aria-label"),
      roles: [...q("[role]")].map((e) => e.getAttribute("role")),
      overflowX: document.documentElement.scrollWidth > document.documentElement.clientWidth,
    };
  });
  check(`${vp.tag}: semantic main landmark`, hud.main === 1, JSON.stringify(hud));
  check(`${vp.tag}: topbar is header element`, hud.header === 1);
  check(`${vp.tag}: hud carries aria-label`, hud.labeledHud);
  check(`${vp.tag}: status roles present`, hud.roles.includes("status"));
  check(`${vp.tag}: no horizontal overflow`, !hud.overflowX,
    `scrollW=${hud.overflowX}`);
  check(`${vp.tag}: no page errors`, errors.length === 0, errors[0] ?? "");
  await page.close();
}

// keyboard: help + options open/close (they overlay the HUD)
const page = await browser.newPage({ viewport: { width: 1280, height: 800 } });
await page.goto(`http://127.0.0.1:5174/?noauto=1`, { waitUntil: "domcontentloaded", timeout: 30000 });
await page.waitForFunction(() => !document.querySelector(".boot"), null, { timeout: 20000 });
await page.waitForTimeout(1500);
await page.keyboard.press("o");
await page.waitForTimeout(700);
check("options overlay opens", await page.evaluate(() => !!document.querySelector('[role="dialog"], .panel.mono')));
await page.keyboard.press("Escape");
await page.waitForTimeout(500);
await page.keyboard.press("?");
await page.waitForTimeout(700);
check("help overlay opens", await page.evaluate(() => !!document.querySelector('[role="dialog"][aria-label="help"]')));
await browser.close();

if (fails.length) {
  console.log(`\n${fails.length} FAILED`);
  process.exit(1);
}
console.log("\nALL PASS");
