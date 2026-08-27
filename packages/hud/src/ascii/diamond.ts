/**
 * P33 — DIAMMOND SAMPLER: the pure diamond engine of real-time ASCII.
 *
 * A real ASCII generator, not a lookup: any live canvas (the 3D hologram, the
 * parametric anime face) is rasterized into a character grid every frame.
 *
 * Techniques (researched from three.js AsciiEffect, jsascii, canvas-ascii-art):
 *   • 70-char density ramp (dark → bright) for smooth tonal shading
 *   • Sobel edge detection on the luminance field → directional glyphs
 *     (─ │ ╱ ╲) so outlines stay CRISP instead of blurry blob-ASCII
 *   • per-cell true color sampled from the source, blended toward persona tint
 *   • gamma correction so mid-tones don't crush to darkness
 *   • P40 temporal anti-flicker — luminance is EMA-smoothed across frames so
 *     characters don't jitter between adjacent ramp glyphs on tiny sub-pixel
 *     moves (the classic shimmer in naive ASCII renderers). P49 extends that same
 *     smoothing to the gradient DIRECTION so edge glyphs (─ ╲ │ ╱) never
 *     flip-flop on fine diagonals.
 */

// 70-level density ramp, dark → bright (classic extended set)
export const RAMP =
  " .'`^\",:;Il!i~+_-?][}{1)(|/tfjrxnuvczXYUJCLQ0OZmwqpdbkhao*#MW&8%B@$";

// directional edge glyphs, indexed by quantized gradient angle
const EDGE_CHARS = ["─", "╲", "│", "╱"]; // 0°, 45°, 90°, 135°

export interface Cell {
  ch: string;
  r: number;
  g: number;
  b: number;
}

export interface DiamondOpts {
  /** luminance below this → empty cell */
  floor?: number;
  /** edge magnitude above this → directional glyph */
  edgeBoost?: number;
  /** gamma <1 lifts mid-tones */
  gamma?: number;
  /** P40: 0-1 temporal smoothing on luminance (0 = off, 0.55 default) */
  temporal?: number;
  /**
   * P59: peak-preserving downscale. A single drawImage averages each target
   * cell's entire source footprint (~7×13 px at 1280×800→182×61), which crushes
   * small bright features — the ~3px dotted-ring dots fell below the luminance
   * floor and vanished in CIRCLE mode. With peak:true the source is first
   * downscaled to an intermediate buffer, then MAX-pooled into the grid so the
   * brightest pixel in each cell wins and small bright dots/lines survive.
   */
  peak?: boolean;
}

/**
 * P70 — aspect-true ASCII grid sizing.
 * Cell counts must be capped UNIFORMLY: clipping one axis independently
 * (e.g. cols ≤ 190 while rows keep growing) silently changes the grid's
 * aspect vs the screen, and every circle in the rasterized scene renders
 * as a squashed oval. Both axes therefore scale by the SAME factor k until
 * both caps are satisfied — resolution drops a little, shape stays true.
 */
export function computeAsciiGrid(
  vw: number, vh: number, cellW: number, cellH: number,
  maxCols: number, maxRows: number,
): { cols: number; rows: number } {
  let cols = Math.max(20, Math.floor(vw / cellW));
  let rows = Math.max(20, Math.floor(vh / cellH));
  const k = Math.min(maxCols / cols, maxRows / rows, 1);
  cols = Math.max(20, Math.floor(cols * k));
  rows = Math.max(20, Math.floor(rows * k));
  return { cols, rows };
}

export class DiamondSampler {
  private canvas: HTMLCanvasElement;
  private ctx: CanvasRenderingContext2D | null;
  private lum: Float32Array = new Float32Array(0);
  private lumSm: Float32Array = new Float32Array(0); // P40 smoothed luminance
  private gxSm: Float32Array = new Float32Array(0);   // P49 smoothed gradient X
  private gySm: Float32Array = new Float32Array(0);   // P49 smoothed gradient Y
  private prevW = 0;
  private prevH = 0;
  // P59: intermediate buffer for the peak-preserving downscale
  private mid: HTMLCanvasElement | null = null;
  private midCtx: CanvasRenderingContext2D | null = null;

  constructor() {
    this.canvas = document.createElement("canvas");
    this.ctx = this.canvas.getContext("2d", { willReadFrequently: true });
  }

  get ok(): boolean {
    return this.ctx !== null;
  }

