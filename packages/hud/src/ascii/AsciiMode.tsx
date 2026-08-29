/**
 * P33 — DIAMOND ASCII ENGINE.
 *
 * One real-time ASCII generator (src/ascii/diamond.ts) renders EVERYTHING:
 *
 *   • CIRCLE style  — rasterizes the live WebGL hologram (core, rings, glyphs,
 *                     projected objects) into edge-aware ASCII. The original.
 *   • PERSONA style — paints the live parametric anime girl (src/ascii/
 *                     animeFace.ts) onto an offscreen canvas every frame, then
 *                     diamond-samples THAT into ASCII. She blinks, her eyes
 *                     track, her mouth speaks with the live viseme, her hair
 *                     sways — a real live render, not static ASCII art.
 *                     P37: she SPEAKS in ASCII — a typewriter speech bubble
 *                     beside her + floating emotion emotes (♪ ♥ ☆ ? !) that
 *                     rise from her head, picked from her live emotion vector.
 *
 * Both styles share the Sobel-edge + 70-char-ramp pipeline, so outlines stay
 * crisp and shading stays smooth. Persona-tinted per character.
 */
import { useEffect, useRef, useState } from "react";
import { useHolo, type PersonaId } from "../store/holo";
import ModeMeta from "../hud/ModeMeta";
import { DiamondSampler, paintCells, computeAsciiGrid } from "./diamond";
import { drawAnimeFace, FACE_W, FACE_H } from "./animeFace";
import FieldAscii from "./FieldAscii";

const PERSONA_ASCII: Record<PersonaId, { rgb: [number, number, number]; name: string }> = {
  moonlight: { rgb: [110, 231, 160], name: "MOONLIGHT" },
  zero_two: { rgb: [248, 113, 113], name: "ZERO TWO" },
};

// ─── P57: dotted orbital rings for PERSONA ascii mode ───────────────────────
// The 3D scene has glowing dotted rings, but PERSONA ascii drew only the face
// — the rings vanished on low-power machines. This paints the same orbital
// system as a true 3D halo: dots on the far side of each tilted ellipse render
// BEHIND her face, near-side dots render IN FRONT, so she sits inside them.
type AsciiRingDot = { x: number; y: number; depth: number; size: number; alpha: number };
// P67 parity with the 3D rings (P66): each persona gets her own halo
// CHARACTER, not just her own color. moonlight keeps calm balanced orbits;
// zero_two gets bolder tilts, a denser inner ring, faster comets, and
// reversed spin directions — her halo feels as daring as she is.
type AsciiRingDef = { r: number; tilt: number; rot: number; dots: number; speed: number; comet: number };
const ASCII_RINGS: Record<PersonaId, AsciiRingDef[]> = {
  moonlight: [
    { r: 1.32, tilt: 0.40, rot: -0.55, dots: 26, speed: 0.24, comet: 0.55 },
    { r: 1.72, tilt: 0.56, rot: 0.42, dots: 34, speed: -0.17, comet: 0.42 },
    { r: 2.12, tilt: 0.34, rot: 0.95, dots: 42, speed: 0.12, comet: 0.34 },
  ],
  zero_two: [
    { r: 1.28, tilt: 0.52, rot: 0.85, dots: 30, speed: -0.30, comet: 0.78 },
    { r: 1.70, tilt: 0.38, rot: -0.42, dots: 36, speed: 0.22, comet: 0.60 },
    { r: 2.14, tilt: 0.46, rot: 0.25, dots: 40, speed: -0.15, comet: 0.48 },
  ],
};
const PHASE_SPIN: Record<string, number> = { IDLE: 1, LISTENING: 2.6, THINKING: 5.2, SPEAKING: 3.4 };

