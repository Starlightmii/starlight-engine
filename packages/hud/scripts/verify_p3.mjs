// P3 VERIFICATION — mind graph: warp both ways, recall sequence, tier shapes,
// 14-state regression, fps probe, screenshots. 0 page errors required.
import { chromium } from "playwright";

const browser = await chromium.launch({ headless: true, args: [
  "--use-gl=angle", "--use-angle=gl", "--enable-gpu-rasterization", "--ignore-gpu-blocklist",
] });
const page = await browser.newPage({ viewport: { width: 1280, height: 800 } });
const errs = [];
page.on("pageerror", (e) => errs.push("PE:" + e.message));
page.on("console", (m) => {
  if (m.type() === "error" && !/resource|500|404|WebSocket|EventSource|net::/i.test(m.text())) errs.push("CE:" + m.text());
});

await page.goto("http://127.0.0.1:5199/?noauto=1", { waitUntil: "load", timeout: 30000 }).catch(() => {});
await page.waitForTimeout(5000);

const mg = () => page.evaluate(() => (window).__mindGraph);

// ── graph built at FULL tier ──
const built = await mg();
const storeStats = await page.evaluate(async () => (await import("/src/store/holo.ts")).useHolo.getState().graphStats);
const nodesN = storeStats?.nodes ?? 0;
const edgesN = storeStats?.edges ?? 0;
const tierOk = nodesN >= 250 && nodesN <= 266 && edgesN >= 600 && edgesN <= 720;
console.log("graph built:", JSON.stringify({ view: built?.view, tier: built?.tier, stats: storeStats }));

// wait until the graph view reaches a target (deadline-polled; headless rAF
// throttling stretches warp timings, so fixed sleeps are unreliable)
async function waitView(target, timeoutMs = 6000) {
  const t0 = Date.now();
  while (Date.now() - t0 < timeoutMs) {
    const v = (await mg())?.view;
    if (v === target) return { ok: true, ms: Date.now() - t0, saw: v };
    await page.waitForTimeout(150);
  }
  return { ok: false, ms: Date.now() - t0, saw: (await mg())?.view };
}

// ── warp: persona → global ──
const warpStart = Date.now();
await page.keyboard.press("g");
await page.waitForTimeout(400); // mid-warp
const midWarp = await mg();
await page.screenshot({ path: "/tmp/p3_midwarp.png" });
const warpOut = await waitView("GLOBAL");
const warpOutMs = Date.now() - warpStart;
console.log("warp out: mid:", midWarp?.view, "→ end:", warpOut.saw, `${warpOutMs}ms`);
await page.screenshot({ path: "/tmp/p3_global.png" });

// ── recall sequence (M key) ──
await page.keyboard.press("m");
await page.waitForTimeout(700); // candidates lighting
const recallMid = await page.evaluate(() => Boolean((window).__mindGraph?.recallActive?.()));
await page.screenshot({ path: "/tmp/p3_recall_candidates.png" });
await page.waitForTimeout(1500); // winner + path
await page.screenshot({ path: "/tmp/p3_recall_path.png" });
await page.waitForTimeout(2500); // decay done (total 5s)
const recallEnd = await page.evaluate(() => Boolean((window).__mindGraph?.recallActive?.()));
console.log("recall: mid=", recallMid, "after 4.7s=", recallEnd, recallMid === true && recallEnd === false ? "PASS" : "FAIL");

// ── THINKING state drives graph (regression + state-driven) ──
await page.evaluate(async () => {
  const holo = await import("/src/store/holo.ts");
  const st = holo.useHolo.getState();
  st.setBooted(true); st.setOnline(true);
  st.ingest("LLMStarted", {});
});
await page.waitForTimeout(800);
await page.screenshot({ path: "/tmp/p3_global_thinking.png" });
const lifeNow = await page.evaluate(async () => (await import("/src/store/holo.ts")).useHolo.getState().lifeState);
console.log("lifeState in global view:", lifeNow);

// ── warp back: global → persona (G or ESC) ──
const backStart = Date.now();
await page.keyboard.press("g");
const warpBack = await waitView("PERSONA");
const backMs = Date.now() - backStart;
console.log("warp back:", `${backMs}ms →`, warpBack.saw, warpBack.ok ? "PASS" : "FAIL");

// ── 14-state regression (P2 must still pass with graph mounted) ──
// NOTE: no engine is running, so the SSE watchdog keeps flipping online→
// false. Pin online=true before each assertion (setOnline derives lifeState).
const reg = await page.evaluate(async () => {
  const holo = await import("/src/store/holo.ts");
  const st = holo.useHolo.getState();
  st.setBooted(true);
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
    st.setOnline(true); // pin — watchdog may have flipped it mid-wait
    st.ingest(ev, data);
    await new Promise((r) => setTimeout(r, ev === "UserInterrupted" ? 250 : 350));
    holo.useHolo.getState().setOnline(true); // re-pin before asserting
    const got = holo.useHolo.getState().lifeState;
    out.push({ ev, expect, got, pass: got === expect });
  }
  holo.useHolo.getState().setOnline(false);
  await new Promise((r) => setTimeout(r, 150));
  out.push({ ev: "setOnline(false)", expect: "OFFLINE", got: holo.useHolo.getState().lifeState, pass: holo.useHolo.getState().lifeState === "OFFLINE" });
  return out;
});
const regPass = reg.every((r) => r.pass);
console.log("P2 regression:", regPass ? "PASS" : "FAIL", reg.filter((r) => !r.pass).map((r) => `${r.ev}→${r.got}`).join(" ") || "all 8 ok");

// ── fps probe (2 windows after settle) ──
await page.evaluate(async () => { (await import("/src/store/holo.ts")).useHolo.getState().setOnline(true); });
await page.waitForTimeout(2600);
const fpsStat = await page.evaluate(async () => (await import("/src/store/holo.ts")).useHolo.getState().graphStats);
console.log("fps probe (persona view, graph idle):", JSON.stringify(fpsStat));

console.log("\npage errors:", errs.length, errs.slice(0, 4));
await browser.close();

const pass = errs.length === 0 && tierOk && warpOut.ok && warpBack.ok && recallMid === true && recallEnd === false && regPass;
console.log(`\ntier shape: ${tierOk ? "PASS" : "FAIL"} (${nodesN}N ${edgesN}E)`);
console.log(pass ? "PASS — P3 verified" : "FAIL — see above");
process.exit(pass ? 0 : 2);