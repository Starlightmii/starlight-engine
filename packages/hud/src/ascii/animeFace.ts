/**
 * P33 — LIVE ANIME FACE PAINTER (diamond engine persona source).
 *
 * Not static ASCII art: a parametric vector anime girl drawn every frame onto
 * an offscreen canvas — bezier hair that sways, big eyes with iris + highlights
 * that track a drifting gaze, eyelids that blink, a mouth that speaks with the
 * live viseme value, head sway + breathing. The diamond sampler then turns
 * THIS into real-time ASCII, so the ASCII persona is a live render, not a map.
 *
 * Persona identity:
 *   moonlight — green hair, crescent-moon ornament, gentle brows (queen of peace)
 *   zero_two  — red hair, twin horns, swept bangs (love)
 *
 * P34 — EMOTION-REACTIVE: the full 6-axis emotion vector drives the whole
 * expression (energy→sway/hair, warmth→blush/smile, humor→^^ eyes,
 * confidence→head tilt/brows, curiosity→eye widen/sparkle, seriousness→furrow).
 */
import type { PersonaId, EmotionEvent } from "../store/holo";

export interface FaceState {
  persona: PersonaId;
  t: number;        // seconds
  blink: number;    // 0 open … 1 closed
  mouth: number;    // 0 closed … 1 wide open (live viseme)
  emotion: EmotionEvent; // full 6-axis vector → whole-face expression
  gazeX: number;    // -1..1
  gazeY: number;    // -1..1
  poke: number;     // 0..1 decaying poke impulse → surprise reaction (P35)
  present?: number; // P39: 0..1 — showing off a construction → leans toward it
}

interface Theme {
  hair: string;
  hairDark: string;
  line: string;
  skin: string;
  skinShade: string;
  iris: string;
  irisDeep: string;
  accent: string;
}

const THEMES: Record<PersonaId, Theme> = {
  moonlight: {
    hair: "#3fae72",
    hairDark: "#1d6b45",
    line: "#8ff0b6",
    skin: "#2a2f33",
    skinShade: "#1c2023",
    iris: "#6ee7a0",
    irisDeep: "#166b3f",
    accent: "#d9ffe8",
  },
  zero_two: {
    hair: "#c94f4f",
    hairDark: "#7c2727",
    line: "#ff9d9d",
    skin: "#2f2a2c",
    skinShade: "#221d1f",
    iris: "#f87171",
    irisDeep: "#8c1f1f",
    accent: "#ffe3e3",
  },
};

export const FACE_W = 480;
export const FACE_H = 560;

