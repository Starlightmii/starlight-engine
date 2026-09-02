// HOLO-DECK P1 verify — hermetic mock mode: boot, panels live, events flowing,
// 0 page errors. Screenshot for the phase report.
import { chromium } from "playwright";

const browser = await chromium.launch({ headless: true, args: [
  "--use-gl=angle", "--use-angle=gl", "--ignore-gpu-blocklist",
] });
const page = await browser.newPage({ viewport: { width: 1280, height: 800 } });
const errs = [];
page.on("pageerror", (e) => errs.push("PE:" + e.message));
page.on("console", (m) => {
  if (m.type() === "error" && !/resource|500|404|WebSocket|EventSource|net::|ERR_/i.test(m.text())) errs.push("CE:" + m.text());
});

await page.goto("http://127.0.0.1:5177/?mock=1", { waitUntil: "load", timeout: 30000 }).catch(() => {});
await page.waitForTimeout(4500); // boot + a scripted cycle event

const state = await page.evaluate(async () => {
  // P13: __holoAppStore (main.tsx) — the app's LIVE store instance; the old
  // /src/store.ts dynamic import resolved to a second module instance whose
  // state never reflected the running app.
  const s = window.__holoAppStore.getState();
  return {
    online: s.online, sseOpen: s.sseOpen, mock: s.mock,
    events: s.events.length, firstEvents: s.events.slice(0, 5).map((e) => e.name),
    vitals: s.vitals, wake: s.wake,
    speaking: s.speaking, listening: s.listening,
    transcript: s.transcript, response: (s.response || s.lastResponse).slice(0, 30),
    turns: s.turns.length, latency: s.latency,
  };
});
console.log("STATE:", JSON.stringify(state, null, 1));
await page.screenshot({ path: "/tmp/holodeck_p1.png" });

// panels visible?
const panels = await page.evaluate(() => {
  const titles = [...document.querySelectorAll(".panel-title")].map((e) => e.textContent);
  const name = document.querySelector(".head-font")?.textContent;
  return { titles, name };
});
console.log("PANELS:", JSON.stringify(panels));

console.log("\npage errors:", errs.length, errs.slice(0, 3));
await browser.close();
const pass = errs.length === 0 && state.online && state.events > 3 && panels.titles.length >= 5;
console.log(pass ? "\nPASS — P1 scaffold + SSE store + panels" : "\nFAIL — see above");
process.exit(pass ? 0 : 2);