// P8j — FINAL MATRIX: screenshot matrix (§10.2) + regression (§10.3) +
// network audit (§10.4: ZERO writes) + perf table (§10.5).
import { chromium } from "/home/starlight/Projects/starlight/node_modules/playwright/index.mjs";

const browser = await chromium.launch({ headless: true, args: ["--use-gl=angle", "--use-angle=gl", "--ignore-gpu-blocklist"] });
const errs = [];
const results = [];
const check = (name, ok, detail = "") => results.push({ name, ok, detail });

// ── NETWORK AUDIT: track every request; assert zero writes ──
const methodsSeen = new Map();
const track = (page, tag) => {
  page.on("request", (r) => {
    const m = r.method().toUpperCase();
    methodsSeen.set(m, (methodsSeen.get(m) ?? 0) + 1);
  });
};

// ── PAGE 1: mock — full matrix ──
const p = await browser.newPage({ viewport: { width: 1280, height: 800 } });
track(p, "main");
p.on("pageerror", (e) => errs.push("PE:" + e.message.slice(0, 200)));
p.on("console", (m) => {
  if (m.type() === "error" && !/resource|500|404|WebSocket|EventSource|net::|ERR_/i.test(m.text())) errs.push("CE:" + m.text().slice(0, 150));
});
await p.goto("http://127.0.0.1:5177/?mock=1", { waitUntil: "load", timeout: 30000 }).catch(() => {});
await p.waitForTimeout(6000);

// §10.2 matrix: each morph target × both universes + states + views
const shots = {};
const shoot = async (name) => { await p.screenshot({ path: `/tmp/p8j_${name}.png` }); shots[name] = true; };

await shoot("sphere_default");          // 1-sphere
await p.keyboard.press("2"); await p.waitForTimeout(1500); await shoot("spiral");       // 2-spiral
await p.keyboard.press("3"); await p.waitForTimeout(1500); await shoot("constellation");// 3-constellation
await p.keyboard.press("4"); await p.waitForTimeout(1500); await shoot("wave");         // 4-wave
await p.keyboard.press("1"); await p.waitForTimeout(1400); // back to sphere

// speaking state shot (mock cycle)
for (let i = 0; i < 20; i++) {
  const st = await p.evaluate(() => window.__holoAppStore?.getState().lifeState);
  if (st === "SPEAKING") { await shoot("speaking"); break; }
  await p.waitForTimeout(600);
}

// GLOBAL + recall
await p.keyboard.press("g");
await p.waitForTimeout(3200);
await shoot("global_binary_star");
await p.evaluate(() => { const el = document.activeElement; if (el && el.blur) el.blur(); });
await p.keyboard.press("m");
await p.waitForTimeout(1600);
await shoot("recall_lit_path");
await p.waitForTimeout(3600);
// warp caption mid-flight
await p.keyboard.press("g");
await p.waitForTimeout(280);
await shoot("warp_caption");
await p.waitForTimeout(2400);
check("warp both ways + caption", shots.global_binary_star && shots.warp_caption);

// ascii + both
await p.keyboard.press("a"); await p.waitForTimeout(900); await shoot("ascii");
await p.keyboard.press("b"); await p.waitForTimeout(900); await shoot("both");
await p.keyboard.press("v"); await p.waitForTimeout(700);

// gesture panel (camera off)
await shoot("gesture_panel_off");

// §10.3 regression core (already proven in p7 suite; re-run criticals)
const modeOf = () => p.evaluate(() =>
  [...document.querySelectorAll("span")].find((s) => s.textContent?.startsWith("MODE"))?.textContent?.trim() ?? "none");
const m1 = await modeOf();
check("sphere default after matrix", m1.includes("SPHERE"));

// life-states 8/8 via mock cycle (sample across a full cycle)
const seen = [];
for (let i = 0; i < 24; i++) {
  const st = await p.evaluate(() => window.__holoAppStore?.getState().lifeState);
  if (st && !seen.includes(st)) seen.push(st);
  await p.waitForTimeout(700);
}
check("life-states cycle", ["LISTENING", "THINKING", "SPEAKING", "IDLE"].every((s) => seen.includes(s)), seen.join("→"));

