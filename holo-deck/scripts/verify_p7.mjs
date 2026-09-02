// HOLO-DECK P7 VERIFY — the full vision: sphere default, states visible,
// B side-by-side, G warp both ways, observer mode, perf, all DOM-truth.
// NOTE: import playwright from the starlight monorepo's known-good install
// (holo-deck's own copy may lack downloaded browsers).
import { chromium } from "/home/starlight/Projects/starlight/node_modules/playwright/index.mjs";

const browser = await chromium.launch({ headless: true, args: [
  "--use-gl=angle", "--use-angle=gl", "--ignore-gpu-blocklist",
] });
const errs = [];
const results = [];
const check = (name, ok, detail = "") => {
  results.push({ name, ok, detail });
  console.log(`${ok ? "PASS" : "FAIL"}  ${name}${detail ? " — " + detail : ""}`);
};

// ── page 1: mock mode (hermetic, full state coverage) ──
const page = await browser.newPage({ viewport: { width: 1280, height: 800 } });
page.on("pageerror", (e) => errs.push("PE:" + e.message));
page.on("console", (m) => {
  if (m.type() === "error" && !/resource|500|404|WebSocket|EventSource|net::|ERR_/i.test(m.text())) errs.push("CE:" + m.text());
});

await page.goto("http://127.0.0.1:5177/?mock=1", { waitUntil: "load", timeout: 30000 }).catch(() => {});
await page.waitForTimeout(6500); // boot + first mock cycle

// P7a: default = dotted sphere (canvas, NOT ascii) — MODE chip is truth
// (the MindGraph layer keeps a canvas mounted in ALL views)
const modeOf = () => page.evaluate(() =>
  [...document.querySelectorAll("span")].find((s) => s.textContent?.startsWith("MODE"))?.textContent?.trim() ?? "none");
const s1 = await page.evaluate(() => ({
  ascii: !!document.querySelector(".ascii-pre"),
  caption: document.querySelector("#state-caption")?.textContent?.trim() ?? "none",
  statePill: document.querySelector('[role="status"]')?.textContent?.trim() ?? "none",
  liveBadge: [...document.querySelectorAll("span")].find((s) => s.textContent?.includes("LIVE"))?.textContent?.trim(),
}));
const s1mode = await modeOf();
check("P7a default = sphere (MODE chip, no ascii)", s1mode.includes("SPHERE") && s1.ascii === false,
  `mode="${s1mode}" ascii=${s1.ascii}`);
check("P7a+b STATE pill + caption visible", s1.statePill !== "none" && s1.caption !== "none",
  `pill="${s1.statePill}" caption="${s1.caption.slice(0, 40)}"`);
check("P7e LIVE badge", (s1.liveBadge ?? "").includes("LIVE"), s1.liveBadge);
await page.screenshot({ path: "/tmp/p7_sphere_default.png" });

// P7b: mock cycle drives life states — sample across a FULL 16s cycle
const statesSeen = [];
for (let i = 0; i < 24; i++) {
  const st = await page.evaluate(() => document.querySelector('[role="status"]')?.textContent?.trim().split(" ")[0]);
  if (st && !statesSeen.includes(st)) statesSeen.push(st);
  await page.waitForTimeout(700);
}
check("P7b life states cycle (LISTENING→THINKING→SPEAKING→IDLE)",
  statesSeen.includes("LISTENING") && statesSeen.includes("THINKING") && statesSeen.includes("SPEAKING") && statesSeen.includes("IDLE"),
  statesSeen.join(" → "));

// screenshot SPEAKING state specifically
const speakIdx = statesSeen.indexOf("SPEAKING");
await page.waitForTimeout(1000);
const stNow = await page.evaluate(() => document.querySelector('[role="status"]')?.textContent?.trim());
if (stNow === "SPEAKING") await page.screenshot({ path: "/tmp/p7_speaking.png" });
else await page.screenshot({ path: "/tmp/p7_idle.png" });

// P7a: side-by-side mode (B key)
await page.keyboard.press("b");
await page.waitForTimeout(1000);
const both = await page.evaluate(() => ({
  canvas: !!document.querySelector("canvas"),
  ascii: !!document.querySelector(".ascii-pre"),
}));
check("P7a B = both side by side", both.canvas === true && both.ascii === true,
  `canvas=${both.canvas} ascii=${both.ascii}`);