export function drawAnimeFace(ctx: CanvasRenderingContext2D, s: FaceState) {
  const th = THEMES[s.persona];
  const W = FACE_W, H = FACE_H;
  const cx = W / 2;

  // ── P34: the full 6-axis emotion vector drives the WHOLE expression ──────
  //   energy     → sway/breathing/hair amplitude + speed (she's animated)
  //   warmth     → blush + brow softness + smile curve
  //   humor      → eye squint (happy eyes) + grin width
  //   confidence → head tilt + brow angle (raised = sure of herself)
  //   curiosity  → eye widening + iris sparkle
  //   seriousness→ brow furrow + mouth tension (fights humor for the mouth)
  const e = s.emotion;
  const clamp01 = (v: number) => Math.max(0, Math.min(1, v));
  const energy = clamp01(e.energy);
  const warmth = clamp01(e.warmth);
  const humor = clamp01(e.humor);
  const confidence = clamp01(e.confidence);
  const curiosity = clamp01(e.curiosity);
  const seriousness = clamp01(e.seriousness);
  const joy = Math.max(0, warmth * 0.5 + humor * 0.7 - seriousness * 0.4); // smile driver
  const alert = Math.max(0, curiosity * 0.7 + energy * 0.4 - 0.15);        // eye-open driver
  const poke = Math.max(0, Math.min(1, s.poke));                            // P35 surprise impulse
  // P46: derived sadness — low warmth + low humor + high seriousness → sorrowful.
  // The 6-axis vector has no sad axis, so sadness is computed from the axes we have.
  const sad = Math.max(0, Math.min(1, (0.48 - warmth) * 1.2 + (0.5 - humor) * 0.7 + (seriousness - 0.45) * 0.5));

  ctx.clearRect(0, 0, W, H);

  // ── head sway + breathing (energy-driven) ────────────────────────────────
  const swayAmp = 0.014 + energy * 0.02;
  const sway = Math.sin(s.t * (0.45 + energy * 0.5)) * swayAmp + Math.sin(s.t * 1.7) * 0.006;
  const breathe = Math.sin(s.t * (0.9 + energy * 0.6)) * (2 + energy * 3);
  // confidence tilt — a slight assured tilt of the head
  const tilt = (confidence - 0.5) * 0.05;
  // P35: poke → quick startled head shake (fast damped oscillation)
  const shake = poke * Math.sin(s.t * 26) * 0.045;
  // P39: present → she turns to face her construction (a gentle yaw toward it)
  const present = Math.max(0, Math.min(1, s.present ?? 0));
  const presentYaw = Math.sin(Math.min(1, present) * Math.PI * 0.5) * 0.16; // east curve 0→~9°
  ctx.save();
  ctx.translate(cx, H * 0.52 + breathe);
  ctx.rotate(sway + tilt + shake);
  // present lean: shift the face toward the preview side (screen-right = +x)
  ctx.translate(present * 14, present * -6);
  ctx.rotate(presentYaw);
  ctx.translate(-cx, -(H * 0.52));

  const faceTop = 130;
  const chinY = 428;
  const faceW = 168; // half-width at cheeks

  // ── back hair (big silhouette, sways — energy-driven) ────────────────────
  const hs = Math.sin(s.t * (0.6 + energy * 0.7)) * (5 + energy * 7);
  ctx.fillStyle = th.hairDark;
  ctx.beginPath();
  ctx.moveTo(cx - faceW - 46, faceTop + 40);
  ctx.bezierCurveTo(cx - faceW - 78, 260, cx - faceW - 60 + hs, 420, cx - faceW - 30 + hs * 1.4, H);
  ctx.lineTo(cx + faceW + 30 + hs * 1.4, H);
  ctx.bezierCurveTo(cx + faceW + 60 + hs, 420, cx + faceW + 78, 260, cx + faceW + 46, faceTop + 40);
  ctx.bezierCurveTo(cx + faceW + 20, faceTop - 40, cx - faceW - 20, faceTop - 40, cx - faceW - 46, faceTop + 40);
  ctx.closePath();
  ctx.fill();

  // ── neck + shoulders ─────────────────────────────────────────────────────
  ctx.fillStyle = th.skinShade;
  ctx.fillRect(cx - 34, chinY - 10, 68, 60);
  ctx.beginPath();
  ctx.moveTo(cx - 150, H);
  ctx.bezierCurveTo(cx - 130, chinY + 60, cx - 60, chinY + 34, cx, chinY + 34);
  ctx.bezierCurveTo(cx + 60, chinY + 34, cx + 130, chinY + 60, cx + 150, H);
  ctx.closePath();
  ctx.fill();
  // collar accent
  ctx.strokeStyle = th.line;
  ctx.lineWidth = 3;
  ctx.globalAlpha = 0.5;
  ctx.beginPath();
  ctx.moveTo(cx - 96, H - 40);
  ctx.bezierCurveTo(cx - 40, chinY + 66, cx + 40, chinY + 66, cx + 96, H - 40);
  ctx.stroke();
  ctx.globalAlpha = 1;

  // ── face shape (soft anime oval, tapered chin) ───────────────────────────
  ctx.fillStyle = th.skin;
  ctx.beginPath();
  ctx.moveTo(cx, faceTop);
  ctx.bezierCurveTo(cx + faceW, faceTop - 6, cx + faceW + 8, 260, cx + faceW * 0.82, 330);
  ctx.bezierCurveTo(cx + faceW * 0.62, 386, cx + 60, chinY - 14, cx, chinY);
  ctx.bezierCurveTo(cx - 60, chinY - 14, cx - faceW * 0.62, 386, cx - faceW * 0.82, 330);
  ctx.bezierCurveTo(cx - faceW - 8, 260, cx - faceW, faceTop - 6, cx, faceTop);
  ctx.closePath();
  ctx.fill();
  // jaw shading
  ctx.strokeStyle = th.line;
  ctx.lineWidth = 2.5;
  ctx.globalAlpha = 0.55;
  ctx.stroke();
  ctx.globalAlpha = 1;

  // ── ears ─────────────────────────────────────────────────────────────────
  ctx.fillStyle = th.skin;
  for (const side of [-1, 1]) {
    ctx.beginPath();
    ctx.ellipse(cx + side * (faceW * 0.86), 300, 14, 24, side * 0.15, 0, Math.PI * 2);
    ctx.fill();
  }

  // ── eyes ─────────────────────────────────────────────────────────────────
  const eyeY = 296;
  const eyeDX = 82;
  const open = 1 - s.blink; // 1 open, 0 closed
  const eyeW = 62;
  // curiosity widens, humor squints into happy eyes, poke = startled widen
  const eyeH = (40 + alert * 14 - humor * 12 + poke * 18) * Math.max(0.06, open) * Math.max(0.45, 1 - sad * 0.4);
  const browLift = confidence * 7 + curiosity * 4 - sad * 3; // sadness drops the brows
  const furrow = seriousness * 7 + sad * 5; // brows angle inward + droop when sad

  for (const side of [-1, 1]) {
    const ex = cx + side * eyeDX;

    // brow — soft arc; lifts with confidence/curiosity, furrows with seriousness
    ctx.strokeStyle = th.hairDark;
    ctx.lineWidth = 6;
    ctx.lineCap = "round";
    ctx.beginPath();
    ctx.moveTo(ex - 34, 252 - browLift + side * 2 + (side < 0 ? furrow : 0));
    ctx.quadraticCurveTo(ex, 240 - browLift - 4, ex + 34, 250 - browLift - side * warmth * 4 + (side > 0 ? furrow : 0));
    ctx.stroke();

    if (humor > 0.62 && open > 0.4) {
      // happy squint — the classic anime ^^ eyes when she's amused
      ctx.strokeStyle = th.line;
      ctx.lineWidth = 5.5;
      ctx.beginPath();
      ctx.moveTo(ex - eyeW / 2, eyeY + 4);
      ctx.quadraticCurveTo(ex, eyeY - 14, ex + eyeW / 2, eyeY + 4);
      ctx.stroke();
      continue;
    }

    if (open < 0.12) {
      // closed: lash curve
      ctx.strokeStyle = th.line;
      ctx.lineWidth = 5;
      ctx.beginPath();
      ctx.moveTo(ex - eyeW / 2, eyeY + 6);
      ctx.quadraticCurveTo(ex, eyeY + 16, ex + eyeW / 2, eyeY + 6);
      ctx.stroke();
      continue;
    }

    // eye white (soft)
    ctx.fillStyle = "#39424a";
    ctx.beginPath();
    ctx.ellipse(ex, eyeY, eyeW / 2, eyeH / 2, 0, 0, Math.PI * 2);
    ctx.fill();

    // iris — radial gradient, tracks gaze
    const ix = ex + s.gazeX * 9;
    const iy = eyeY + s.gazeY * 5;
    const ir = 21;
    const grad = ctx.createRadialGradient(ix, iy - 4, 2, ix, iy, ir);
    grad.addColorStop(0, th.accent);
    grad.addColorStop(0.35, th.iris);
    grad.addColorStop(1, th.irisDeep);
    ctx.save();
    ctx.beginPath();
    ctx.ellipse(ex, eyeY, eyeW / 2 - 2, eyeH / 2 - 1, 0, 0, Math.PI * 2);
    ctx.clip();
    ctx.fillStyle = grad;
    ctx.beginPath();
    ctx.arc(ix, iy, ir, 0, Math.PI * 2);
    ctx.fill();
    // pupil
    ctx.fillStyle = "#05070a";
    ctx.beginPath();
    ctx.ellipse(ix, iy, 8.5, 10.5, 0, 0, Math.PI * 2);
    ctx.fill();
    // highlights — the anime sparkle (curiosity makes them brighter)
    ctx.fillStyle = "#ffffff";
    ctx.globalAlpha = 0.75 + curiosity * 0.25;
    ctx.beginPath();
    ctx.arc(ix - 7, iy - 8, 5.5 + curiosity * 2, 0, Math.PI * 2);
    ctx.fill();
    ctx.globalAlpha = 0.45 + curiosity * 0.3;
    ctx.beginPath();
    ctx.arc(ix + 8, iy + 7, 2.6 + curiosity * 1.2, 0, Math.PI * 2);
    ctx.fill();
    ctx.globalAlpha = 1;
    ctx.restore();

    // upper lash — thick, the defining anime line
    ctx.strokeStyle = th.line;
    ctx.lineWidth = 6.5;
    ctx.lineCap = "round";
    ctx.beginPath();
    ctx.moveTo(ex - eyeW / 2 - 4, eyeY - eyeH * 0.18);
    ctx.quadraticCurveTo(ex, eyeY - eyeH / 2 - 8, ex + eyeW / 2 + 6, eyeY - eyeH * 0.26);
    ctx.stroke();
    // outer lash flick
    ctx.lineWidth = 4;
    ctx.beginPath();
    ctx.moveTo(ex + side * (eyeW / 2 + 4), eyeY - eyeH * 0.24);
    ctx.lineTo(ex + side * (eyeW / 2 + 14), eyeY - eyeH * 0.42);
    ctx.stroke();
    // lower lash — faint
    ctx.lineWidth = 2.5;
    ctx.globalAlpha = 0.5;
    ctx.beginPath();
    ctx.moveTo(ex - eyeW / 2 + 8, eyeY + eyeH / 2);
    ctx.quadraticCurveTo(ex, eyeY + eyeH / 2 + 5, ex + eyeW / 2 - 8, eyeY + eyeH / 2);
    ctx.stroke();
    ctx.globalAlpha = 1;
  }

  // ── nose — tiny hint ─────────────────────────────────────────────────────
  ctx.strokeStyle = th.line;
  ctx.lineWidth = 2.5;
  ctx.globalAlpha = 0.6;
  ctx.beginPath();
  ctx.moveTo(cx + 3, 348);
  ctx.lineTo(cx + 8, 358);
  ctx.stroke();
  ctx.globalAlpha = 1;

  // ── mouth — live viseme + joy-driven smile ───────────────────────────────
  const my = 388;
  const m = Math.max(0, Math.min(1, s.mouth));
  ctx.lineCap = "round";
  if (m < 0.18) {
    if (poke > 0.45) {
      // P35: startled little "o" mouth
      ctx.fillStyle = "#0a0508";
      ctx.beginPath();
      ctx.ellipse(cx, my + 4, 9 + poke * 5, 11 + poke * 6, 0, 0, Math.PI * 2);
      ctx.fill();
      ctx.strokeStyle = th.line;
      ctx.lineWidth = 3;
      ctx.stroke();
    } else {
      // resting mouth — smile depth from joy, droops into a frown when sad (P46)
      const smile = 6 + joy * 12 - sad * 20;
      const mw = 24 + joy * 10 - sad * 4;
      ctx.strokeStyle = th.line;
      ctx.lineWidth = 4;
      ctx.beginPath();
      ctx.moveTo(cx - mw, my);
      ctx.quadraticCurveTo(cx, my + smile, cx + mw, my);
      ctx.stroke();
    }
  } else {
    // open mouth — ellipse grows with viseme
    const mw = 20 + m * 16;
    const mh = 6 + m * 22;
    ctx.fillStyle = "#0a0508";
    ctx.beginPath();
    ctx.ellipse(cx, my + mh * 0.3, mw, mh, 0, 0, Math.PI * 2);
    ctx.fill();
    ctx.strokeStyle = th.line;
    ctx.lineWidth = 3;
    ctx.stroke();
    // tongue hint when wide open
    if (m > 0.5) {
      ctx.fillStyle = th.hairDark;
      ctx.beginPath();
      ctx.ellipse(cx, my + mh * 0.72, mw * 0.55, mh * 0.4, 0, 0, Math.PI);
      ctx.fill();
    }
  }

  // ── blush — warmth-driven, poke spikes it ────────────────────────────────
  const blush = 0.12 + warmth * 0.34 + poke * 0.3;
  ctx.fillStyle = th.iris;
  ctx.globalAlpha = blush;
  for (const side of [-1, 1]) {
    ctx.beginPath();
    ctx.ellipse(cx + side * 118, 352, 26, 12, side * 0.12, 0, Math.PI * 2);
    ctx.fill();
  }
  ctx.globalAlpha = 1;

  // ── bangs (front hair) ───────────────────────────────────────────────────
  const bs = Math.sin(s.t * (0.7 + energy * 0.6) + 1) * (3 + energy * 3);
  ctx.fillStyle = th.hair;
  if (s.persona === "zero_two") {
    // swept side bangs
    ctx.beginPath();
    ctx.moveTo(cx - faceW - 14, 250);
    ctx.bezierCurveTo(cx - faceW - 20, faceTop - 20, cx + faceW + 20, faceTop - 30, cx + faceW + 16, 240);
    ctx.lineTo(cx + faceW * 0.72, 268);
    ctx.quadraticCurveTo(cx + 60 + bs, 210, cx + 20, 262);
    ctx.quadraticCurveTo(cx - 10 + bs, 200, cx - 60, 268);
    ctx.quadraticCurveTo(cx - 100, 210, cx - faceW * 0.78, 286);
    ctx.closePath();
    ctx.fill();
  } else {
    // center-parted soft bangs
    ctx.beginPath();
    ctx.moveTo(cx - faceW - 12, 262);
    ctx.bezierCurveTo(cx - faceW - 18, faceTop - 24, cx + faceW + 18, faceTop - 24, cx + faceW + 12, 262);
    ctx.lineTo(cx + faceW * 0.8, 258);
    ctx.quadraticCurveTo(cx + 70, 216 + bs, cx + 34, 272);
    ctx.quadraticCurveTo(cx + 12, 230, cx, 244);
    ctx.quadraticCurveTo(cx - 12, 230, cx - 34, 272);
    ctx.quadraticCurveTo(cx - 70, 216 - bs, cx - faceW * 0.8, 258);
    ctx.closePath();
    ctx.fill();
  }
  // hair shine
  ctx.strokeStyle = th.line;
  ctx.lineWidth = 3;
  ctx.globalAlpha = 0.4;
  ctx.beginPath();
  ctx.moveTo(cx - faceW * 0.6, faceTop + 26);
  ctx.quadraticCurveTo(cx, faceTop + 2, cx + faceW * 0.6, faceTop + 26);
  ctx.stroke();
  ctx.globalAlpha = 1;

  // ── side locks framing the face ──────────────────────────────────────────
  ctx.fillStyle = th.hair;
  for (const side of [-1, 1]) {
    const lx = cx + side * (faceW + 6);
    ctx.beginPath();
    ctx.moveTo(lx, 220);
    ctx.bezierCurveTo(lx + side * 26, 320, lx + side * (18 + bs * side), 430, lx + side * 8, 500);
    ctx.lineTo(lx - side * 26, 500);
    ctx.bezierCurveTo(lx - side * 18, 400, lx - side * 12, 300, lx - side * 16, 236);
    ctx.closePath();
    ctx.fill();
  }

  // ── persona ornaments ────────────────────────────────────────────────────
  if (s.persona === "zero_two") {
    // twin horns
    ctx.strokeStyle = th.accent;
    ctx.lineWidth = 13;
    ctx.lineCap = "round";
    for (const side of [-1, 1]) {
      ctx.beginPath();
      ctx.moveTo(cx + side * 96, faceTop + 34);
      ctx.bezierCurveTo(
        cx + side * 150, faceTop - 10,
        cx + side * 160, faceTop - 58,
        cx + side * 128, faceTop - 86
      );
      ctx.stroke();
    }
    ctx.lineWidth = 5;
    ctx.strokeStyle = th.hairDark;
    for (const side of [-1, 1]) {
      ctx.beginPath();
      ctx.moveTo(cx + side * 96, faceTop + 34);
      ctx.bezierCurveTo(
        cx + side * 150, faceTop - 10,
        cx + side * 160, faceTop - 58,
        cx + side * 128, faceTop - 86
      );
      ctx.stroke();
    }
  } else {
    // crescent moon ornament in the hair
    const mx = cx + 108, myy = faceTop + 6;
    ctx.fillStyle = th.accent;
    ctx.beginPath();
    ctx.arc(mx, myy, 22, 0, Math.PI * 2);
    ctx.fill();
    ctx.fillStyle = th.hair;
    ctx.beginPath();
    ctx.arc(mx - 10, myy - 4, 19, 0, Math.PI * 2);
    ctx.fill();
    // tiny star
    ctx.fillStyle = th.accent;
    ctx.globalAlpha = 0.8;
    ctx.beginPath();
    ctx.arc(mx - 34, myy - 26, 3.4, 0, Math.PI * 2);
    ctx.fill();
    ctx.globalAlpha = 1;
  }

  ctx.restore();
}