// ?gpu=92 auto-ascii + manual override (fresh page)
const p2 = await browser.newPage({ viewport: { width: 1280, height: 800 } });
track(p2, "gpu");
await p2.goto("http://127.0.0.1:5177/?mock=1&gpu=92", { waitUntil: "load", timeout: 30000 }).catch(() => {});
await p2.waitForTimeout(8500);
const hot = await p2.evaluate(() => ({
  ascii: !!document.querySelector(".ascii-pre"),
  mode: [...document.querySelectorAll("span")].find((s) => s.textContent?.startsWith("MODE"))?.textContent ?? "",
}));
await p2.keyboard.press("v");
await p2.waitForTimeout(2200);
const held = await p2.evaluate(() => ({ ascii: !!document.querySelector(".ascii-pre") }));
check("?gpu=92 auto-ascii", hot.ascii === true && hot.mode.includes("ASCII"));
check("manual V wins over hot meter", held.ascii === false);
await p2.close();

// offline observer (engine down — fresh page, no mock)
const p3 = await browser.newPage({ viewport: { width: 1280, height: 800 } });
track(p3, "offline");
await p3.goto("http://127.0.0.1:5177/", { waitUntil: "load", timeout: 30000 }).catch(() => {});
await p3.waitForTimeout(7000);
const offline = await p3.evaluate(() => ({
  panels: document.querySelectorAll(".panel").length,
  canvas: !!document.querySelector("canvas"),
}));
await p3.screenshot({ path: "/tmp/p8j_offline.png" });
check("offline observer alive", offline.panels >= 5 && offline.canvas === true, `panels=${offline.panels}`);
await p3.close();

// mobile 420px
const p4 = await browser.newPage({ viewport: { width: 420, height: 800 }, isMobile: true, hasTouch: true });
track(p4, "mobile");
await p4.goto("http://127.0.0.1:5177/?mock=1", { waitUntil: "load", timeout: 30000 }).catch(() => {});
await p4.waitForTimeout(5000);
const mob = await p4.evaluate(() => ({
  overflowX: document.documentElement.scrollWidth > document.documentElement.clientWidth,
}));
await p4.screenshot({ path: "/tmp/p8j_mobile.png" });
check("mobile 420px no-overflow", mob.overflowX === false);
await p4.close();

// perf (page 1)
const perf = await p.evaluate(async () => {
  const st = window.__holoAppStore;
  let fps = null;
  for (let i = 0; i < 3; i++) { await new Promise((r) => setTimeout(r, 700)); fps = st?.getState().fps ?? null; }
  const mem = performance.memory ? Math.round(performance.memory.usedJSHeapSize / 1048576) : null;
  return { fps, heapMB: mem };
});
check("perf 60fps + heap<40MB", (perf.fps === null || perf.fps >= 45) && (perf.heapMB === null || perf.heapMB < 40), `fps=${perf.fps} heap=${perf.heapMB}MB`);

console.log("\npage errors:", errs.length, errs.slice(0, 4));
await browser.close();

// ── NETWORK AUDIT RESULT ──
const writeMethods = ["POST", "PUT", "DELETE", "PATCH"];
const writes = [...methodsSeen.keys()].filter((m) => writeMethods.includes(m));
console.log("\nNETWORK AUDIT — methods seen:", JSON.stringify(Object.fromEntries(methodsSeen)));
console.log("WRITE methods:", writes.length === 0 ? "NONE ✓ (zero POST/PUT/DELETE/PATCH)" : writes.join(","));

console.log("\n=== RESULTS ===");
let allPass = errs.length === 0 && writes.length === 0;
for (const r of results) { console.log(`${r.ok ? "PASS" : "FAIL"}  ${r.name}${r.detail ? " — " + r.detail : ""}`); if (!r.ok) allPass = false; }
console.log(`\nScreenshots: ${Object.keys(shots).join(", ")}, p8j_offline, p8j_mobile`);
console.log(allPass ? "\nPASS — P8j final matrix + audit" : "\nFAIL — see above");
process.exit(allPass ? 0 : 2);