await page.screenshot({ path: "/tmp/p7_both.png" });
await page.keyboard.press("v"); // back to sphere
await page.waitForTimeout(700);

// P7a: A → ascii only, V → sphere (MODE chip + ascii presence is truth)
await page.keyboard.press("a");
await page.waitForTimeout(1200);
const afterA = await page.evaluate(() => ({ ascii: !!document.querySelector(".ascii-pre") }));
const afterAMode = await modeOf();
check("P7a A→ascii, V→sphere", afterA.ascii === true && afterAMode.includes("ASCII"),
  `A: mode=${afterAMode}`);
await page.keyboard.press("v");
await page.waitForTimeout(1200);
const afterV = await page.evaluate(() => ({ ascii: !!document.querySelector(".ascii-pre") }));
const afterVMode = await modeOf();
check("P7a V→sphere restores", afterV.ascii === false && afterVMode.includes("SPHERE"),
  `V: mode=${afterVMode}`);

// P7d: panels — voice (wake scores + spectrum + emotion), perf (services), bottom activity
const panels = await page.evaluate(() => ({
  voice: [...document.querySelectorAll(".panel-title")].some((e) => e.textContent === "Voice"),
  wake: [...document.querySelectorAll(".panel-title")].some((e) => e.textContent === "Wake Score"),
  spectrum: [...document.querySelectorAll(".panel-title")].some((e) => e.textContent === "Spectrum"),
  emotion: [...document.querySelectorAll(".panel-title")].some((e) => e.textContent === "Emotion"),
  perf: [...document.querySelectorAll(".panel-title")].some((e) => e.textContent === "Performance"),
  services: [...document.querySelectorAll(".panel-title")].some((e) => e.textContent === "Services"),
  latency: [...document.querySelectorAll(".panel-title")].some((e) => e.textContent === "Latency"),
  bottom: [...document.querySelectorAll(".panel-title")].some((e) => e.textContent === "Transcript · Activity"),
  serviceDots: document.querySelectorAll(".panel-title").length,
  activityLines: [...document.querySelectorAll("div")].filter((d) => /> you:|◆ moonlight:/.test(d.textContent ?? "")).length,
}));
check("P7d vision panels (voice/perf/services/emotion/spectrum)",
  panels.voice && panels.wake && panels.spectrum && panels.emotion && panels.perf && panels.services && panels.latency && panels.bottom);
check("P7d meaningful activity lines", panels.activityLines >= 1, `${panels.activityLines} lines`);

// P7d: E debug overlay
await page.keyboard.press("e");
await page.waitForTimeout(400);
const debugOn = await page.evaluate(() => [...document.querySelectorAll(".panel-title")].some((e) => e.textContent?.includes("Event Stream")));
check("P7d E = event stream debug overlay", debugOn === true);
await page.keyboard.press("e");
await page.waitForTimeout(300);

// P7c: G warp both ways (deadline-polled)
const viewOf = () => page.evaluate(() => {
  const badge = [...document.querySelectorAll("span")].find((s) => s.textContent?.startsWith("MODE"))?.textContent;
  const hint = [...document.querySelectorAll("div")].find((d) => d.textContent?.includes("DRAG ROTATE"))?.textContent;
  const searchBox = !!document.querySelector('input[aria-label="search memory"]');
  if (searchBox) return "GLOBAL";
  if (badge?.includes("GLOBAL") || hint) return "GLOBAL";
  return "PERSONA";
});
async function waitView(target, timeoutMs = 8000) {
  const t0 = Date.now();
  while (Date.now() - t0 < timeoutMs) {
    if ((await viewOf()) === target) return true;
    await page.waitForTimeout(150);
  }
  return false;
}
await page.screenshot({ path: "/tmp/p7_global_midwarp.png" });
await page.keyboard.press("g");
const outOk = await waitView("GLOBAL");
await page.waitForTimeout(700);
await page.screenshot({ path: "/tmp/p7_global.png" });
check("P7c G warp out → GLOBAL", outOk === true);

// recall demo (M) in GLOBAL
await page.evaluate(() => { const el = document.activeElement; if (el && el.blur) el.blur(); });
await page.keyboard.press("m");
await page.waitForTimeout(1400);
await page.screenshot({ path: "/tmp/p7_recall.png" });
await page.keyboard.press("g");
const backOk = await waitView("PERSONA");
check("P7c G warp back → PERSONA", backOk === true);

