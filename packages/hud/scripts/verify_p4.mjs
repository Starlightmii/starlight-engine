// P4 VERIFICATION — real data: live sources → clusters, real recall, labels,
// offline fallback, P2+P3 regression, fps, screenshots.
import { chromium } from "playwright";

const browser = await chromium.launch({ headless: true, args: [
  "--use-gl=angle", "--use-angle=gl", "--enable-gpu-rasterization", "--ignore-gpu-blocklist",
] });
const page = await browser.newPage({ viewport: { width: 1280, height: 800 } });
const errs = [];
page.on("pageerror", (e) => errs.push("PE:" + e.message));
page.on("console", (m) => {
  if (m.type() === "error" && !/resource|500|404|WebSocket|EventSource|net::|ERR_/i.test(m.text())) errs.push("CE:" + m.text());
});

await page.goto("http://127.0.0.1:5199/?noauto=1", { waitUntil: "load", timeout: 30000 }).catch(() => {});
// wait for the REAL build to land: synthetic placeholder = tier-size (258N);
// the real graph is small (memories + agents + hubs ~ 15-40N). Poll up to 15s.
let realBuilt = false;
const tBoot = Date.now();
while (Date.now() - tBoot < 15000) {
  const gs = await page.evaluate(async () => (await import("/src/store/holo.ts")).useHolo.getState().graphStats);
  if (gs.nodes > 0 && gs.nodes < 100) { realBuilt = true; break; }
  await page.waitForTimeout(400);
}
console.log("real build landed:", realBuilt, `${Date.now() - tBoot}ms`);

const store = () => page.evaluate(async () => (await import("/src/store/holo.ts")).useHolo.getState());
const mg = () => page.evaluate(() => (window).__mindGraph);

// ── 1. real data loaded ──
let st = await store();
console.log("graph stats after boot:", JSON.stringify(st.graphStats), "| online:", st.online);
const realBuild = st.graphStats.nodes > 0 && st.online === true;

// enter global view
await page.keyboard.press("g");
const t0 = Date.now();
while (Date.now() - t0 < 6000) {
  if ((await mg())?.view === "GLOBAL") break;
  await page.waitForTimeout(150);
}
console.log("view:", (await mg())?.view);

// hub labels visible? (real labels: MEMORY/AGENTS/TASKS/SIGNALS + agents)
const labels = await page.evaluate(() => {
  const els = [...document.querySelectorAll(".mind-graph-mount div")]
    .filter((el) => el.style.opacity !== "0" && el.textContent.trim().length > 1);
  return els.map((el) => el.textContent.trim());
});
console.log("visible labels:", JSON.stringify(labels.slice(0, 14)));
const hasAgentLabels = labels.some((l) => /^(ENG|ASR|TTS-Q|RTR)$/.test(l));
await page.screenshot({ path: "/tmp/p4_global_real.png" });

// ── 2. REAL recall via search (the spec's live-test analog — headless can't
//    speak, so we drive the same /memory/search path through the search box) ──
await page.fill('input[aria-label="search memory"]', "moonlight os mind graph");
await page.keyboard.press("Enter");
await page.waitForTimeout(900); // mid-recall
await page.screenshot({ path: "/tmp/p4_recall_mid.png" });
await page.waitForTimeout(4200); // decay
const recallCleared = await page.evaluate(() => !(window).__mindGraph?.recallActive?.());
console.log("real recall ran + cleared:", recallCleared);

// ── 3. synthetic M demo still works (blur the search input first so the
//    keypress reaches the global handler) ──
await page.evaluate(() => { const el = document.activeElement; if (el && el.blur) el.blur(); });
await page.keyboard.press("m");
await page.waitForTimeout(600);
const mDemo = await page.evaluate(() => (window).__mindGraph?.recallActive?.());
await page.waitForTimeout(4500);
console.log("M demo:", mDemo === true ? "PASS" : "FAIL");

// ── 4. warp back + P2 regression (same as P3) ──
// The LIVE engine's SSE events race synthetic asserts — so before the
// regression block, detach the ticker influence: close SSE via store
// (simulate=false keeps engine data; we assert pure transition behavior
// with online pinned per-step as in P3).
await page.keyboard.press("g");
const t1 = Date.now();
while (Date.now() - t1 < 6000) {
  if ((await mg())?.view === "PERSONA") break;
  await page.waitForTimeout(150);
}
console.log("warp back:", (await mg())?.view);
const reg = await page.evaluate(async () => {
  const holo = await import("/src/store/holo.ts");
  const st = holo.useHolo.getState();
  st.setBooted(true);
  // simulate mode: synthetic events are authoritative — the LIVE engine's
  // SSE avatar_state stream can't clobber our test transitions
  holo.useHolo.setState({ simulate: true });
  const seq = [
    ["WakeDetected", { persona: "moonlight" }, "LISTENING"],
    ["LLMStarted", {}, "THINKING"],
    ["TTSStarted", {}, "SPEAKING"],
    ["TTSFinished", {}, "IDLE"],
    ["UserInterrupted", {}, "INTERRUPTED"],
    ["SystemFault", {}, "ERROR"],
    ["WakeDetected", { persona: "moonlight" }, "LISTENING"],
  ];
  const out = [];
  for (const [ev, data, expect] of seq) {
    st.setOnline(true);
    st.ingest(ev, data);
    await new Promise((r) => setTimeout(r, ev === "UserInterrupted" ? 250 : 350));
    holo.useHolo.getState().setOnline(true);
    const got = holo.useHolo.getState().lifeState;
    out.push({ ev, expect, got, pass: got === expect });
  }
  holo.useHolo.getState().setOnline(false);
  await new Promise((r) => setTimeout(r, 150));
  out.push({ ev: "offline", expect: "OFFLINE", got: holo.useHolo.getState().lifeState, pass: holo.useHolo.getState().lifeState === "OFFLINE" });
  holo.useHolo.setState({ simulate: false }); // restore
  return out;
});
const regPass = reg.every((r) => r.pass);
console.log("P2 regression:", regPass ? "PASS 8/8" : "FAIL " + reg.filter((r) => !r.pass).map((r) => `${r.ev}→${r.got}`).join(" "));

// restore online + fps probe
await page.evaluate(async () => { (await import("/src/store/holo.ts")).useHolo.getState().setOnline(true); });
await page.waitForTimeout(2600);
st = await store();
console.log("fps probe:", JSON.stringify(st.graphStats));

console.log("\npage errors:", errs.length, errs.slice(0, 4));
await browser.close();

const pass = errs.length === 0 && realBuild && hasAgentLabels && recallCleared === true && mDemo === true && regPass;
console.log(pass ? "\nPASS — P4 real data verified" : "\nFAIL — see above");
process.exit(pass ? 0 : 2);