function computeAsciiRingDots(
  cx: number, cy: number, halfW: number, t: number,
  phase: string, mouth: number, warmth: number, wakeFlash: number,
  energy = 0.3, curiosity = 0.4, moment = 0, persona: PersonaId = "moonlight",
): { back: AsciiRingDot[]; front: AsciiRingDot[] } {
  const back: AsciiRingDot[] = [];
  const front: AsciiRingDot[] = [];
  // P62 parity with the 3D rings (P61): energy lifts the spin, curiosity
  // races the comet arc — the ascii halo tracks the same emotional axes.
  // P63: moment (emotional-moment flare) gently brightens + swells the halo.
  const spinMul = (PHASE_SPIN[phase] ?? 1) * (1 + energy * 0.5);
  const audio = 1 + mouth * 0.9 + energy * 0.55 + moment * 0.5; // voice + liveliness + moment swell
  const glow = 0.55 + warmth * 0.45 + energy * 0.3 + moment * 0.7; // warmth + energy + moment brighten
  const flash = 1 + wakeFlash * 1.6;       // wake flare
  const cometMul = 1 + curiosity * 1.4;    // a curious mind's spark races the orbit
  for (const ring of ASCII_RINGS[persona]) {
    const a = halfW * ring.r;              // semi-major
    const b = a * ring.tilt;               // semi-minor (tilt foreshortens it)
    const rot = ring.rot;
    const cosR = Math.cos(rot), sinR = Math.sin(rot);
    const spin = t * ring.speed * spinMul;
    const cometAng = t * ring.comet * spinMul * cometMul; // traveling bright arc
    for (let i = 0; i < ring.dots; i++) {
      const th = (i / ring.dots) * Math.PI * 2 + spin;
      const depth = Math.sin(th);          // <0 behind, >0 in front
      // ellipse point, then rotate by rot
      const ex = a * Math.cos(th);
      const ey = b * Math.sin(th);
      const x = cx + ex * cosR - ey * sinR;
      const y = cy + ex * sinR + ey * cosR;
      // per-dot twinkle (stable seed)
      const seed = i * 137.508 + ring.r * 91;
      const tw = 0.6 + 0.4 * Math.sin(t * 2.1 + seed);
      // comet proximity boost — dots near the traveling arc flare up
      let dAng = Math.abs(((th - cometAng) % (Math.PI * 2) + Math.PI * 3) % (Math.PI * 2) - Math.PI);
      const cometBoost = Math.max(0, 1 - dAng / 0.9);
      const size = (1.4 + tw * 1.1) * audio * (1 + cometBoost * 1.5) * (0.8 + ring.r * 0.12);
      const alpha = Math.min(1, (0.30 + tw * 0.30) * glow * flash * (1 + cometBoost * 1.2));
      const dot = { x, y, depth, size, alpha };
      (depth < 0 ? back : front).push(dot);
    }
  }
  return { back, front };
}

function paintAsciiRingDots(ctx: CanvasRenderingContext2D, dots: AsciiRingDot[], rgb: [number, number, number], dim: number) {
  for (const d of dots) {
    const a = d.alpha * dim;
    if (a <= 0.02) continue;
    ctx.beginPath();
    ctx.arc(d.x, d.y, d.size, 0, Math.PI * 2);
    ctx.fillStyle = `rgba(${rgb[0]},${rgb[1]},${rgb[2]},${a.toFixed(3)})`;
    ctx.fill();
    // soft glow halo on the brighter dots
    if (a > 0.4) {
      ctx.beginPath();
      ctx.arc(d.x, d.y, d.size * 2.4, 0, Math.PI * 2);
      ctx.fillStyle = `rgba(${rgb[0]},${rgb[1]},${rgb[2]},${(a * 0.16).toFixed(3)})`;
      ctx.fill();
    }
  }
}

