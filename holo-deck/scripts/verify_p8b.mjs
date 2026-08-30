// P8b verify — two universes render, morph via keys, binary orbit alive.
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

// 1. default (SPHERE shape) — both universes visible: violet left, pink right
await p.screenshot({ path: "/tmp/p8b_dual_sphere.png" });

// 2. morph to SPIRAL (key 2)
await p.keyboard.press("2");
await p.waitForTimeout(1500); // 900ms morph + settle
await p.screenshot({ path: "/tmp/p8b_dual_spiral.png" });

// 3. morph to CONSTELLATION (3)
await p.keyboard.press("3");
await p.waitForTimeout(1500);
await p.screenshot({ path: "/tmp/p8b_dual_constel.png" });

// 4. morph to WAVE (4)
await p.keyboard.press("4");
await p.waitForTimeout(1500);
await p.screenshot({ path: "/tmp/p8b_dual_wave.png" });

// 5. back to sphere (1)
await p.keyboard.press("1");
await p.waitForTimeout(1400);
await p.screenshot({ path: "/tmp/p8b_back_sphere.png" });

// 6. THINKING auto-bias (mock cycle) — unpinned (shapeLock null needed)
await p.evaluate(() => window.__holoAppStore?.getState().setShapeLock(null));
await p.waitForTimeout(2500);
const st = await p.evaluate(() => window.__holoAppStore?.getState().lifeState);
console.log("lifeState after unpinned wait:", st);

console.log("errors:", errs.length, errs.slice(0, 3));
await b.close();