  /**
   * P59: peak-preserving downscale → cols×rows RGBA buffer.
   * Downscale the source into an intermediate buffer (≤3× the target, never
   * upscaled), then MAX-pool it into the grid: each cell keeps the BRIGHTEST
   * pixel of its footprint, so small bright features (ring dots, wireframes)
   * survive instead of being averaged into the background.
   */
  private peakPool(src: HTMLCanvasElement, cols: number, rows: number): Uint8ClampedArray | null {
    if (!this.mid) {
      this.mid = document.createElement("canvas");
      this.midCtx = this.mid.getContext("2d", { willReadFrequently: true });
    }
    const mctx = this.midCtx;
    if (!mctx) return null;
    const scale = Math.min(1, (cols * 3) / src.width, (rows * 3) / src.height);
    const mw = Math.max(cols, Math.round(src.width * scale));
    const mh = Math.max(rows, Math.round(src.height * scale));
    if (this.mid.width !== mw || this.mid.height !== mh) {
      this.mid.width = mw;
      this.mid.height = mh;
    }
    mctx.clearRect(0, 0, mw, mh);
    mctx.drawImage(src, 0, 0, mw, mh);
    let sd: Uint8ClampedArray;
    try {
      sd = mctx.getImageData(0, 0, mw, mh).data;
    } catch {
      return null; // tainted / context lost
    }
    const out = new Uint8ClampedArray(cols * rows * 4);
    for (let y = 0; y < rows; y++) {
      const y0 = Math.floor((y * mh) / rows);
      const y1 = Math.max(y0 + 1, Math.floor(((y + 1) * mh) / rows));
      for (let x = 0; x < cols; x++) {
        const x0 = Math.floor((x * mw) / cols);
        const x1 = Math.max(x0 + 1, Math.floor(((x + 1) * mw) / cols));
        let best = -1;
        let bestLum = -1;
        for (let yy = y0; yy < y1; yy++) {
          const rowOff = yy * mw;
          for (let xx = x0; xx < x1; xx++) {
            const j = (rowOff + xx) * 4;
            const l = 0.2126 * sd[j] + 0.7152 * sd[j + 1] + 0.0722 * sd[j + 2];
            if (l > bestLum) { bestLum = l; best = j; }
          }
        }
        if (best >= 0) {
          const o = (y * cols + x) * 4;
          out[o] = sd[best];
          out[o + 1] = sd[best + 1];
          out[o + 2] = sd[best + 2];
          out[o + 3] = 255;
        }
      }
    }
    return out;
  }

