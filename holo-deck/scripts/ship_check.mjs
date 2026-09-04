// Ship check: LIVE production build on :5174 — P14 present, boot runs, no errors.
import { chromium } from "playwright";

const browser = await chromium.launch({
  args: ["--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"],
});
const page = await browser.newPage({ viewport: { width: 1280, height: 800 } });
const errors = [];
page.on("pageerror", (e) => errors.push(String(e)));
await page.goto("http://127.0.0.1:5174/", { waitUntil: "domcontentloaded", timeout: 30000 });
await page.waitForFunction(() => !!document.querySelector(".boot"), null, { timeout: 15000 });
// boot lines arrive one per 170ms (boot.tsx step state) — the div mounts at
// step 0 with only the "HOLO-DECK" header, so probing instantly always read
// false. Wait for line 1 like a human would.
await page.waitForFunction(() => /STARLIGHT OS v0.4/.test(document.querySelector(".boot")?.textContent ?? ""), null, { timeout: 5000 });
const t = await page.evaluate(() => document.querySelector(".boot")?.textContent ?? "");
console.log("boot has STARLIGHT OS:", /STARLIGHT OS v0.4/.test(t));
await page.waitForTimeout(6000); // boot completes ~5×170+500 auto
const after = await page.evaluate(() => {
  const s = window.__holoAppStore?.getState();
  return {
    booted: !document.querySelector(".boot"),
    brand: Array.from(document.querySelectorAll("span,div")).some((e) => /^MOONLIGHT$/.test(e.textContent ?? "")),
    panels: document.querySelectorAll(".panel").length,
    mode: Array.from(document.querySelectorAll(".hud span")).find((e) => /^MODE /.test(e.textContent ?? ""))?.textContent ?? null,
    state: s?.lifeState, online: s?.online,
    cam: window.__holoSceneCam ? JSON.stringify(window.__holoSceneCam()).slice(0, 60) : null,
  };
});
console.log("after boot:", JSON.stringify(after, null, 1));
console.log("page errors:", errors.length ? errors.slice(0, 3) : "none");
await page.screenshot({ path: "/tmp/ship_p14.png" });
await browser.close();
