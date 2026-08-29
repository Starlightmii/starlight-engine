// P1 DEVIL TEST v2 — PERCEPTUAL (blur + silhouette notch analysis).
// A "creature reading" (horns/skull) needs COHERENT anatomy, not scattered
// dots. Heavy box blur simulates perception: then horns show as the classic
// devil-silhouette signature — TWO upward protrusions flanking a center dip
// (an M/W shape on the top edge). A dome/field shows ONE smooth arc.
//
// Left half : retired animeFace (zero_two — the horned one, worst case).
// Right half: the new Living Intelligence Field (same persona, IDLE).
// Rendered on one clean canvas via live module imports — no HUD chrome.
import fs from "fs";
import zlib from "zlib";
import { chromium } from "playwright";

// ── png decode (stdlib) ──
function loadPNG(path) {
  const buf = fs.readFileSync(path);
  let off = 8, W = 0, H = 0;
  const idat = [];
  while (off < buf.length) {
    const len = buf.readUInt32BE(off);
    const type = buf.toString("ascii", off + 4, off + 8);
    const data = buf.subarray(off + 8, off + 8 + len);
    if (type === "IHDR") { W = data.readUInt32BE(0); H = data.readUInt32BE(4); }
    else if (type === "IDAT") idat.push(data);
    off += 12 + len;
    if (type === "IEND") break;
  }
  const raw = zlib.inflateSync(Buffer.concat(idat));
  const bpp = 4, stride = W * bpp;
  const out = Buffer.alloc(H * stride);
  let p = 0;
  for (let y = 0; y < H; y++) {
    const filter = raw[p++];
    const line = raw.subarray(p, p + stride); p += stride;
    const prev = y > 0 ? out.subarray((y - 1) * stride, y * stride) : null;
    const cur = out.subarray(y * stride, (y + 1) * stride);
    for (let x = 0; x < stride; x++) {
      const a = x >= bpp ? cur[x - bpp] : 0;
      const b = prev ? prev[x] : 0;
      const c = x >= bpp && prev ? prev[x - bpp] : 0;
      let v = line[x];
      switch (filter) {
        case 1: v = (v + a) & 0xff; break;
        case 2: v = (v + b) & 0xff; break;
        case 3: v = (v + ((a + b) >> 1)) & 0xff; break;
        case 4: {
          const pp = a + b - c, pa = Math.abs(pp - a), pb = Math.abs(pp - b), pc = Math.abs(pp - c);
          const pr = pa <= pb && pa <= pc ? a : pb <= pc ? b : c;
          v = (v + pr) & 0xff; break;
        }
      }
      cur[x] = v;
    }
  }
  const lum = new Float32Array(W * H);
  for (let i = 0, q = 0; i < out.length; i += 4, q++) {
    lum[q] = (0.2126 * out[i] + 0.7152 * out[i + 1] + 0.0722 * out[i + 2]) / 255;
  }
  return { W, H, lum };
}

// box blur via integral image
function blur(lum, W, H, r) {
  const ii = new Float64Array((W + 1) * (H + 1));
  for (let y = 0; y < H; y++) {
    let rowsum = 0;
    for (let x = 0; x < W; x++) {
      rowsum += lum[y * W + x];
      ii[(y + 1) * (W + 1) + (x + 1)] = ii[y * (W + 1) + (x + 1)] + rowsum;
    }
  }
  const out = new Float32Array(W * H);
  for (let y = 0; y < H; y++) {
    const y0 = Math.max(0, y - r), y1 = Math.min(H - 1, y + r);
    for (let x = 0; x < W; x++) {
      const x0 = Math.max(0, x - r), x1 = Math.min(W - 1, x + r);
      const s = ii[(y1 + 1) * (W + 1) + (x1 + 1)] - ii[y0 * (W + 1) + (x1 + 1)] - ii[(y1 + 1) * (W + 1) + x0] + ii[y0 * (W + 1) + x0];
      out[y * W + x] = s / ((y1 - y0 + 1) * (x1 - x0 + 1));
    }
  }
  return out;
}

// horn signature: top-edge profile notch — material sticking up on BOTH
// sides of center with a dip between (M/W silhouette)
function topEdgeNotch(bl, W, H) {
  const TH = 0.09;
  const x0 = Math.floor(W * 0.15), x1 = Math.ceil(W * 0.85);
  const mid = W / 2;
  // topEdge[x] = first y where blurred lum > TH
  const top = new Int16Array(W).fill(-1);
  for (let x = x0; x < x1; x++) {
    for (let y = Math.floor(H * 0.05); y < H * 0.6; y++) {
      if (bl[y * W + x] > TH) { top[x] = y; break; }
    }
  }
  const defined = [];
  for (let x = x0; x < x1; x++) if (top[x] >= 0) defined.push(x);
  if (defined.length < 20) return { horns: false, reason: "no top mass" };
  const cTop = top[Math.floor(mid)] >= 0 ? top[Math.floor(mid)] : Infinity;
  // find best upward protrusion left and right of center (within 0.12W..0.42W)
  let bestL = { x: -1, y: Infinity }, bestR = { x: -1, y: Infinity };
  for (let x = x0; x < x1; x++) {
    const t = top[x];
    if (t < 0) continue;
    const d = Math.abs(x - mid);
    if (d < W * 0.10 || d > W * 0.45) continue;
    if (x < mid && t < bestL.y) bestL = { x, y: t };
    if (x > mid && t < bestR.y) bestR = { x, y: t };
  }
  const dipNeeded = 30; // px the center must sit BELOW both protrusion tips
  const horns =
    bestL.y < H * 0.6 && bestR.y < H * 0.6 &&
    cTop - bestL.y > dipNeeded && cTop - bestR.y > dipNeeded &&
    Math.abs(bestL.y - bestR.y) < 80; // roughly symmetric pair
  return {
    horns,
    centerTopY: isFinite(cTop) ? cTop : -1,
    leftTip: bestL.y === Infinity ? -1 : bestL.y,
    rightTip: bestR.y === Infinity ? -1 : bestR.y,
    notchDepth: isFinite(cTop) ? Math.min(cTop - bestL.y, cTop - bestR.y) : -1,
  };
}