export default function AsciiMode() {
  const persona = useHolo((s) => s.persona);
  const phase = useHolo((s) => s.phase);
  const transcript = useHolo((s) => s.transcript);
  const partial = useHolo((s) => s.partial);
  const online = useHolo((s) => s.online);
  const asciiStyle = useHolo((s) => s.asciiStyle);
  const projected = useHolo((s) => s.projected);

  const outRef = useRef<HTMLCanvasElement>(null);
  const [glOk, setGlOk] = useState<boolean | null>(null); // null = probing

  // ─── the diamond engine ──────────────────────────────────────────────────
  useEffect(() => {
    const out = outRef.current;
    if (!out) return;
    const ctx = out.getContext("2d");
    if (!ctx) return;

    const sampler = new DiamondSampler();
    if (!sampler.ok) return;

    // offscreen canvas for the persona face painter
    const faceCanvas = document.createElement("canvas");
    faceCanvas.width = FACE_W;
    faceCanvas.height = FACE_H;
    const faceCtx = faceCanvas.getContext("2d");

    let raf = 0;
    let last = 0;
    let alive = true;
    const FPS = 16;
    const CELL_W = 7;
    const CELL_H = 13;

    // blink + gaze state (driven inside the loop, no react churn)
    let blinkT = 0;      // time of next blink
    let blinkUntil = -1; // blink active until this time
    let gazeX = 0, gazeY = 0, gazeTX = 0, gazeTY = 0, gazeNext = 0;
    // P34: smoothed emotion — she eases INTO a feeling, never snaps
    const emo = { energy: 0.3, warmth: 0.6, humor: 0.2, confidence: 0.5, curiosity: 0.4, seriousness: 0.3 };
    // P35: interactive presence — she watches your cursor and reacts to pokes
    let mouseX = -1, mouseY = -1, mouseTs = 0;
    let poke = 0; // decaying surprise impulse
    // P39: she turns toward / leans into her construction while it's live
    let present = 0; // eases to 1 when st.projected is set
    // P53: she notices when you look at her creation
    let noticeCd = 0;    // cooldown between delight spikes
    let noticedAt = -10; // when she last caught you looking
    // P54: she notices when you come back after being away
    let awaySince = -1;   // when the cursor went stale (-1 = never fresh yet)
    let returnedAt = -10; // when she last welcomed you back
    // P57: orbital ring halo state — wake flare + reduced-motion
    let lastShock = 0;
    let wakeFlashT = -10;
    // P63: emotional-moment flare state (notice creation/return, share object)
    let lastMoment = 0;
    let momentT = -10;
    // P103: calmMode (user toggle) OR the OS media query
    const reducedMotion = useHolo.getState().calmMode ||
      window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    // P37: ASCII speech bubble — her words, drawn as real ASCII beside her
    let bubbleText = "";   // what the bubble currently targets
    let bubbleShown = 0;   // typewriter position
    let bubbleHold = 0;    // keep bubble visible this long after speech ends
    // P37: floating emotion emotes (♪ ♥ ! ? …) rising from around her head
    const emotes: { x: number; y: number; vy: number; glyph: string; a: number }[] = [];
    let emoteNext = 0;
    const onMouse = (e: MouseEvent) => { mouseX = e.clientX; mouseY = e.clientY; mouseTs = performance.now(); };
    const onClick = (e: MouseEvent) => {
      // poke only counts if it lands on her face region (center ~60% of screen)
      const vw = window.innerWidth, vh = window.innerHeight;
      if (Math.abs(e.clientX - vw / 2) < vw * 0.3 && Math.abs(e.clientY - vh / 2) < vh * 0.42) {
        poke = 1;
      }
    };
    window.addEventListener("mousemove", onMouse);
    window.addEventListener("click", onClick);

    const tick = (now: number) => {
      if (!alive) return;
      raf = requestAnimationFrame(tick);
      if (now - last < 1000 / FPS) return;
      last = now;

      const vw = window.innerWidth;
      const vh = window.innerHeight;
      if (out.width !== vw || out.height !== vh) {
        out.width = vw;
        out.height = vh;
      }

      const st = useHolo.getState();
      const t = now / 1000;

      // ── PERSONA style: paint the live anime face → diamond-sample it ────
      if (st.asciiStyle === "persona") {
        if (glOk !== true) setGlOk(true);
        if (!faceCtx) return;

        // blink scheduling
        if (t > blinkT) {
          blinkUntil = t + 0.13;
          blinkT = t + 2.4 + Math.random() * 3.2;
        }
        const blinkPhase = t < blinkUntil ? 1 : 0;

        poke = Math.max(0, poke - 0.02); // ~0.8s surprise decay
        // P39: ease present toward 1 while a projection lives, else back to 0
        present += ((st.projected ? 1 : 0) - present) * 0.06;

        // P35: gaze follows your cursor while it moves; drifts when you're idle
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
        if (mouseFresh) {
          gazeTX = mTX;
          gazeTY = mTY;
        } else if (t > gazeNext) {
          gazeTX = (Math.random() - 0.5) * 1.4;
          gazeTY = (Math.random() - 0.5) * 0.8;
          gazeNext = t + 1.6 + Math.random() * 2.4;
        }
        // P51: while she presents, her eyes turn toward her creation — the
        // preview sits screen-right and slightly up, so her gaze eases there
        // (blends over mouse/drift as the lean commits, releases as it fades).
        // P52: joint attention — if you're watching (cursor fresh), she
        // alternates: object → your cursor → object, checking you see it.
        if (present > 0.25) {
          const look = Math.min(1, (present - 0.25) / 0.5);
          let pinX = 0.85, pinY = -0.3;
          if (mouseFresh && (t % 2.6) > 1.4) { pinX = mTX; pinY = mTY; } // glance at you
          gazeTX = gazeTX * (1 - look) + pinX * look;
          gazeTY = gazeTY * (1 - look) + pinY * look;
        }
        // P53: she notices when you look at her creation — hover the preview
        // while she presents and she delights: warmth spike + hearts over the
        // object + her eyes flick to you to read your reaction.
        noticeCd = Math.max(0, noticeCd - 1 / FPS);
        if (st.projected && present > 0.5 && mouseFresh && noticeCd <= 0) {
          const pcols = Math.min(46, Math.floor((vw * 0.24) / CELL_W));
          const prows = Math.min(34, Math.floor((vh * 0.3) / CELL_H));
          const ox = vw - pcols * CELL_W - 40, oy = vh * 0.16;
          if (mouseX >= ox - 20 && mouseX <= ox + pcols * CELL_W + 20 &&
              mouseY >= oy - 20 && mouseY <= oy + prows * CELL_H + 20) {
            st.noticeCreation();
            noticeCd = 4;
            noticedAt = t;
            for (let i = 0; i < 5; i++) {
              emotes.push({
                x: ox + Math.random() * pcols * CELL_W,
                y: oy + Math.random() * prows * CELL_H * 0.5,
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

        // ease each emotion axis toward the live store value (~1.5s settle)
        const target = st.emotion;
        const k = 0.045;
        emo.energy += (target.energy - emo.energy) * k;
        emo.warmth += (target.warmth - emo.warmth) * k;
        emo.humor += (target.humor - emo.humor) * k;
        emo.confidence += (target.confidence - emo.confidence) * k;
        emo.curiosity += (target.curiosity - emo.curiosity) * k;
        emo.seriousness += (target.seriousness - emo.seriousness) * k;

        drawAnimeFace(faceCtx, {
          persona: st.persona,
          t,
          blink: blinkPhase,
          mouth: st.mouth,
          emotion: emo,
          gazeX,
          gazeY,
          poke,
          present,
        });

        // fit the face into the viewport (centered, ~86% height)
        const scale = Math.min((vw * 0.72) / FACE_W, (vh * 0.86) / FACE_H);
        const cols = Math.max(20, Math.floor((FACE_W * scale) / CELL_W));
        const rows = Math.max(20, Math.floor((FACE_H * scale) / CELL_H));
        const cells = sampler.sample(faceCanvas, cols, rows, { floor: 0.05, edgeBoost: 0.34, gamma: 0.8 });

        ctx.fillStyle = "#05070A";
        ctx.fillRect(0, 0, vw, vh);

        // P57: dotted orbital halo — far-side dots behind her, near-side in
        // front, so she sits INSIDE the rings like the 3D scene does.
        if (st.shockwave !== lastShock) { lastShock = st.shockwave; wakeFlashT = t; }
        const wakeFlash = Math.max(0, 1 - (t - wakeFlashT) / 1.2);
        // P63: emotional-moment flare — same ease-out envelope as the 3D rings
        if (st.momentFlare !== lastMoment) { lastMoment = st.momentFlare; momentT = t; }
        const momentEnv = Math.max(0, 1 - (t - momentT) / 1.2);
        const moment = Math.pow(momentEnv, 1.6);
        const ringHalfW = Math.min((FACE_W * scale) / 2, vw * 0.21);
        const ringCx = vw / 2;
        const ringCy = vh / 2 - 10;
        const ringT = reducedMotion ? t * 0.12 : t;
        const { back: backDots, front: frontDots } = computeAsciiRingDots(
          ringCx, ringCy, ringHalfW, ringT, st.phase, st.mouth, emo.warmth, wakeFlash,
          emo.energy, emo.curiosity, moment, st.persona,
        );
        const rgb = PERSONA_ASCII[st.persona].rgb;
        paintAsciiRingDots(ctx, backDots, rgb, 0.55); // dimmer — they're behind her

        if (cells) {
          const offX = (vw - cols * CELL_W) / 2;
          const offY = (vh - rows * CELL_H) / 2 - 10;
          // P50: TRUE-COLOR PERSONA — keep the face's real palette (green/red hair,
          // dark skin, bright iris) instead of flattening to one tint, so the ASCII
          // persona reads as a dimensional anime girl, not a flat person-colored glyph
          paintCells(ctx, cells, cols, rows, CELL_W, CELL_H, offX, offY, PERSONA_ASCII[st.persona].rgb, 0.16);
        }

        paintAsciiRingDots(ctx, frontDots, rgb, 1.0); // near-side dots pass in front

        // P35: she PRESENTS her construction — live ASCII preview of the
        // projected object beside her, sampled from the same WebGL scene
        if (st.projected) {
          const src = document.querySelector<HTMLCanvasElement>("[data-holo-scene] canvas");
          if (src && src.width > 0) {
            const pcols = Math.min(46, Math.floor((vw * 0.24) / CELL_W));
            const prows = Math.min(34, Math.floor((vh * 0.3) / CELL_H));
            const pcells = sampler.sample(src, pcols, prows, { floor: 0.06, edgeBoost: 0.4, gamma: 0.85 });
            if (pcells) {
              const px = vw - pcols * CELL_W - 40;
              const py = vh * 0.16;
              paintCells(ctx, pcells, pcols, prows, CELL_W, CELL_H, px, py, PERSONA_ASCII[st.persona].rgb, 0.55);
              ctx.font = "11px \"JetBrains Mono\", monospace";
              ctx.fillStyle = `rgba(${PERSONA_ASCII[st.persona].rgb.join(",")},0.9)`;
              ctx.textAlign = "right";
              ctx.fillText(`◈ ${st.projected.id.toUpperCase()}`, vw - 40, py - 8);
              ctx.textAlign = "left";
            }
          }
        }

        // P37: ASCII SPEECH BUBBLE — her words appear beside her as she speaks,
        // typewriter-style, in a hand-drawn ASCII box with a tail toward her
        const speech = st.partial || st.transcript || "";
        if (st.speaking && speech) {
          if (speech !== bubbleText) { bubbleText = speech; bubbleShown = 0; }
          bubbleShown = Math.min(bubbleText.length, bubbleShown + 1.4); // ~20ch/s
          bubbleHold = t + 1.6;
        }
        if (bubbleText && (st.speaking || t < bubbleHold)) {
          const shown = bubbleText.slice(0, Math.floor(bubbleShown));
          if (shown) {
            // wrap to max width
            const maxW = Math.min(34, Math.floor((vw * 0.3) / 7));
            const words = shown.split(" ");
            const lines: string[] = [];
            let cur = "";
            for (const w of words) {
              if ((cur + " " + w).trim().length > maxW && cur) { lines.push(cur); cur = w; }
              else cur = (cur ? cur + " " : "") + w;
            }
            if (cur) lines.push(cur);
            const bw = Math.max(...lines.map((l) => l.length));
            const bwPx = (bw + 2) * CELL_W;
            const bhPx = (lines.length + 2) * CELL_H;
            const bx = vw * 0.5 + (FACE_W * scale) / 2 + 18; // right of her face
            const by = vh * 0.5 - bhPx - 30;
            const rgb = PERSONA_ASCII[st.persona].rgb;
            ctx.font = `${CELL_H - 2}px "JetBrains Mono", monospace`;
            ctx.textBaseline = "top";
            // box — rounded ASCII frame
            ctx.fillStyle = `rgba(${rgb.join(",")},0.85)`;
            ctx.fillText("╭" + "─".repeat(bw + 2) + "╮", bx, by);
            ctx.fillText("│" + " ".repeat(bw + 2) + "│", bx, by + CELL_H);
            lines.forEach((l, i) => {
              ctx.fillText("│ " + l.padEnd(bw) + " │", bx, by + (i + 1) * CELL_H);
            });
            ctx.fillText("│" + " ".repeat(bw + 2) + "│", bx, by + (lines.length + 1) * CELL_H);
            ctx.fillText("╰" + "─".repeat(bw + 2) + "╯", bx, by + (lines.length + 2) * CELL_H);
            // tail pointing at her
            ctx.fillText("╰╯", bx - CELL_W * 2, by + bhPx - CELL_H);
            ctx.textBaseline = "alphabetic";
          }
        } else if (!st.speaking && t > bubbleHold) {
          bubbleText = ""; bubbleShown = 0;
        }

        // P37: floating EMOTION EMOTES — little glyphs rise from around her
        // head, picked from what she's feeling right now (♪ ♥ ☆ ? ! …)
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
              x: vw / 2 + side * (FACE_W * scale) * (0.28 + Math.random() * 0.2),
              y: vh * 0.5 - (FACE_H * scale) * (0.3 + Math.random() * 0.15),
              vy: -(14 + Math.random() * 18),
              glyph: picks[Math.floor(Math.random() * picks.length)],
              a: 1,
            });
            emoteNext = t + 0.5 + Math.random() * 1.1;
          } else {
            emoteNext = t + 0.8;
          }
        }
        const dt = 1 / FPS;
        for (let i = emotes.length - 1; i >= 0; i--) {
          const em = emotes[i];
          em.y += em.vy * dt;
          em.a -= 0.012;
          if (em.a <= 0) { emotes.splice(i, 1); continue; }
          ctx.font = `16px "JetBrains Mono", monospace`;
          ctx.fillStyle = `rgba(${PERSONA_ASCII[st.persona].rgb.join(",")},${em.a.toFixed(2)})`;
          ctx.fillText(em.glyph, em.x, em.y);
        }
        return;
      }

      // ── CIRCLE style: rasterize the live 3D scene (the original engine) ──
      const src = document.querySelector<HTMLCanvasElement>("[data-holo-scene] canvas");
      if (!src || src.width === 0) {
        if (glOk !== false) setGlOk(false);
        return;
      }
      if (glOk !== true) setGlOk(true);

      // P70: uniform cap — both axes scale by the same k so the grid's aspect
      // always matches the screen (independent caps squashed circles into
      // ovals on wide monitors)
      const { cols, rows } = computeAsciiGrid(vw, vh, CELL_W, CELL_H, 190, 96);
      // P59: peak:true — max-pool downscale so the small bright dotted-ring
      // dots survive rasterization (a plain drawImage average crushed them
      // below the luminance floor and the rings vanished in CIRCLE mode)
      const cells = sampler.sample(src, cols, rows, { floor: 0.055, edgeBoost: 0.38, gamma: 0.85, peak: true });

      ctx.fillStyle = "#05070A";
      ctx.fillRect(0, 0, vw, vh);
      if (cells) {
        paintCells(ctx, cells, cols, rows, CELL_W, CELL_H, 0, 0, PERSONA_ASCII[st.persona].rgb, 0.45);
      }
    };
    raf = requestAnimationFrame(tick);
    return () => {
      alive = false;
      cancelAnimationFrame(raf);
      window.removeEventListener("mousemove", onMouse);
      window.removeEventListener("click", onClick);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const pcolor = persona === "zero_two" ? "var(--zero-two)" : "var(--moonlight)";
  const name = PERSONA_ASCII[persona].name;

  // P1 — the persona ASCII style IS the Living Intelligence Field now.
  // The legacy anime-face painter is retired (graveyard below, unused). The
  // circle style still rasterizes the 3D scene.
  if (asciiStyle === "persona") {
    return <FieldAscii />;
  }

  return (
    <div style={{ position: "absolute", inset: 0, zIndex: 2 }}>
      {/* live diamond ASCII render */}
      <canvas
        ref={outRef}
        role="img"
        aria-label={`${persona === "zero_two" ? "Zero Two" : "Moonlight"} rendered in ASCII, ${asciiStyle} style`}
        style={{ position: "absolute", inset: 0, width: "100%", height: "100%" }}
      />

      {/* projection tag — Jarvis-style label while an object is live */}
      {projected && (
        <div className="mono" style={{
          position: "absolute", top: 24, left: 0, right: 0, textAlign: "center",
          fontSize: 13, color: pcolor, letterSpacing: "0.02em",
          pointerEvents: "none",
        }}>
          ◈ CONSTRUCTING · {projected.id.toUpperCase()} ◈
        </div>
      )}

      {/* footer — who she is + what she's saying.
          AUDIT §96/§98 — identity line standardized via ModeMeta. */}
      <div style={{ position: "absolute", bottom: 26, left: 0, right: 0, display: "flex", flexDirection: "column", alignItems: "center", gap: 6, pointerEvents: "none" }}>
        <ModeMeta pcolor={pcolor} />
        <div className="mono" style={{ fontSize: 12, color: "var(--text)", maxWidth: 520, textAlign: "center" }}>
          {partial ? `▸ ${partial}` : transcript || "…"}
        </div>
      </div>
    </div>
  );
}
