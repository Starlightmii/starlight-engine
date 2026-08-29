// P1 DEVIL TEST — side-by-side: the retired anime-face persona vs the new
// Living Intelligence Field. The face harness imports the still-present
// animeFace.ts through Vite and paints it live; the field is the running HUD.
import { chromium } from "playwright";

const browser = await chromium.launch({ headless: true });
const page = await browser.newPage({ viewport: { width: 1280, height: 800 } });
const errs = [];
page.on("pageerror", (e) => errs.push(e.message));
await page.goto("http://127.0.0.1:5199/?noauto=1", { waitUntil: "load", timeout: 30000 }).catch(() => {});
await page.waitForTimeout(4500);

// ── LEFT: retired anime face (both personas), painted via live import ──
const faceOk = await page.evaluate(async () => {
  try {
    const mod = await import("/src/ascii/animeFace.ts");
    const host = document.createElement("div");
    host.style.cssText = "position:fixed;left:0;top:0;width:50%;height:100%;z-index:9999;background:#000";
    const cv = document.createElement("canvas");
    cv.style.cssText = "width:100%;height:100%";
    host.appendChild(cv);
    document.body.appendChild(host);
    cv.width = 640; cv.height = 800;
    const ctx = cv.getContext("2d");
    if (!ctx) return false;
    const emo = { energy: 0.45, warmth: 0.55, humor: 0.25, confidence: 0.5, curiosity: 0.6, seriousness: 0.35 };
    const t0 = performance.now();
    const draw = () => {
      const t = (performance.now() - t0) / 1000;
      const persona = t % 8 < 4 ? "moonlight" : "zero_two"; // alternate personas
      mod.drawAnimeFace(ctx, {
        persona, t, blink: 0, mouth: 0.25, emotion: emo,
        gazeX: 0.1, gazeY: 0, poke: 0, present: 0,
      });
      requestAnimationFrame(draw);
    };
    draw();
    return true;
  } catch (e) { return "ERR:" + e.message; }
});
await page.waitForTimeout(2500); // catch moonlight + zero_two phases

// ── RIGHT: the new field (ascii-persona mode) ──
await page.keyboard.press("a");
await page.waitForTimeout(1200);
await page.keyboard.press("t");
await page.waitForTimeout(2000);

// screenshot both halves
await page.screenshot({ path: "/tmp/p1_devil_sidebyside.png", clip: { x: 0, y: 0, width: 1280, height: 800 } });
// face half + field half separately for inspection
await page.screenshot({ path: "/tmp/p1_devil_face.png", clip: { x: 0, y: 0, width: 640, height: 800 } });
await page.screenshot({ path: "/tmp/p1_devil_field.png", clip: { x: 640, y: 0, width: 640, height: 800 } });

console.log("face harness:", faceOk);
console.log("page errors:", errs.length, errs.slice(0, 3));
await browser.close();
process.exit(faceOk === true && errs.length === 0 ? 0 : 2);