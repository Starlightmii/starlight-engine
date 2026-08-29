/**
 * P40 — WAVE PERSONA ENGINE.
 *
 * She is not an ASCII character, not a 3D model, not a portrait with a glow.
 * She is a LIVE WAVE-FIELD PERSONA: thousands of thin luminous filaments that
 * continuously form the face. Identity stays stable while the surface flows —
 * a digital consciousness temporarily taking anime form.
 *
 * Architecture (per the wave-persona spec):
 *   • IDENTITY FIELD (§5) — the parametric anime face (src/ascii/animeFace.ts)
 *     is painted every frame onto a low-res offscreen canvas. It already carries
 *     emotion, gaze, blink, viseme, poke, breathing, present-lean. The waves
 *     REVEAL that invisible sculpture; they never deform the identity itself.
 *   • FILAMENT FIELD — ~74 horizontal flowing filaments trace the identity
 *     luminance. Brightness = luminance + edge boost, so identity boundaries
 *     (eyes, brows, jaw, hair edges, horns) glow brightest while the face
 *     interior stays darker → volumetric holographic depth (§2, §6, §30).
 *   • MOTION (§7) — 70% slow low-frequency drift, expression-driven amplitude
 *     (speaking), emotion-driven speed (energy), state behavior (§16-18):
 *     LISTENING = brighter + particles drift inward, THINKING = slower + data
 *     specks orbit, SPEAKING = livelier waves synced to the mouth viseme.
 *   • DISSOLUTION (§9) — edge particles break off the silhouette and fade
 *     into the pure-black negative space (§33).
 *   • GLOW (§34) — two-pass render (wide faint aura + thin bright core),
 *     never a neon cloud.
 *   • PERSONA MORPH (§28) — switching persona is one consciousness changing
 *     form: palette crossfade + brief field turbulence + particle burst.
 *
 * Canvas 2D renderer (§38 low-complexity path), ~6k field samples/frame,
 * brightness-bucketed batched strokes → 60fps. Adaptive quality drops row
 * density + particles if frame time climbs (§42). Reduced-motion respected.
 */
import { useEffect, useRef } from "react";
import { useHolo, type PersonaId } from "../store/holo";
import ModeMeta from "../hud/ModeMeta";
import { drawAnimeFace, FACE_W, FACE_H } from "../ascii/animeFace";
import { FieldEngine } from "../field";

// §3 — color language. moonlight: mint/emerald. zero_two: red-pink (love).
const PALETTES: Record<PersonaId, { core: [number, number, number]; mid: [number, number, number]; deep: [number, number, number] }> = {
  moonlight: { core: [184, 255, 232], mid: [99, 230, 192], deep: [13, 95, 78] },   // #B8FFE8 / #63E6C0 / #0D5F4E
  zero_two: { core: [255, 194, 212], mid: [255, 122, 158], deep: [95, 13, 38] },  // pink-red love
};

// identity-field sampling resolution (§40 — low internal grid, upscaled)
const FIELD_W = 160;
const FIELD_H = Math.round((FIELD_W * FACE_H) / FACE_W); // 186

const NB = 10; // brightness buckets for batched strokes

interface Particle { x: number; y: number; vx: number; vy: number; life: number; max: number; s: number }

const lerp3 = (a: [number, number, number], b: [number, number, number], t: number): [number, number, number] =>
  [a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, a[2] + (b[2] - a[2]) * t];

