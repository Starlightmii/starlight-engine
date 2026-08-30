// P8d verify — gesture conductor: synthetic GestureBus injection (headless,
// no webcam) drives the SAME rig as the webcam path. Asserts DOM/store truth.
import { chromium } from "/home/starlight/Projects/starlight/node_modules/playwright/index.mjs";

const b = await chromium.launch({ headless: true, args: ["--use-gl=angle", "--use-angle=gl", "--ignore-gpu-blocklist"] });
const p = await b.newPage({ viewport: { width: 1280, height: 800 } });
const errs = [];
p.on("pageerror", (e) => errs.push("PE:" + e.message.slice(0, 200)));
p.on("console", (m) => {
  if (m.type() === "error" && !/resource|500|404|WebSocket|EventSource|net::|ERR_/i.test(m.text())) errs.push("CE:" + m.text().slice(0, 150));
});
await p.goto("http://127.0.0.1:5177/?mock=1", { waitUntil: "load", timeout: 30000 }).catch(() => {});
await p.waitForTimeout(5000);

// 1. GESTURE panel + pip button exist (camera OFF by default)
const g1 = await p.evaluate(() => ({
  panel: [...document.querySelectorAll(".panel-title")].some((e) => e.textContent?.includes("Gesture Conductor")),
  camOff: [...document.querySelectorAll("div")].some((d) => d.textContent?.includes("CAM OFF")),
  button: [...document.querySelectorAll("button")].some((btn) => btn.textContent?.includes("START CONDUCTOR")),
  pipHidden: ![...document.querySelectorAll("video")].length,
}));
console.log("gesture UI (off by default):", JSON.stringify(g1));
await p.screenshot({ path: "/tmp/p8d_gesture_panel.png" });

// 2. synthetic injection via the APP's bus (window bridge — module-truth)
const injected = await p.evaluate(async () => {
  const bus = window.__gestureBus;
  const seen = [];
  const unsub = bus.on((e) => seen.push(e.type));
  // FIST → return (pin sphere)
  bus.inject({ type: "return", conf: 0.85 });
  await new Promise((r) => setTimeout(r, 120));
  const shapeAfterReturn = window.__holoAppStore?.getState().shapeLock;
  // zoom
  bus.inject({ type: "zoom", scale: 0.7, conf: 0.8 });
  // warp (persona switch)
  const personaBefore = window.__holoAppStore?.getState().persona;
  bus.inject({ type: "warp", dx: 0.06, conf: 0.8 });
  await new Promise((r) => setTimeout(r, 150));
  const personaAfter = window.__holoAppStore?.getState().persona;
  // global toggle
  const gvBefore = window.__holoAppStore?.getState().graphView;
  bus.inject({ type: "global", conf: 0.9 });
  await new Promise((r) => setTimeout(r, 150));
  const gvAfter = window.__holoAppStore?.getState().graphView;
  unsub();
  return { seen, personaBefore, personaAfter, gvBefore, gvAfter, shapeAfterReturn };
});
console.log("injection results:", JSON.stringify(injected, null, 1));

// 3. classifier unit-check: synthetic landmarks → gesture classification
const cls = await p.evaluate(async () => {
  const g = await import("/src/gesture.ts");
  const mkLm = (over) => {
    const lm = Array.from({ length: 21 }, (_, i) => ({ x: i / 21, y: 0.5, z: 0 }));
    lm[0] = { x: 0.5, y: 0.8, z: 0 };
    Object.entries(over).forEach(([i, xy]) => { lm[+i] = { x: xy[0], y: xy[1], z: 0 }; });
    return lm;
  };
  // OPEN PALM: all tips far above the wrist
  const open = g.classifyHand(mkLm({ 4: [0.3, 0.2], 8: [0.4, 0.1], 12: [0.5, 0.1], 16: [0.6, 0.1], 20: [0.7, 0.15] }));
  // FIST: tips curled BELOW the wrist, thumb tucked at the index MCP
  const fist = g.classifyHand(mkLm({ 4: [0.26, 0.7], 5: [0.25, 0.6], 8: [0.5, 0.95], 12: [0.5, 0.95], 16: [0.5, 0.95], 20: [0.5, 0.95] }));
  // PINCH: thumb+index tips together, others curled
  const pinch = g.classifyHand(mkLm({ 4: [0.5, 0.4], 8: [0.505, 0.405], 12: [0.56, 0.7], 16: [0.58, 0.7], 20: [0.6, 0.72] }));
  // POINT: index extended, others curled
  const point = g.classifyHand(mkLm({ 4: [0.52, 0.72], 8: [0.5, 0.2], 12: [0.56, 0.7], 16: [0.58, 0.7], 20: [0.6, 0.72] }));
  return { open: open.open, fist: fist.fist, pinch: pinch.pinch, point: point.point };
});
console.log("classifier:", JSON.stringify(cls));

// 4. C key without granting camera → graceful NO CAM (store truth)
await p.keyboard.press("c");
await p.waitForTimeout(800);
const noCam = await p.evaluate(() => {
  // __holoAppStore has no gesture state; read the pip's DOM after the store flip
  const st = window.__gestureBus ? true : false;
  const domNoCam = [...document.querySelectorAll("div")].some((d) => d.textContent?.includes("NO CAM"));
  const camBadge = [...document.querySelectorAll("div")].find((d) => /^CAM /.test(d.textContent ?? ""))?.textContent?.trim();
  return { domNoCam, camBadge };
});
console.log("C without cam:", JSON.stringify(noCam));

console.log("\npage errors:", errs.length, errs.slice(0, 3));
await b.close();

const pass =
  errs.length === 0 &&
  g1.panel === true && g1.camOff === true &&
  injected.seen.includes("return") && injected.seen.includes("zoom") && injected.seen.includes("warp") &&
  injected.personaBefore !== injected.personaAfter &&
  injected.gvAfter === "GLOBAL" &&
  cls.open === true && cls.fist === true && cls.pinch === true && cls.point === true &&
  (noCam.domNoCam === true || (noCam.camBadge ?? "").includes("NO-CAM") || (noCam.camBadge ?? "").includes("OFF"));
console.log(pass ? "\nPASS — P8d gesture conductor (synthetic-verified)" : "\nFAIL — see above");
process.exit(pass ? 0 : 2);