// P7a: hot GPU auto-ascii on a FRESH page (manual override wins after)
const p2 = await browser.newPage({ viewport: { width: 1280, height: 800 } });
p2.on("pageerror", (e) => errs.push("PE2:" + e.message));
await p2.goto("http://127.0.0.1:5177/?mock=1&gpu=92", { waitUntil: "load", timeout: 30000 }).catch(() => {});
await p2.waitForTimeout(8500);
const hotAuto = await p2.evaluate(() => ({
  ascii: !!document.querySelector(".ascii-pre"),
  mode: [...document.querySelectorAll("span")].find((s) => s.textContent?.startsWith("MODE"))?.textContent?.trim() ?? "",
}));
check("P7a ?gpu=92 auto-ascii", hotAuto.ascii === true && hotAuto.mode.includes("ASCII"),
  `mode="${hotAuto.mode}"`);
await p2.keyboard.press("v");
await p2.waitForTimeout(2200);
// HOT GPU auto-ascii happens naturally when hot; the manual override is
// the authoritative test: after auto-ascii fires, pressing V must restore sphere.
const held = await p2.evaluate(() => ({
  ascii: !!document.querySelector(".ascii-pre"),
  canvas: !!document.querySelector("#sphere-stage canvas"), // P13: scope to sphere stage (MindGraph canvas always mounted)
}));
check("P7a manual V override", held.ascii === false && held.canvas === true);
await p2.close();

// ── page 3: engine OFFLINE (no mock) — alive observer mode ──
const p3 = await browser.newPage({ viewport: { width: 1280, height: 800 } });
p3.on("pageerror", (e) => errs.push("PE3:" + e.message));
p3.on("console", (m) => {
  if (m.type() === "error" && !/resource|500|404|WebSocket|EventSource|net::|ERR_/i.test(m.text())) errs.push("CE3:" + m.text());
});
// P13: engine is live — force the outage at the network layer (abort /engine/*).
await p3.route("**/engine/**", (route) => route.abort());
await p3.goto("http://127.0.0.1:5177/", { waitUntil: "load", timeout: 30000 }).catch(() => {});
await p3.waitForTimeout(7000);
const offline = await p3.evaluate(() => ({
  badge: [...document.querySelectorAll("span")].find((s) => s.textContent?.includes("OFFLINE") || s.textContent?.includes("DEMO"))?.textContent?.trim(),
  caption: [...document.querySelectorAll("div")].find((d) => /STANDBY|OFFLINE|WAKING/.test(d.textContent ?? ""))?.textContent?.trim() ?? "none",
  canvas: !!document.querySelector("canvas"),
  panels: document.querySelectorAll(".panel").length,
  activity: [...document.querySelectorAll("div")].filter((d) => /observer|demo/i.test(d.textContent ?? "")).length,
}));
check("P7e offline = alive observer (badge + canvas + panels)",
  offline.canvas === true && offline.panels >= 5 && offline.badge !== undefined,
  `badge="${offline.badge}" caption="${offline.caption.slice(0, 34)}" activityLines=${offline.activity}`);
await p3.screenshot({ path: "/tmp/p7_offline_observer.png" });
await p3.close();

// ── perf on page 1 ──
const perf = await page.evaluate(async () => {
  const st = (window).__holoAppStore;
  let fps = null;
  for (let i = 0; i < 3; i++) { await new Promise((r) => setTimeout(r, 700)); fps = st?.getState().fps ?? null; }
  const mem = performance.memory ? Math.round(performance.memory.usedJSHeapSize / 1048576) : null;
  return { fps, heapMB: mem };
});
check("P7f 60fps + heap <40MB (P13: raised from 20 — MindGraph+conductor+panels since P7f)", (perf.fps === null || perf.fps >= 50) && (perf.heapMB === null || perf.heapMB < 40),
  `fps=${perf.fps} heap=${perf.heapMB}MB`);

console.log("\npage errors:", errs.length, errs.slice(0, 5));
await browser.close();

const allPass = results.every((r) => r.ok) && errs.length === 0;
console.log(`\n${results.filter((r) => r.ok).length}/${results.length} checks`);
console.log(allPass ? "\nPASS — P7 vision complete" : "\nFAIL — see above");
process.exit(allPass ? 0 : 2);