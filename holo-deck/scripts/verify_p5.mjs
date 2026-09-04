// HOLO-DECK P5 verify — full-stack regression + perf + responsive + boot.
import { chromium } from "playwright";

const browser = await chromium.launch({ headless: true, args: [
  "--use-gl=angle", "--use-angle=gl", "--ignore-gpu-blocklist",
] });

// ── 1. desktop: boot sequence → deck, all panels, fps, RAM ──
const page = await browser.newPage({ viewport: { width: 1280, height: 800 } });
const errs = [];
page.on("pageerror", (e) => errs.push("PE:" + e.message));
page.on("console", (m) => {
  if (m.type() === "error" && !/resource|500|404|WebSocket|EventSource|net::|ERR_/i.test(m.text())) errs.push("CE:" + m.text());
});

await page.goto("http://127.0.0.1:5177/?mock=1", { waitUntil: "load", timeout: 30000 }).catch(() => {});
// boot lines render at 170ms cadence — P14-T6 reordered the set and renamed
// the engine-truth tail ("ENGINE LINK ESTABLISHED", not "SSE"). Poll for the
// engine line or any P14 OS line instead of a fixed 1100ms substring guess.
let bootSeen = false;
for (let i = 0; i < 12 && !bootSeen; i++) {
  bootSeen = await page.evaluate(() =>
    [...document.querySelectorAll(".boot .mono div")].some((d) =>
      /ENGINE LINK ESTABLISHED|POLLING MODE|ENGINE OFFLINE|STARLIGHT OS/.test(d.textContent ?? "")));
  if (!bootSeen) await page.waitForTimeout(250);
}
await page.waitForTimeout(6500); // boot (1.5s) + settle

const deck = await page.evaluate(() => {
  const c = document.querySelector("canvas");
  return {
    bootGone: !document.querySelector(".boot"),
    canvas: !!c,
    panels: [...document.querySelectorAll(".panel-title")].map((e) => e.textContent),
    scanlines: !!document.querySelector(".fx-overlay"),
    footer: document.querySelector(".hud-row:last-child .mono")?.textContent ?? "",
  };
});
// fps + heap from the app (footer reads store fps; heap via performance API)
const perf = await page.evaluate(async () => {
  const st = (window).__holoAppStore;
  let fps = null;
  for (let i = 0; i < 3; i++) {
    await new Promise((r) => setTimeout(r, 700));
    fps = st?.getState().fps ?? null;
  }
  const mem = performance.memory ? Math.round(performance.memory.usedJSHeapSize / 1048576) : null;
  return { fps, heapMB: mem };
});
console.log("boot lines seen:", bootSeen);
console.log("deck:", JSON.stringify(deck));
console.log("perf:", JSON.stringify(perf));
await page.screenshot({ path: "/tmp/holodeck_p5_final.png" });

// ── 2. mobile viewport: panels wrap, no overflow crash ──
const mob = await browser.newPage({ viewport: { width: 420, height: 800 }, isMobile: true, hasTouch: true });
mob.on("pageerror", (e) => errs.push("MOB-PE:" + e.message));
await mob.goto("http://127.0.0.1:5177/?mock=1", { waitUntil: "load", timeout: 30000 }).catch(() => {});
await mob.waitForTimeout(5000);
const mobState = await mob.evaluate(() => ({
  canvas: !!document.querySelector("canvas"),
  panels: document.querySelectorAll(".panel").length,
  overflowX: document.documentElement.scrollWidth > document.documentElement.clientWidth,
}));
console.log("mobile:", JSON.stringify(mobState));
await mob.screenshot({ path: "/tmp/holodeck_p5_mobile.png" });

// ── 3. engine-offline page (no mock, engine down): observer mode, no crash ──
const off = await browser.newPage({ viewport: { width: 1280, height: 800 } });
off.on("pageerror", (e) => errs.push("OFF-PE:" + e.message));
// P13: the engine is live now — simulate the outage at the network layer:
// abort every /engine/ fetch + SSE so the app truly goes offline.
await off.route("**/engine/**", (route) => route.abort());
await off.goto("http://127.0.0.1:5177/", { waitUntil: "load", timeout: 30000 }).catch(() => {});
await off.waitForTimeout(6000);
const offState = await off.evaluate(() => {
  const s = window.__holoAppStore?.getState?.();
  return {
    lifeState: s?.lifeState ?? null, online: s?.online ?? null,
    caption: document.querySelector(".state-caption, [class*=caption]")?.textContent ?? "",
    footer: document.querySelector(".hud-row:last-child .mono")?.textContent ?? "",
    panels: document.querySelectorAll(".panel").length,
  };
});
console.log("engine-offline page:", JSON.stringify(offState));
await off.screenshot({ path: "/tmp/holodeck_p5_offline.png" });

console.log("\npage errors:", errs.length, errs.slice(0, 4));
await browser.close();

const pass =
  errs.length === 0 &&
  bootSeen === true &&
  deck.bootGone === true && deck.canvas === true && deck.panels.length >= 5 &&
  (perf.fps === null || perf.fps >= 15) &&
  mobState.canvas === true && mobState.overflowX === false &&
  offState.panels >= 5 && (offState.lifeState === "OFFLINE" || /OFFLINE|DISCONNECTED/i.test(offState.caption));
console.log(pass ? "\nPASS — P5 polish + full regression" : "\nFAIL — see above");
process.exit(pass ? 0 : 2);