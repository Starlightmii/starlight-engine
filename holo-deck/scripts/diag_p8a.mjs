// P8a diagnostic — why does GLOBAL show nothing after P7?
import { chromium } from "/home/starlight/Projects/starlight/node_modules/playwright/index.mjs";

const b = await chromium.launch({ headless: true, args: ["--use-gl=angle", "--use-angle=gl", "--ignore-gpu-blocklist"] });
const p = await b.newPage({ viewport: { width: 1280, height: 800 } });
const errs = [];
p.on("pageerror", (e) => errs.push("PE:" + e.message.slice(0, 250)));
p.on("console", (m) => {
  if (m.type() === "error" && !/resource|500|404|WebSocket|EventSource|net::|ERR_/i.test(m.text())) errs.push("CE:" + m.text().slice(0, 200));
});
await p.goto("http://127.0.0.1:5177/?mock=1", { waitUntil: "load", timeout: 30000 }).catch(() => {});
await p.waitForTimeout(5000);
await p.keyboard.press("g");
await p.waitForTimeout(3000);

const state = await p.evaluate(() => {
  const canvases = [...document.querySelectorAll("canvas")];
  return {
    canvasCount: canvases.length,
    info: canvases.map((c) => ({
      size: c.width + "x" + c.height,
      parent: c.parentElement?.className || (c.parentElement ? "no-class" : "none"),
      visible: c.offsetParent !== null || c.style.position === "absolute",
      zIndex: c.style.zIndex || "auto",
    })),
    searchBox: !!document.querySelector('input[aria-label="search memory"]'),
    mindgraphMount: !!document.querySelector(".mind-graph-mount") || [...document.querySelectorAll("div")].some((d) => d.querySelector?.('input[aria-label="search memory"]')),
  };
});
console.log("canvas/DOM state in GLOBAL:", JSON.stringify(state, null, 1));

// read WebGL draw stats from each canvas via debug info hooks
const glStats = await p.evaluate(() => {
  const out = [];
  for (const c of document.querySelectorAll("canvas")) {
    const gl = c.getContext("webgl2") || c.getContext("webgl");
    out.push({ has2d: !!c.getContext("2d"), note: gl ? "webgl (context taken)" : "no webgl ctx" });
  }
  return out;
});
console.log("context stats:", JSON.stringify(glStats));
console.log("errors:", errs.length, errs.slice(0, 4));
await p.screenshot({ path: "/tmp/p8a_global_state.png" });
await b.close();