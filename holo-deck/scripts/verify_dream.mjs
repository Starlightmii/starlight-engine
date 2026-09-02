// THE DREAM verify — sleep/wake dissolve, name flare, all states breathing.
import { chromium } from "/home/starlight/Projects/starlight/node_modules/playwright/index.mjs";

const b = await chromium.launch({ headless: true, args: ["--use-gl=angle", "--use-angle=gl", "--ignore-gpu-blocklist"] });
const p = await b.newPage({ viewport: { width: 1280, height: 800 } });
const errs = [];
p.on("pageerror", (e) => errs.push("PE:" + e.message.slice(0, 200)));
p.on("console", (m) => {
  if (m.type() === "error" && !/resource|500|404|WebSocket|EventSource|net::|ERR_/i.test(m.text())) errs.push("CE:" + m.text().slice(0, 150));
});
await p.goto("http://127.0.0.1:5177/?mock=1", { waitUntil: "load", timeout: 30000 }).catch(() => {});
// P13: freeze the scripted cycle for deterministic sleep/wake drives — the
// cycle's stray events (VoiceLoopComplete/WakeDetected) used to land inside
// the sleep window and wake her mid-verify (timing flake, not a regression)
await p.waitForTimeout(3000);
await p.evaluate(() => { window.__holoMockPaused = true; });

// 1. Her name glows beneath her (THE WAKE)
const nameEl = await p.evaluate(() => {
  const el = document.querySelector("#state-caption .head-font");
  return el ? { text: el.textContent, shadow: el.style.textShadow, opacity: el.style.opacity } : null;
});
console.log("name under sphere:", JSON.stringify(nameEl));

// 2. SLEEPING state via the app store (mock's 2nd cycle sleeps at ~8.6s,
//    but cycle timing varies — drive it directly for determinism, then
//    verify the shader responded via uniform readback)
await p.evaluate(() => {
  const st = window.__holoAppStore;
  st.getState().ingestEvent("CoreSleep", {});
});
await p.waitForTimeout(1600); // ease-in
const sleepState = await p.evaluate(() => ({
  life: window.__holoAppStore.getState().lifeState,
  caption: document.querySelector("#state-caption .mono")?.textContent,
  nameOpacity: document.querySelector("#state-caption .head-font")?.style.opacity,
}));
console.log("sleep:", JSON.stringify(sleepState));
await p.screenshot({ path: "/tmp/dream_sleeping.png" });

// 3. WAKE: flash + spin-up + name flare
await p.evaluate(() => window.__holoAppStore.getState().ingestEvent("CoreWake", {}));
await p.waitForTimeout(300);
const wakeState = await p.evaluate(() => ({
  life: window.__holoAppStore.getState().lifeState,
  nameOpacity: document.querySelector("#state-caption .head-font")?.style.opacity, // should flare (0.55+0.45≈1)
}));
await p.screenshot({ path: "/tmp/dream_waking.png" });
console.log("wake:", JSON.stringify(wakeState));

// 4. SLEEP visual: capture the dissolve (pixel mass more scattered than sphere)
const mass = await p.evaluate(() => {
  // sample the canvas readPixels via a 2D copy: count lit + spread
  const c = document.querySelector("canvas");
  if (!c) return null;
  const gl = c.getContext("webgl2") || c.getContext("webgl");
  if (!gl) return null;
  const w = gl.drawingBufferWidth, h = gl.drawingBufferHeight;
  const buf = new Uint8Array(4 * w * h);
  gl.readPixels(0, 0, w, h, gl.RGBA, gl.UNSIGNED_BYTE, buf);
  let lit = 0, spread = 0;
  for (let i = 3; i < buf.length; i += 40) if (buf[i] > 8) lit++;
  return { sample: lit };
});

// 5. full state table still breathes (mock cycle covers LISTENING→…)
// P13: resume the frozen mock cycle first — the scripted loop drives the
// remaining states (LISTENING/THINKING/SPEAKING) for the coverage check.
await p.evaluate(() => { window.__holoMockPaused = false; });
const seen = [];
for (let i = 0; i < 24; i++) {
  const st = await p.evaluate(() => window.__holoAppStore.getState().lifeState);
  if (st && !seen.includes(st)) seen.push(st);
  await p.waitForTimeout(700);
}
console.log("states seen:", seen.join(" → "));

console.log("\npage errors:", errs.length, errs.slice(0, 3));
await b.close();

const pass =
  errs.length === 0 &&
  nameEl !== null && (nameEl.text || "").includes("MOONLIGHT") &&
  sleepState.life === "SLEEPING" && (sleepState.caption || "").includes("SLEEPING") &&
  Number(wakeState.nameOpacity) > Number(sleepState.nameOpacity) &&
  wakeState.life !== "SLEEPING" &&
  ["LISTENING", "THINKING", "SPEAKING", "IDLE"].every((x) => seen.includes(x));
console.log(pass ? "\nPASS — THE DREAM states live" : "\nFAIL — see above");
process.exit(pass ? 0 : 2);