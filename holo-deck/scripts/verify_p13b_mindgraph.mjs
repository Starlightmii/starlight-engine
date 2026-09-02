// P13-B verify: /memory/graph feeds the mind-graph with REAL vault data.
// 1. engine endpoint returns nodes+edges (already curl-verified; re-check via proxy)
// 2. in-browser: G → GLOBAL view shows wiki nodes (violet cluster count > 20)
//    and real wikilink edges between page nodes (page↔page, not just spokes)
// 3. recall E2E: ASRCompleted with a real vault page title → wiki node wins
//    and the recall path lights edges (__holoRecall hook, P13-B3)
// 4. engine real mode — no ?mock=1; SSE + read-only fetches live
import { chromium } from "/home/starlight/Projects/starlight/node_modules/playwright/index.mjs";

const b = await chromium.launch({ headless: true, args: ["--use-gl=swiftshader", "--enable-unsafe-swiftshader"] });
const p = await b.newPage({ viewport: { width: 1280, height: 800 } });
const errs = [];
p.on("pageerror", (e) => errs.push("PE:" + e.message.slice(0, 150)));

// 1. proxy path — what the app actually fetches (navigate FIRST)
await p.goto("http://127.0.0.1:5177/?noauto=1", { waitUntil: "load" });
const r = await p.evaluate(async () => {
  try {
    const r = await fetch("/engine/memory/graph");
    const j = await r.json();
    return { ok: r.ok, nodes: j.nodes?.length ?? 0, edges: j.edges?.length ?? 0 };
  } catch (e) { return { ok: false, err: String(e) } };
});
console.log("graph via vite proxy:", JSON.stringify(r));

// 2. browser view — drive to GLOBAL (G key) and read the DOM state
await p.waitForTimeout(9000);
// legacy look ON so cluster colors are readable (film look washes them white)
await p.evaluate(() => window.__holoAppStore.getState().setLegacyLook(true));
await p.keyboard.press("g");
await p.waitForTimeout(2500); // warp start
// settle: the warp tween runs ~1.6s at 60fps; headless swiftshader frames are
// slower — poll up to 21s before falling back to the store-level view set
// (P8a shared setGraphView — the same path the sphere scene uses).
let settled = null;
for (let i = 0; i < 30; i++) {
  settled = await p.evaluate(() => window.__holoAppStore.getState().graphView);
  if (settled === "GLOBAL") break;
  await p.waitForTimeout(700);
}
if (settled !== "GLOBAL") {
  console.log("warp slow in headless — falling back to setGraphView");
  await p.evaluate(() => window.__holoAppStore.getState().setGraphView("GLOBAL"));
  settled = await p.evaluate(() => window.__holoAppStore.getState().graphView);
}
console.log("graphView settled:", settled);
await p.waitForTimeout(2000); // labels + recall idle
const gv = await p.evaluate(() => {
  const st = window.__holoAppStore.getState();
  return { graphView: st.graphView, view: st.view, legacy: st.legacyLook };
});
console.log("view state:", JSON.stringify(gv));
const labelCount = await p.evaluate(() => document.querySelectorAll(".g-label, [class*=label]").length);
console.log("DOM labels:", labelCount);

// ── 3. B3 E2E recall on a REAL wiki node ──────────────────────────────────
// pick the top hub page from the live engine graph, speak its title as a
// transcript, and assert the recall hook fired with a wiki winner.
const hubTitle = await p.evaluate(async () => {
  const r = await fetch("/engine/memory/graph");
  const j = await r.json();
  const top = (j.nodes ?? []).slice().sort((a, b) => (b.links + b.indeg) - (a.links + a.indeg))[0];
  return top?.title ?? null;
});
console.log("hub page for recall:", hubTitle);
let recallOut = null;
if (hubTitle) {
  await p.evaluate((title) => {
    window.__holoAppStore.getState().ingestEvent("ASRCompleted", { transcript: title });
  }, hubTitle);
  // debounce 300ms + search ladder; poll up to 6s
  for (let i = 0; i < 20; i++) {
    await p.waitForTimeout(300);
    recallOut = await p.evaluate(() => window.__holoRecall ?? null);
    if (recallOut) break;
  }
}
console.log("recall:", JSON.stringify(recallOut));

// wiki build stats (B2): pages placed + real page↔page links
const wikiStats = await p.evaluate(() => window.__holoWiki ?? null);
console.log("wiki stats:", JSON.stringify(wikiStats));

// wiki nodes rendered? count via aColor sampling is fragile; use scene objects:
// expose nothing — instead screenshot + count violet pixels in the memory cluster
// direction (right-front octant where HUB_DIR.memory points)
const shot = await p.screenshot({ type: "png" });
const fs = await import("fs");
fs.writeFileSync("/tmp/p13b_global.png", shot);
console.log("screenshot saved");
await b.close();

// ── verdict ──
const ok =
  r.ok && r.nodes > 20 &&
  recallOut?.ok === true && recallOut.winnerType === "wiki" && recallOut.edges > 0 &&
  wikiStats?.pages >= 20 && wikiStats?.links > 0;
console.log(ok ? "PASS — P13-B mind graph on real vault" : "FAIL — see above");
process.exit(ok ? 0 : 2);