export default function WavePersona() {
  const outRef = useRef<HTMLCanvasElement>(null);

  useEffect(() => {
    const out = outRef.current;
    if (!out) return;
    const ctx = out.getContext("2d");
    if (!ctx) return;

    // identity field canvases
    const faceCanvas = document.createElement("canvas");
    faceCanvas.width = FACE_W; faceCanvas.height = FACE_H;
    const faceCtx = faceCanvas.getContext("2d");
    const fieldCanvas = document.createElement("canvas");
    fieldCanvas.width = FIELD_W; fieldCanvas.height = FIELD_H;
    const fieldCtx = fieldCanvas.getContext("2d", { willReadFrequently: true });
    if (!faceCtx || !fieldCtx) return;

    const reduced = useHolo.getState().calmMode ||
      window.matchMedia("(prefers-reduced-motion: reduce)").matches;

    // identity engine — the Living Intelligence Field (P1). The filaments no
    // longer trace a face; they trace THIS. Rendered to a low-res grid, then
    // the wave field samples its luminance.
    const fieldEngine = new FieldEngine(900);
    fieldEngine.resize(FIELD_W, FIELD_H);
    const fieldSrc = document.createElement("canvas");
    fieldSrc.width = FIELD_W; fieldSrc.height = FIELD_H;
    const fieldSrcCtx = fieldSrc.getContext("2d");
    if (!fieldSrcCtx) return;

    let raf = 0, last = 0, alive = true;
    const FPS = 60;

    // blink — smooth envelope (§11): open→closed→open ~160ms, occasional long blink
    let blinkT = 1.5, blinkStart = -1, blinkDur = 0.16;
    // gaze (P35-style): follows cursor while fresh, drifts when idle
    let mouseX = -1, mouseY = -1, mouseTs = 0;
    let gazeX = 0, gazeY = 0, gazeTX = 0, gazeTY = 0, gazeNext = 0;
    let poke = 0;
    let present = 0;
    // P53: she notices when you look at her creation
    let noticeCd = 0;    // cooldown between delight spikes
    let noticedAt = -10; // when she last caught you looking
    // P54: she notices when you come back after being away
    let awaySince = -1;   // when the cursor went stale (-1 = never fresh yet)
    let returnedAt = -10; // when she last welcomed you back
    // smoothed emotion (P34-style easing)
    const emo = { energy: 0.3, warmth: 0.6, humor: 0.2, confidence: 0.5, curiosity: 0.4, seriousness: 0.3 };
    // particles (§9 dissolution)
    const parts: Particle[] = [];
    // persona morph (§28)
    let curPersona: PersonaId = useHolo.getState().persona;
    let prevPalette = PALETTES[curPersona];
    let morphStart = -10;
    // P68 parity with the rings (P63): emotional-moment flare state
    let lastMoment = 0;
    let momentT = -10;
    // adaptive quality (§42)
    let emaDt = 16, lowQ = false;

    const onMouse = (e: MouseEvent) => { mouseX = e.clientX; mouseY = e.clientY; mouseTs = performance.now(); };
    const onClick = (e: MouseEvent) => {
      const vw = window.innerWidth, vh = window.innerHeight;
      if (Math.abs(e.clientX - vw / 2) < vw * 0.3 && Math.abs(e.clientY - vh / 2) < vh * 0.42) poke = 1;
    };
    window.addEventListener("mousemove", onMouse);
    window.addEventListener("click", onClick);

    const lum = new Float32Array(FIELD_W * FIELD_H);

    // P42 — object field: reveals her construction as a wave form beside her
    const OBJ_W = 100, OBJ_H = 74;
    const objCanvas = document.createElement("canvas");
    objCanvas.width = OBJ_W; objCanvas.height = OBJ_H;
    const objCtx = objCanvas.getContext("2d", { willReadFrequently: true });
    const objLum = new Float32Array(OBJ_W * OBJ_H);

    // P44 — she speaks in wave mode: glowing words + floating emotion glyphs
    let bubbleText = "", bubbleShown = 0, bubbleHold = 0;
    const emotes: { x: number; y: number; vy: number; glyph: string; a: number }[] = [];
    let emoteNext = 0;

    const tick = (now: number) => {
      if (!alive) return;
      raf = requestAnimationFrame(tick);
      const dtMs = now - last;
      if (dtMs < 1000 / FPS) return;
      emaDt = emaDt * 0.95 + Math.min(100, dtMs) * 0.05;
      lowQ = emaDt > 26 ? true : emaDt < 18 ? false : lowQ;
      last = now;

      const vw = window.innerWidth, vh = window.innerHeight;
      if (out.width !== vw || out.height !== vh) { out.width = vw; out.height = vh; }
      const st = useHolo.getState();
      const t = now / 1000;
      const dt = Math.min(0.05, dtMs / 1000);

      // ── P2: drive the field's LIFE UNIFORMS from the living state machine ──
      {
        const life = st.lifeState;
        const nowMs = performance.now();
        let rate = 0;
        if (life === "LISTENING") {
          rate = st.events.filter((e) => e.raw.toLowerCase().includes("asrpartial") && nowMs - e.ts * 1000 < 1500).length;
        } else if (life === "THINKING") {
          rate = st.events.filter((e) => e.raw.toLowerCase().includes("llmtoken") && nowMs - e.ts * 1000 < 1500).length;
        }
        fieldEngine.applyLife(life, rate, st.persona === "zero_two");
      }

      // ── persona morph detection (§28) ────────────────────────────────────
      if (st.persona !== curPersona) {
        prevPalette = PALETTES[curPersona];
        curPersona = st.persona;
        morphStart = t;
        if (!reduced) {
          for (let i = 0; i < 60; i++) {
            const a = Math.random() * Math.PI * 2, r = 40 + Math.random() * 60;
            parts.push({
              x: FIELD_W / 2 + Math.cos(a) * r * 0.6, y: FIELD_H * 0.42 + Math.sin(a) * r * 0.5,
              vx: Math.cos(a) * (14 + Math.random() * 22), vy: Math.sin(a) * (10 + Math.random() * 18) - 6,
              life: 0, max: 1 + Math.random() * 1.2, s: 1 + Math.random() * 1.6,
            });
          }
        }
      }
      const morphK = Math.max(0, 1 - (t - morphStart) / 1.2); // 1 at switch → 0 over 1.2s
      const morphEase = morphK * morphK;
      const pal0 = PALETTES[curPersona];
      const core = lerp3(prevPalette.core, pal0.core, 1 - morphEase * 0.85);
      const mid = lerp3(prevPalette.mid, pal0.mid, 1 - morphEase * 0.85);
      const deep = lerp3(prevPalette.deep, pal0.deep, 1 - morphEase * 0.85);

      // ── blink envelope (§11) ─────────────────────────────────────────────
      if (t > blinkT) { blinkStart = t; blinkDur = Math.random() < 0.12 ? 0.4 : 0.16; blinkT = t + 2.2 + Math.random() * 3.4; }
      let blink = 0;
      if (blinkStart > 0 && t - blinkStart < blinkDur) {
        const p = (t - blinkStart) / blinkDur;
        blink = Math.sin(p * Math.PI); // smooth 0→1→0
      }

      // ── gaze / poke / present / emotion easing ───────────────────────────
      poke = Math.max(0, poke - 0.02);
      present += ((st.projected ? 1 : 0) - present) * 0.06;
      const mouseFresh = performance.now() - mouseTs < 2500 && mouseX >= 0;
      const mTX = Math.max(-1, Math.min(1, (mouseX - vw / 2) / (vw * 0.35)));
      const mTY = Math.max(-1, Math.min(1, (mouseY - vh / 2) / (vh * 0.4)));
      // P54: presence awareness — away >8s then back: she warms to your
      // return (gentle spike + a few sparkles near her face) and her eyes
      // stay on you a moment. Only counts once you've been here before.
      if (mouseFresh) {
        if (awaySince >= 0 && t - awaySince > 8 && t - returnedAt > 10) {
          st.noticeReturn();
          returnedAt = t;
          for (let i = 0; i < 3; i++) {
            emotes.push({
              x: vw / 2 + (Math.random() - 0.5) * 140,
              y: vh * 0.32 + Math.random() * 40,
              vy: -(16 + Math.random() * 18),
              glyph: "✦",
              a: 1,
            });
          }
        }
        awaySince = -1;
      } else if (awaySince < 0 && mouseX >= 0) {
        awaySince = t; // cursor went stale — start counting the absence
      }
      if (mouseFresh) { gazeTX = mTX; gazeTY = mTY; }
      else if (t > gazeNext) {
        gazeTX = (Math.random() - 0.5) * 1.4;
        gazeTY = (Math.random() - 0.5) * 0.8;
        gazeNext = t + 1.6 + Math.random() * 2.4;
      }
      // P52: joint attention — while presenting, she alternates between her
      // creation and your cursor: "look at this — are you seeing it?" A slow
      // oscillation blends the object glance over whichever base gaze is live.
      if (present > 0.25) {
        const look = Math.min(1, (present - 0.25) / 0.5);
        const osc = 0.5 + 0.5 * Math.sin(t * 1.1); // ~5.7s cycle
        const objX = 0.85, objY = -0.3;
        const baseX = mouseFresh ? mTX : gazeTX, baseY = mouseFresh ? mTY : gazeTY;
        gazeTX = baseX * (1 - look * osc) + objX * look * osc;
        gazeTY = baseY * (1 - look * osc) + objY * look * osc;
      }
      // P53: she notices when you look at her creation — hover the wave form
      // while she presents and she delights: warmth spike + hearts over the
      // object + her eyes flick to you to read your reaction.
      noticeCd = Math.max(0, noticeCd - dt);
      if (st.projected && present > 0.5 && mouseFresh && noticeCd <= 0) {
        const oDisp = Math.min(90, Math.max(40, vw * 0.16));
        const oox = vw - oDisp - 20, ooy = vh * 0.5 - oDisp * 0.4;
        if (mouseX >= oox - 20 && mouseX <= oox + oDisp + 20 &&
            mouseY >= ooy - 20 && mouseY <= ooy + oDisp * 0.8 + 20) {
          st.noticeCreation();
          noticeCd = 4;
          noticedAt = t;
          for (let i = 0; i < 5; i++) {
            emotes.push({
              x: oox + Math.random() * oDisp,
              y: ooy + Math.random() * oDisp * 0.4,
              vy: -(20 + Math.random() * 24),
              glyph: Math.random() < 0.6 ? "♥" : "✦",
              a: 1,
            });
          }
        }
      }
      // right after she catches you looking, her eyes flick to you — reading
      // your reaction — before returning to the object (fast ease so the
      // flick actually reads as a glance, ~0.4s to land). Same hold applies
      // right after she welcomes you back (P54).
      if ((t - noticedAt < 2.0 || t - returnedAt < 2.0) && mouseFresh) {
        gazeTX = mTX; gazeTY = mTY;
        gazeX += (gazeTX - gazeX) * 0.14;
        gazeY += (gazeTY - gazeY) * 0.14;
      }
      gazeX += (gazeTX - gazeX) * 0.06;
      gazeY += (gazeTY - gazeY) * 0.06;
      const tgt = st.emotion, k = 0.045;
      emo.energy += (tgt.energy - emo.energy) * k;
      emo.warmth += (tgt.warmth - emo.warmth) * k;
      emo.humor += (tgt.humor - emo.humor) * k;
      emo.confidence += (tgt.confidence - emo.confidence) * k;
      emo.curiosity += (tgt.curiosity - emo.curiosity) * k;
      emo.seriousness += (tgt.seriousness - emo.seriousness) * k;

      // ── paint the IDENTITY FIELD (P1) — the Living Intelligence Field ──
      // The filaments trace a persistent field of intelligence, not a face.
      fieldEngine.render(fieldSrcCtx, {
        persona: st.persona, phase: st.phase, mouth: st.mouth, emotion: emo,
        energyBurst: st.speaking ? st.mouth : 0, now: t, dt,
      });
      fieldCtx.clearRect(0, 0, FIELD_W, FIELD_H);
      fieldCtx.drawImage(fieldSrc, 0, 0, FIELD_W, FIELD_H);
      let img: ImageData;
      try { img = fieldCtx.getImageData(0, 0, FIELD_W, FIELD_H); } catch { return; }
      const d = img.data;
      for (let i = 0; i < FIELD_W * FIELD_H; i++) {
        const j = i * 4;
        const rgb = (0.2126 * d[j] + 0.7152 * d[j + 1] + 0.0722 * d[j + 2]) / 255;
        lum[i] = rgb * (d[j + 3] / 255); // respect alpha → true density
      }
      const sample = (x: number, y: number) => {
        const xi = x | 0, yi = y | 0;
        if (xi < 0 || yi < 0 || xi >= FIELD_W || yi >= FIELD_H) return 0;
        return lum[yi * FIELD_W + xi];
      };

      // ── state + emotion → field behavior (§16-19) ────────────────────────
      const speaking = st.speaking;
      const listening = st.phase === "LISTENING";
      const thinking = st.phase === "THINKING";
      // P68 parity with the rings (P63): emotional moments ripple the field —
      // noticeCreation / noticeReturn / projectObject bump momentFlare; the
      // wave field blooms softly for ~1.2s (same ease-out envelope).
      if (st.momentFlare !== lastMoment) { lastMoment = st.momentFlare; momentT = t; }
      const momentEnv = Math.max(0, 1 - (t - momentT) / 1.2);
      const moment = Math.pow(momentEnv, 1.6);
      const speedMul = reduced ? 0.4 : thinking ? 0.55 : 1;
      let amp = (1.1 + emo.energy * 1.3) * (reduced ? 0.35 : 1) * (speaking ? 1 + st.mouth * 0.7 : 1);
      amp *= 1 + morphEase * 1.6; // turbulence while changing form
      amp *= 1 + moment * 0.5;    // P68: moment swell
      let bright = (0.9 + emo.warmth * 0.25) * (listening ? 1.15 : thinking ? 0.85 : 1);
      bright *= 1 + (speaking ? st.mouth * 0.2 : 0) + morphEase * 0.3 + moment * 0.7; // P68: moment brighten

      // ── display mapping ──────────────────────────────────────────────────
      const scale = Math.min((vw * 0.72) / FACE_W, (vh * 0.86) / FACE_H);
      const dispW = FACE_W * scale, dispH = FACE_H * scale;
      const offX = (vw - dispW) / 2, offY = (vh - dispH) / 2 - 8;
      const sx = dispW / FIELD_W, sy = dispH / FIELD_H;
      const breath = 1 + Math.sin(t * 0.9) * 0.004; // §15 — field breathing

      // §33 — pure black negative space
      ctx.fillStyle = "#000000";
      ctx.fillRect(0, 0, vw, vh);
      // §34 layer 3 — very soft large haze behind the head (controlled, thin)
      const hz = ctx.createRadialGradient(vw / 2, offY + dispH * 0.4, 10, vw / 2, offY + dispH * 0.4, dispH * 0.75);
      hz.addColorStop(0, `rgba(${deep[0] | 0},${deep[1] | 0},${deep[2] | 0},0.16)`);
      hz.addColorStop(1, "rgba(0,0,0,0)");
      ctx.fillStyle = hz;
      ctx.fillRect(0, 0, vw, vh);

      // ── FILAMENT FIELD (§4, §30) — brightness-bucketed batched strokes ───
      // P41 §8 — SOFTNESS HIERARCHY: identity anchors (eyes, brows, lips,
      // jaw, horns) render SHARP; cheeks/forehead medium; hair/shoulders/
      // outer field soft + flowing. Three sharpness classes × NB buckets.
      const rowStep = lowQ ? 3.6 : 2.5;
      const xStep = 2;
      const floor = 0.045;
      const segs: number[][][] = [0, 1, 2].map(() => Array.from({ length: NB }, () => []));
      const sway = Math.sin(t * 0.3 * speedMul) * 0.8; // whole-field slow drift
      const fcx = FIELD_W / 2; // field-space face center x
      // §8 sharpness at a field-space point (0 soft … 1 sharp).
      // Field space = face canvas (480×560) ÷3 → eyes y296→99 dx82→27,
      // brows y~245→82, lips y388→129, horns y44-164→15-55 dx96-160→32-53.
      const sharpAt = (fx: number, fy: number, edge: number): number => {
        const dx = Math.abs(fx - fcx);
        if (fy > 88 && fy < 110 && dx > 15 && dx < 40) return 1;      // eyes
        if (fy > 74 && fy < 88 && dx > 14 && dx < 42) return 1;       // brows
        if (fy > 120 && fy < 140 && dx < 12) return 0.9;              // lips
        if (fy < 56 && dx > 26) return 1;                             // horns / crown
        if (edge > 0.3 && fy > 44 && fy < 150) return 0.85;           // jaw + face silhouette
        if (dx > 58 || fy < 38 || fy > 152) return 0.12;              // hair / shoulders / outer
        return 0.45;                                                  // cheeks / forehead
      };
      for (let fy = 1; fy < FIELD_H - 1; fy += rowStep) {
        // per-row wave phase — rows never move identically (§4)
        const rowPh = fy * 0.5;
        const rowAmp = amp * (0.55 + 0.45 * Math.sin(fy * 0.31 + t * 0.5 * speedMul));
        let prevX = -1, prevY = -1, prevOk = false, prevCls = 0;
        for (let fx = 0; fx < FIELD_W; fx += xStep) {
          const L0 = sample(fx, fy);
          // §8 — soft regions flow MORE (hair behaves like a fluid field)
          const flowMul = 1 + (L0 < floor * 3 ? 0.9 : L0 < 0.16 ? 0.5 : 0);
          const disp = (
            rowAmp * Math.sin(fx * 0.11 + t * 1.1 * speedMul + rowPh) * 0.6 +
            rowAmp * Math.sin(fx * 0.047 - t * 0.7 * speedMul + rowPh * 0.6) * 0.4 + sway
          ) * flowMul;
          const yy = fy + disp;
          const L = sample(fx, yy);
          if (L < floor) { prevOk = false; continue; }
          // §2/§6 — edges glow brightest: add gradient magnitude
          const edge =
            Math.abs(sample(fx + 2, yy) - sample(fx - 2, yy)) +
            Math.abs(sample(fx, yy + 2) - sample(fx, yy - 2));
          const b = Math.min(1, (L * 0.85 + edge * 1.5) * bright);
          const sh = sharpAt(fx, fy, edge);
          const cls = sh >= 0.7 ? 0 : sh >= 0.4 ? 1 : 2; // 0 sharp, 1 medium, 2 soft
          const px = offX + fx * sx;
          const py = offY + yy * sy * breath;
          if (prevOk && cls === prevCls) {
            const q = Math.min(NB - 1, (b * NB) | 0);
            segs[cls][q].push(prevX, prevY, px, py);
          }
          prevX = px; prevY = py; prevOk = true; prevCls = cls;
        }
      }
      // §34 layer 1+2 — glow pass then core pass, per sharpness class
      ctx.lineCap = "round";
      const CLS_W = [1.1, 1.9, 3.1];   // sharp thin → soft wide
      const CLS_A = [1.0, 0.68, 0.36]; // sharp bright → soft faint
      for (let pass = 0; pass < 2; pass++) {
        const glow = pass === 0;
        for (let cls = 0; cls < 3; cls++) {
          if (glow && cls === 2) continue; // soft class is already haze-like
          ctx.lineWidth = glow ? CLS_W[cls] + 2.3 : CLS_W[cls];
          for (let q = 0; q < NB; q++) {
            const arr = segs[cls][q];
            if (!arr.length) continue;
            const b = (q + 0.5) / NB;
            const col = b > 0.55 ? lerp3(mid, core, (b - 0.55) / 0.45) : lerp3(deep, mid, b / 0.55);
            const a = (glow ? 0.05 + b * 0.16 : 0.14 + b * 0.86) * CLS_A[cls] * (0.75 + morphEase * 0.25);
            ctx.strokeStyle = `rgba(${col[0] | 0},${col[1] | 0},${col[2] | 0},${a.toFixed(3)})`;
            ctx.beginPath();
            for (let i = 0; i < arr.length; i += 4) {
              ctx.moveTo(arr[i], arr[i + 1]);
              ctx.lineTo(arr[i + 2], arr[i + 3]);
            }
            ctx.stroke();
          }
        }
      }

      // ── P42: OBJECT WAVE FIELD — her construction, revealed beside her ──────
      // When she constructs something, the object (already live in the hidden WebGL
      // scene) is re-rendered as a spinning wave form of filaments to her right,
      // so the two are visually linked — she built it, she presents it, it lives.
      if (st.projected && objCtx) {
        const src = document.querySelector<HTMLCanvasElement>("[data-holo-scene] canvas");
        if (src && src.width > 0) {
          // object sits at scene center → crop the middle of the scene canvas
          const cw = src.width, chh = src.height;
          const cropW = cw * 0.5, cropH = chh * 0.6;
          const cropX = (cw - cropW) / 2, cropY = (chh - cropH) / 2;
          objCtx.clearRect(0, 0, OBJ_W, OBJ_H);
          objCtx.drawImage(src, cropX, cropY, cropW, cropH, 0, 0, OBJ_W, OBJ_H);
          let od: ImageData;
          try { od = objCtx.getImageData(0, 0, OBJ_W, OBJ_H); } catch { od = null as unknown as ImageData; }
          if (od) {
            const dd = od.data;
            for (let i = 0; i < OBJ_W * OBJ_H; i++) {
              const j = i * 4;
              objLum[i] = ((0.2126 * dd[j] + 0.7152 * dd[j + 1] + 0.0722 * dd[j + 2]) / 255) * (dd[j + 3] / 255);
            }
            const objSamp = (x: number, y: number) => {
              const xi = Math.max(0, Math.min(OBJ_W - 1, x | 0));
              const yi = Math.max(0, Math.min(OBJ_H - 1, y | 0));
              return objLum[yi * OBJ_W + xi];
            };
            // filaments across the object field (single medium class, spinning)
            const oDisp = Math.min(90, Math.max(40, vw * 0.16));
            const oox = vw - oDisp - 20;                 // right side
            const ooy = vh * 0.5 - oDisp * 0.4;
            const oSx = oDisp / OBJ_W, oSy = (oDisp * 0.8) / OBJ_H;
            // P43: emotion drives her creation's liveliness — energetic = faster
            // spin + wilder flux; serious/calm = slow + composed; confidence
            // adds a steady assured motion. Using the eased emotion so it settle-syncs
            // with her face.
            const oSpeed = Math.max(0.3, 1 + (emo.energy - 0.3) * 1.2 + emo.confidence * 0.3);
            const oAmp = Math.max(0.5, (1.2 + emo.energy * 1.6) * (1 - emo.seriousness * 0.35));
            const oSeg: number[][] = Array.from({ length: NB }, () => []);
            for (let fy = 1; fy < OBJ_H - 1; fy += 2.4) {
              const rowA = oAmp + Math.sin(t * 1.4 * oSpeed + fy * 0.6) * 0.7;
              let px2 = -1, py2 = -1, ok2 = false;
              for (let fx = 0; fx < OBJ_W; fx += 2) {
                const yy = fy + Math.sin(fx * 0.12 + t * 1.3 * oSpeed + fy * 0.5) * rowA;
                const L = objSamp(fx, yy);
                if (L < 0.05) { ok2 = false; continue; }
                const edge = Math.abs(objSamp(fx + 1, yy) - objSamp(fx - 1, yy));
                const b = Math.min(1, L * 0.9 + edge * 1.6);
                const dx2 = oox + fx * oSx, dy2 = ooy + yy * oSy;
                if (ok2) {
                  const q = Math.min(NB - 1, (b * NB) | 0);
                  oSeg[q].push(px2, py2, dx2, dy2);
                }
                px2 = dx2; py2 = dy2; ok2 = true;
              }
            }
            ctx.lineCap = "round";
            for (let pass = 0; pass < 2; pass++) {
              ctx.lineWidth = pass === 0 ? 2.6 : 1.1;
              for (let q = 0; q < NB; q++) {
                const arr = oSeg[q];
                if (!arr.length) continue;
                const b = (q + 0.5) / NB;
                const col = b > 0.55 ? lerp3(mid, core, (b - 0.55) / 0.45) : lerp3(deep, mid, b / 0.55);
                const a = (pass === 0 ? 0.1 + b * 0.12 : 0.2 + b * 0.7) * (0.9);
                ctx.strokeStyle = `rgba(${col[0] | 0},${col[1] | 0},${col[2] | 0},${a.toFixed(3)})`;
                ctx.beginPath();
                for (let i = 0; i < arr.length; i += 4) {
                  ctx.moveTo(arr[i], arr[i + 1]);
                  ctx.lineTo(arr[i + 2], arr[i + 3]);
                }
                ctx.stroke();
              }
            }
            // label
            ctx.font = "11px \"JetBrains Mono\", monospace";
            ctx.textAlign = "right";
            ctx.fillStyle = `rgba(${core[0] | 0},${core[1] | 0},${core[2] | 0},0.85)`;
            ctx.fillText(`◈ ${st.projected.id.toUpperCase()}`, vw - 20, ooy - 10);
            ctx.textAlign = "left";
          }
        }
      }

      // ── P44: SHE SPEAKS IN WAVES — glowing words settle beside her ─────────
      // Typewriter-style line(s) of light, persona-tinted, held 1.6s after she
      // stops, then dissolved into the black. Emotional state shapes the glow.
      const speech = st.partial || st.transcript || "";
      if (st.speaking && speech) {
        if (speech !== bubbleText) { bubbleText = speech; bubbleShown = 0; }
        bubbleShown = Math.min(bubbleText.length, bubbleShown + 1.4);
        bubbleHold = t + 1.6;
      }
      if (bubbleText && (st.speaking || t < bubbleHold)) {
        const shown = bubbleText.slice(0, Math.floor(bubbleShown));
        if (shown) {
          const maxW = Math.min(36, Math.floor((vw * 0.3) / 9));
          const words = shown.split(" ");
          const lines: string[] = [];
          let cur = "";
          for (const w of words) {
            if ((cur + " " + w).trim().length > maxW && cur) { lines.push(cur); cur = w; }
            else cur = (cur ? cur + " " : "") + w;
          }
          if (cur) lines.push(cur);
          const fontPx = 15;
          // P47: avoid colliding with the wave-object on the right — when a
          // construction is live, her words slide to the LEFT of her face instead
          const objSide = st.projected ? -1 : 1; // -1 left (object on right), +1 right
          const bx = objSide > 0
            ? vw * 0.5 + dispW / 2 + 20
            : vw * 0.5 - dispW / 2 - 20 - Math.max(...lines.map((l) => l.length)) * fontPx * 0.6;
          const by = vh * 0.5 - (lines.length * fontPx * 1.25) / 2;
          const glow = (0.18 + (emo.warmth + emo.energy) * 0.14) * (0.85 + morphEase * 0.15);
          ctx.font = `${fontPx}px "JetBrains Mono", monospace`;
          ctx.textBaseline = "top";
          ctx.textAlign = "left";
          for (let i = 0; i < lines.length; i++) {
            const l = lines[i];
            const ly = by + i * fontPx * 1.25;
            // soft glow pass then core pass, same §34 technique
            ctx.shadowColor = `rgba(${core[0] | 0},${core[1] | 0},${core[2] | 0},${glow.toFixed(2)})`;
            ctx.shadowBlur = 10;
            ctx.fillStyle = `rgba(${core[0] | 0},${core[1] | 0},${core[2] | 0},0.9)`;
            ctx.fillText(l, bx, ly);
            ctx.shadowBlur = 0;
          }
          ctx.textAlign = "left";
        }
      } else if (!st.speaking && t > bubbleHold) {
        bubbleText = ""; bubbleShown = 0;
      }

      // ── P44: floating EMOTION EMOTES rise from her head (♪ ♥ ☆ ? !) ────
      if (t > emoteNext) {
        const picks: string[] = [];
        if (emo.warmth > 0.6) picks.push("♥");
        if (emo.humor > 0.5) picks.push("♪", "☆");
        if (emo.curiosity > 0.6) picks.push("?");
        if (emo.seriousness > 0.6) picks.push("…");
        if (emo.energy > 0.65) picks.push("✦");
        if (poke > 0.5) picks.push("!");
        if (st.speaking) picks.push("♪");
        if (picks.length) {
          const side = Math.random() < 0.5 ? -1 : 1;
          emotes.push({
            x: vw / 2 + side * dispW * 0.28,
            y: vh * 0.5 - dispH * 0.3,
            vy: -(14 + Math.random() * 18),
            glyph: picks[Math.floor(Math.random() * picks.length)],
            a: 1,
          });
          emoteNext = t + 0.5 + Math.random() * 1.1;
        } else {
          emoteNext = t + 0.8;
        }
      }
      const dtt = dt;
      for (let i = emotes.length - 1; i >= 0; i--) {
        const em = emotes[i];
        em.y += em.vy * dtt;
        em.a -= 0.012;
        if (em.a <= 0) { emotes.splice(i, 1); continue; }
        ctx.font = `16px "JetBrains Mono", monospace`;
        ctx.shadowColor = `rgba(${core[0] | 0},${core[1] | 0},${core[2] | 0},${(em.a * 0.6).toFixed(2)})`;
        ctx.shadowBlur = 8;
        ctx.fillStyle = `rgba(${core[0] | 0},${core[1] | 0},${core[2] | 0},${em.a.toFixed(2)})`;
        ctx.fillText(em.glyph, em.x, em.y);
        ctx.shadowBlur = 0;
      }

      // ── PARTICLES (§9 dissolution, §16 listening, §17 thinking) ─────────
      const cap = lowQ ? 80 : reduced ? 0 : 220;
      if (parts.length < cap && Math.random() < 0.5) {
        // spawn at silhouette edges: random spot with low-but-present density
        for (let tries = 0; tries < 6; tries++) {
          const rx = (Math.random() * FIELD_W) | 0, ry = (Math.random() * FIELD_H) | 0;
          const L = lum[ry * FIELD_W + rx];
          if (L > floor * 0.7 && L < floor * 4) {
            const outward = rx > FIELD_W / 2 ? 1 : -1;
            parts.push({
              x: rx, y: ry,
              vx: outward * (2 + Math.random() * 5) * (listening ? -0.6 : 1), // listening: drift IN
              vy: -(3 + Math.random() * 7),
              life: 0, max: 1.4 + Math.random() * 1.8, s: 0.8 + Math.random() * 1.4,
            });
            break;
          }
        }
      }
      for (let i = parts.length - 1; i >= 0; i--) {
        const p = parts[i];
        p.life += dt;
        if (p.life > p.max) { parts.splice(i, 1); continue; }
        p.x += p.vx * dt; p.y += p.vy * dt;
        const fade = 1 - p.life / p.max;
        const px = offX + p.x * sx, py = offY + p.y * sy;
        if (px < 0 || py < 0 || px > vw || py > vh) { parts.splice(i, 1); continue; }
        ctx.fillStyle = `rgba(${core[0] | 0},${core[1] | 0},${core[2] | 0},${(fade * 0.5).toFixed(3)})`;
        ctx.fillRect(px, py, p.s, p.s);
      }
      // §17 — thinking: tiny data specks orbiting the head
      if (thinking && !reduced) {
        for (let i = 0; i < 7; i++) {
          const a = t * (0.5 + i * 0.11) + i * 2.4;
          const rx = 62 + i * 7, ry = 26 + i * 4;
          const px = offX + (FIELD_W / 2 + Math.cos(a) * rx) * sx;
          const py = offY + (FIELD_H * 0.3 + Math.sin(a) * ry) * sy;
          ctx.fillStyle = `rgba(${mid[0] | 0},${mid[1] | 0},${mid[2] | 0},0.5)`;
          ctx.fillRect(px, py, 1.6, 1.6);
        }
      }
    };
    raf = requestAnimationFrame(tick);
    return () => {
      alive = false;
      cancelAnimationFrame(raf);
      window.removeEventListener("mousemove", onMouse);
      window.removeEventListener("click", onClick);
    };
  }, []);

  const persona = useHolo((s) => s.persona);
  const phase = useHolo((s) => s.phase);
  const zen = useHolo((s) => s.zen);
  const online = useHolo((s) => s.online);
  const lifeState = useHolo((s) => s.lifeState);
  const pcolor = persona === "zero_two" ? "#FFC2D4" : "#B8FFE8";
  const name = persona === "zero_two" ? "ZERO TWO" : "MOONLIGHT";

  return (
    <div style={{ position: "absolute", inset: 0, zIndex: 2, background: "#000" }}>
      <canvas
        ref={outRef}
        role="img"
        aria-label={`${name} rendered as a live waveform`}
        style={{ position: "absolute", inset: 0, width: "100%", height: "100%" }}
      />
      {/* P2 — life label under the field; offline demo is clearly labeled */}
      {!zen && (
        <div className="mono" style={{
          position: "absolute", bottom: 64, left: 0, right: 0, textAlign: "center",
          fontSize: 10, letterSpacing: "0.22em", pointerEvents: "none",
          color: lifeState === "ERROR" ? "var(--alert)" : lifeState === "OFFLINE" ? "var(--text-dim)" : "var(--text)",
        }}>
          {lifeState}{!online && lifeState !== "ERROR" ? " · DEMO" : ""}
        </div>
      )}
      {!zen && (
        <div style={{
          position: "absolute", bottom: 22, left: 0, right: 0, textAlign: "center",
          pointerEvents: "none",
        }}>
          {/* AUDIT §96/§98 — identity line standardized via ModeMeta */}
          <ModeMeta pcolor={pcolor} />
        </div>
      )}
    </div>
  );
}