// ── capture: one canvas, old face left / new field right ──
const browser = await chromium.launch({ headless: true });
const page = await browser.newPage({ viewport: { width: 1280, height: 800 } });
const errs = [];
page.on("pageerror", (e) => errs.push(e.message));
await page.goto("http://127.0.0.1:5199/?noauto=1", { waitUntil: "load", timeout: 30000 }).catch(() => {});
await page.waitForTimeout(3000);

const harness = await page.evaluate(async () => {
  document.body.innerHTML = "";
  const cv = document.createElement("canvas");
  cv.width = 1280; cv.height = 800;
  cv.style.cssText = "position:fixed;inset:0";
  document.body.appendChild(cv);
  const ctx = cv.getContext("2d");
  const face = await import("/src/ascii/animeFace.ts");
  const fieldMod = await import("/src/field.ts");
  const engine = new fieldMod.FieldEngine(1100);
  engine.resize(640, 800);
  const emo = { energy: 0.35, warmth: 0.55, humor: 0.2, confidence: 0.5, curiosity: 0.45, seriousness: 0.3 };
  const t0 = performance.now();
  let last = 0;
  const draw = (now) => {
    const t = (now - t0) / 1000;
    const dt = last ? Math.min(0.05, (now - last) / 1000) : 0.016;
    last = now;
    // left: retired anime face, zero_two (the horned persona — worst case)
    ctx.save();
    ctx.beginPath(); ctx.rect(0, 0, 640, 800); ctx.clip();
    ctx.fillStyle = "#000"; ctx.fillRect(0, 0, 640, 800);
    ctx.translate(80, 100); ctx.scale(1.0, 1.28); // 480x560 -> ~640x720
    face.drawAnimeFace(ctx, { persona: "zero_two", t, blink: 0, mouth: 0.2, emotion: emo, gazeX: 0, gazeY: 0, poke: 0, present: 0 });
    ctx.restore();
    // right: the new Living Intelligence Field, same persona, IDLE
    ctx.save();
    ctx.beginPath(); ctx.rect(640, 0, 640, 800); ctx.clip();
    ctx.translate(640, 0);
    const fc = document.createElement("canvas");
    fc.width = 640; fc.height = 800;
    const fctx = fc.getContext("2d");
    engine.render(fctx, { persona: "zero_two", phase: "IDLE", mouth: 0, emotion: emo, now: t, dt });
    ctx.drawImage(fc, 0, 0);
    ctx.restore();
    requestAnimationFrame(draw);
  };
  requestAnimationFrame(draw);
  return true;
});
await page.waitForTimeout(2600); // let it live; field settles + rotates a touch
await page.screenshot({ path: "/tmp/p1_devil2_side.png" });
await page.screenshot({ path: "/tmp/p1_devil2_face.png", clip: { x: 0, y: 0, width: 640, height: 800 } });
await page.screenshot({ path: "/tmp/p1_devil2_field.png", clip: { x: 640, y: 0, width: 640, height: 800 } });
await browser.close();

// ── analyze both halves ──
const faceImg = loadPNG("/tmp/p1_devil2_face.png");
const fieldImg = loadPNG("/tmp/p1_devil2_field.png");
const faceBl = blur(faceImg.lum, faceImg.W, faceImg.H, 8);
const fieldBl = blur(fieldImg.lum, fieldImg.W, fieldImg.H, 8);
const faceR = topEdgeNotch(faceBl, faceImg.W, faceImg.H);
const fieldR = topEdgeNotch(fieldBl, fieldImg.W, fieldImg.H);

console.log("HARNESS:", harness, "| page errors:", errs.length);
console.log("FACE  (old, zero_two):", JSON.stringify(faceR));
console.log("FIELD (new, zero_two):", JSON.stringify(fieldR));
console.log("\nVERDICT:");
console.log("  old face   — horns detected:", faceR.horns ? "YES (expected — zero_two had horns)" : "no");
console.log("  new field  — horns detected:", fieldR.horns ? "FAIL — monster silhouette" : "NO — clean dome/field, devil test PASS");

process.exit(errs.length === 0 && !fieldR.horns ? 0 : 2);