  /**
   * Sample a source canvas into a cols×rows character grid.
   * Returns a dense array of rows*cols entries; null = empty space.
   */
  sample(src: HTMLCanvasElement, cols: number, rows: number, opts: DiamondOpts = {}): (Cell | null)[] | null {
    const ctx = this.ctx;
    if (!ctx || src.width === 0 || src.height === 0) return null;
    const floor = opts.floor ?? 0.055;
    const edgeTh = opts.edgeBoost ?? 0.38;
    const gamma = opts.gamma ?? 0.85;

    if (this.canvas.width !== cols || this.canvas.height !== rows) {
      this.canvas.width = cols;
      this.canvas.height = rows;
    }
    let data: Uint8ClampedArray | null = null;
    // P59: peak-preserving downscale keeps small bright features (ring dots)
    if (opts.peak) data = this.peakPool(src, cols, rows);
    if (!data) {
      ctx.clearRect(0, 0, cols, rows);
      ctx.drawImage(src, 0, 0, cols, rows);
      try {
        data = ctx.getImageData(0, 0, cols, rows).data;
      } catch {
        return null; // tainted / context lost
      }
    }

    const n = cols * rows;
    if (this.lum.length !== n) { this.lum = new Float32Array(n); this.lumSm = new Float32Array(n); this.gxSm = new Float32Array(n); this.gySm = new Float32Array(n); }
    const lum = this.lum;
    const sm = this.lumSm;
    const gxs = this.gxSm, gys = this.gySm;
    const temporal = opts.temporal ?? 0.55;
    const doTemporal = temporal > 0 && this.prevW === cols && this.prevH === rows;
    for (let i = 0; i < n; i++) {
      const j = i * 4;
      const raw = (0.2126 * data[j] + 0.7152 * data[j + 1] + 0.0722 * data[j + 2]) / 255;
      lum[i] = raw;
      sm[i] = doTemporal ? sm[i] + (raw - sm[i]) * temporal : raw;
    }
    this.prevW = cols;
    this.prevH = rows;

    const out: (Cell | null)[] = new Array(n).fill(null);
    for (let y = 0; y < rows; y++) {
      for (let x = 0; x < cols; x++) {
        const i = y * cols + x;
        const L = doTemporal ? sm[i] : lum[i];
        if (L < floor) continue;
        const xl = Math.max(0, x - 1), xr = Math.min(cols - 1, x + 1);
        const yu = Math.max(0, y - 1), yd = Math.min(rows - 1, y + 1);

        // ── P45: COLOR-AWARE Sobel — per-channel gradient, max magnitude ──────
        // Luminance-only Sobel misses color boundaries of equal luminance (e.g.
        // green hair against a red/pink glow). Computing the gradient per RGB
        // channel and keeping the strongest channel crisps up every boundary.
        const idx = (yy: number, xx: number) => (yy * cols + xx) * 4;
        let bestGx = 0, bestGy = 0, bestMag = 0;
        for (let c = 0; c < 3; c++) {
          const cgx =
            data[idx(y, xr) + c] - data[idx(y, xl) + c] +
            0.5 * (data[idx(yu, xr) + c] - data[idx(yu, xl) + c]) +
            0.5 * (data[idx(yd, xr) + c] - data[idx(yd, xl) + c]);
          const cgy =
            data[idx(yd, x) + c] - data[idx(yu, x) + c] +
            0.5 * (data[idx(yd, xl) + c] - data[idx(yu, xl) + c]) +
            0.5 * (data[idx(yd, xr) + c] - data[idx(yu, xr) + c]);
          const m = cgx * cgx + cgy * cgy;
          if (m > bestMag) { bestMag = m; bestGx = cgx; bestGy = cgy; }
        }
        const mag = Math.sqrt(bestMag) / 255; // same 0..1 scale as luminance

        // P49: smooth the gradient DIRECTION too, not just luminance — raw frame
        // gradients jitter, which flips edge glyphs (╱⇄╲) frame-to-frame on
        // fine diagonals. EMA the gradient components so direction is stable.
        let gx = bestGx, gy = bestGy, gmag = mag;
        if (doTemporal) {
          gx = gxs[i] + (bestGx - gxs[i]) * temporal;
          gy = gys[i] + (bestGy - gys[i]) * temporal;
          gxs[i] = gx; gys[i] = gy;
          gmag = Math.sqrt(gx * gx + gy * gy) / 255;
        }

        let ch: string;
        if (gmag > edgeTh && L > 0.07 && L < 0.92) {
          // edge cell: glyph follows the edge direction (perpendicular to gradient)
          const ang = Math.atan2(gy, gx); // -π..π
          const q = Math.round(((ang + Math.PI) / Math.PI) * 4) % 4;
          ch = EDGE_CHARS[q];
        } else {
          const lg = Math.pow(L, gamma);
          ch = RAMP[Math.min(RAMP.length - 1, Math.floor(lg * RAMP.length))];
          if (ch === " ") continue;
        }

        const j = i * 4;
        out[i] = { ch, r: data[j], g: data[j + 1], b: data[j + 2] };
      }
    }
    return out;
  }
}

/**
 * Paint a sampled grid onto an output 2D context.
 * Persona tint: each cell's true color is blended toward the persona color
 * and scaled by its own luminance — the hologram glow.
 */
export function paintCells(
  ctx: CanvasRenderingContext2D,
  cells: (Cell | null)[],
  cols: number,
  rows: number,
  cellW: number,
  cellH: number,
  offX: number,
  offY: number,
  tint: [number, number, number],
  tintMix = 0.45,
  fontPx?: number
) {
  ctx.font = `${fontPx ?? cellH - 1}px "JetBrains Mono", "Fira Code", monospace`;
  ctx.textBaseline = "top";
  for (let y = 0; y < rows; y++) {
    for (let x = 0; x < cols; x++) {
      const c = cells[y * cols + x];
      if (!c) continue;
      const lum = (0.2126 * c.r + 0.7152 * c.g + 0.0722 * c.b) / 255;
      const k = 0.35 + lum * 0.85;
      const cr = (c.r * (1 - tintMix) + tint[0] * tintMix) * k;
      const cg = (c.g * (1 - tintMix) + tint[1] * tintMix) * k;
      const cb = (c.b * (1 - tintMix) + tint[2] * tintMix) * k;
      ctx.fillStyle = `rgb(${Math.min(255, cr) | 0},${Math.min(255, cg) | 0},${Math.min(255, cb) | 0})`;
      ctx.fillText(c.ch, offX + x * cellW, offY + y * cellH);
    }
  }
}
