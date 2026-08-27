// Headless verification of BLUEPRINT #7 (meaningful particles) + #6 (transitions).
// Loads holo-deck, switches to HOLO mode, captures console errors (shader
// compile failures surface here), and reads the live uiMode + transition state.
import { chromium } from "playwright";

const URL = "http://127.0.0.1:5199/?noauto=1";
const browser = await chromium.launch({ headless: true });
const page = await browser.newPage({ viewport: { width: 1280, height: 800 } });

const errors = [];
const warnings = [];
page.on("console", (msg) => {
  const t = msg.type();
  const text = msg.text();
  if (t === "error") errors.push(text);
  else if (t === "warning") warnings.push(text);
});
page.on("pageerror", (err) => errors.push("PAGEERROR: " + err.message));

await page.goto(URL, { waitUntil: "networkidle", timeout: 30000 }).catch(() => {});
await page.waitForTimeout(3500); // let boot sequence + engine connect settle

// Read initial mode from the store (exposed via zustand on window? no — read DOM)
const modeBefore = await page.evaluate(() => {
  const el = [...document.querySelectorAll("*")].find((n) => n.textContent && /^MODE (HOLO|ASCII|WAVE)$/.test(n.textContent.trim()) && n.children.length === 0);
  return el ? el.textContent.trim() : "not-found";
});
console.log("mode before:", modeBefore);

// Click the HOLO mode button
const holoBtn = page.locator("button", { hasText: /^HOLO$/ }).first();
await holoBtn.click({ force: true });
await page.waitForTimeout(1200); // > dissolve(300) + reform(480)

const modeAfter = await page.evaluate(() => {
  const el = [...document.querySelectorAll("*")].find((n) => n.textContent && /^MODE (HOLO|ASCII|WAVE)$/.test(n.textContent.trim()) && n.children.length === 0);
  return el ? el.textContent.trim() : "not-found";
});
console.log("mode after HOLO click:", modeAfter);

// Is a WebGL canvas present and did it get a context?
const canvasInfo = await page.evaluate(() => {
  const c = document.querySelector("canvas");
  if (!c) return { present: false };
  const gl = c.getContext("webgl2") || c.getContext("webgl");
  return { present: true, w: c.width, h: c.height, hasGL: !!gl };
});
console.log("canvas:", JSON.stringify(canvasInfo));

// Screenshot for the record
await page.screenshot({ path: "/tmp/holo_after_switch.png" });

console.log("\n=== CONSOLE ERRORS (" + errors.length + ") ===");
for (const e of errors) console.log("  ERR:", e.slice(0, 300));
console.log("=== WARNINGS (" + warnings.length + ") ===");
for (const w of warnings.slice(0, 10)) console.log("  WARN:", w.slice(0, 200));

const shaderErr = errors.filter((e) => /shader|glsl|compile|webgl|THREE/i.test(e));
console.log("\nshader-related errors:", shaderErr.length);

await browser.close();
const pass = modeAfter === "MODE HOLO" && shaderErr.length === 0;
console.log(pass ? "\nPASS — HOLO mode active, no shader errors" : "\nCHECK — see above");
process.exit(pass ? 0 : 2);
