// P1 DEVIL TEST — NUMERIC (no vision model needed).
// Pattern analysis on the captured frames:
//   field (new) vs face (old).
// A "monster reading" needs: (a) two symmetric pointed protrusions above the
// mass (horns), (b) concentrated dark holes inside bright masses (eyes/skull),
// (c) rows of alternating bright/dark short segments (teeth).
// The field should show NONE; the old face legitimately has eyes+mouth (it's
// a character), so it trips (b) — expected.
import fs from "fs";
import zlib from "zlib";

// ── decode png (stdlib only: parse chunks + inflate IDAT, un-filter scanlines) ──
function load(path) {
  const buf = fs.readFileSync(path);
  let off = 8; // skip signature
  let W = 0, H = 0, bitDepth = 0, colorType = 0;
  const idat = [];
  while (off < buf.length) {
    const len = buf.readUInt32BE(off);
    const type = buf.toString("ascii", off + 4, off + 8);
    const data = buf.subarray(off + 8, off + 8 + len);
    if (type === "IHDR") {
      W = data.readUInt32BE(0); H = data.readUInt32BE(4);
      bitDepth = data[8]; colorType = data[9];
    } else if (type === "IDAT") idat.push(data);
    off += 12 + len;
    if (type === "IEND") break;
  }
  const raw = zlib.inflateSync(Buffer.concat(idat));
  const bpp = 4; // RGBA
  const stride = W * bpp;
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

const analyze = (img) => {
  const { W, H, lum } = img;
  // 1) top region mass + sharp protrusion count: connected bright columns in
  //    the upper 25% — horns = exactly 2 narrow, separated, pointed columns
  const row = (y) => Array.from({ length: W }, (_, x) => lum[y * W + x]);
  let protrusions = 0;
  const midX = W / 2;
  for (let y = Math.floor(H * 0.05); y < H * 0.28; y++) {
    const r = row(y);
    // count bright runs (lum > 0.25) wider than 3px, split left/right of center
    let run = 0, runsL = 0, runsR = 0;
    for (let x = 0; x < W; x++) {
      if (r[x] > 0.25) run++;
      else { if (run >= 3 && run <= 30) { if (x < midX) runsL++; else runsR++; } run = 0; }
    }
    if (run >= 3 && run <= 30) { if (W < midX) runsL++; else runsR++; }
    protrusions = Math.max(protrusions, runsL + runsR);
  }
  // 2) dark-hole count: local minima (lum < 0.12) enclosed by bright ring in
  //    the central mass — eyes/skull sockets
  let holes = 0;
  for (let y = 4; y < H - 4; y += 2) {
    for (let x = 4; x < W - 4; x += 2) {
      const c = lum[y * W + x];
      if (c > 0.15) continue;
      let brightRing = 0;
      for (const [dx, dy] of [[-4, 0], [4, 0], [0, -4], [0, 4], [-3, -3], [3, 3], [-3, 3], [3, -3]]) {
        if (lum[(y + dy) * W + (x + dx)] > 0.22) brightRing++;
      }
      if (brightRing >= 5) holes++;
    }
  }
  // 3) teeth: alternating bright/dark cells in a horizontal band
  let teeth = 0;
  for (let y = Math.floor(H * 0.4); y < H * 0.7; y += 2) {
    let alt = 0, prev = -1;
    for (let x = 0; x < W; x++) {
      const b = lum[y * W + x] > 0.2 ? 1 : 0;
      if (b !== prev && x > 0) alt++;
      prev = b;
    }
    if (alt > 24) teeth++;
  }
  return { protrusions, holes, teeth };
};

const field = analyze(load("/tmp/p1_devil_field.png"));
const face = analyze(load("/tmp/p1_devil_face.png"));

const fieldDevil = field.protrusions >= 2 && field.holes >= 2;
const faceDevil = face.protrusions >= 2 && face.holes >= 2;

console.log("FIELD  protrusions:", field.protrusions, "holes:", field.holes, "teeth-bands:", field.teeth);
console.log("FACE   protrusions:", face.protrusions, "holes:", face.holes, "teeth-bands:", face.teeth);
console.log("FIELD devil reading:", fieldDevil ? "FAIL — monster pattern" : "PASS — abstract light");
console.log("FACE  devil reading:", faceDevil ? "monster-pattern present (expected: it's a character)" : "no monster pattern");

process.exit(fieldDevil ? 2 : 0);