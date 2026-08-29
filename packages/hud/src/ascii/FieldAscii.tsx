/**
 * P1 — FIELD ASCII MODE.
 *
 * The ASCII persona is no longer a face. It is the Living Intelligence Field
 * (src/field.ts) painted every frame onto an offscreen canvas, then run through
 * the diamond sampler (Sobel edges + 70-char ramp + peak-pool) so the field
 * reads as crisp real-time ASCII — the SAME field that drives the wave mode
 * and informs the 3D scene. One source of truth, many renderers.
 *
 * Speech returns as a typewriter bubble; emotion returns as rising emotes;
 * both are painted onto the source canvas BEFORE sampling so they survive the
 * ASCII transform as real glyphs.
 */
import { useEffect, useRef } from "react";
import { useHolo } from "../store/holo";
import { DiamondSampler, paintCells, computeAsciiGrid } from "./diamond";
import { FieldEngine } from "../field";
import ModeMeta from "../hud/ModeMeta";

const PERSONA_RGB: Record<string, [number, number, number]> = {
  moonlight: [110, 231, 160],
  zero_two: [248, 130, 150],
};

export default function FieldAscii() {
  const persona = useHolo((s) => s.persona);
  const outRef = useRef<HTMLCanvasElement>(null);

  useEffect(() => {
    const out = outRef.current;
    if (!out) return;
    const ctx = out.getContext("2d");
    if (!ctx) return;

    const sampler = new DiamondSampler();
    if (!sampler.ok) return;

    // offscreen field canvas (the source we sample)
    const fieldCanvas = document.createElement("canvas");
    const fieldCtx = fieldCanvas.getContext("2d");
    if (!fieldCtx) return;

    const engine = new FieldEngine(1200);

    let raf = 0;
    let last = 0;
    let prevT = 0;
    let alive = true;
    const FPS = 18;
    const CELL_W = 7;
    const CELL_H = 13;

    // speech bubble typewriter state
    let bubbleShown = 0;
    let bubbleHold = 0;
    // rising emotes
    const emotes: { x: number; y: number; vy: number; glyph: string; a: number }[] = [];
    let emoteNext = 0;

    const tick = (now: number) => {
      if (!alive) return;
      raf = requestAnimationFrame(tick);
      if (now - last < 1000 / FPS) return;
      last = now;

      const vw = window.innerWidth;
      const vh = window.innerHeight;
      if (out.width !== vw || out.height !== vh) { out.width = vw; out.height = vh; }
      if (fieldCanvas.width !== vw || fieldCanvas.height !== vh) {
        fieldCanvas.width = vw; fieldCanvas.height = vh;
        engine.resize(vw, vh);
      }

      const st = useHolo.getState();
      const t = now / 1000;
      const dt = prevT ? Math.max(0.001, t - prevT) : 1 / FPS;
      prevT = t;

      // ── P2: drive the field's LIFE UNIFORMS from the living state machine ──
      // rate = ASR partial rate (LISTENING) or LLM token rate (THINKING),
      // measured over the last ~1.5s window from the event ticker.
      const life = st.lifeState;
      const nowMs = performance.now();
      let rate = 0;
      if (life === "LISTENING") {
        rate = st.events.filter((e) => e.raw.toLowerCase().includes("asrpartial") && nowMs - e.ts * 1000 < 1500).length;
      } else if (life === "THINKING") {
        rate = st.events.filter((e) => e.raw.toLowerCase().includes("llmtoken") && nowMs - e.ts * 1000 < 1500).length;
      }
      engine.applyLife(life, rate, st.persona === "zero_two");

      // ── 1) paint the field onto the offscreen canvas ──
      engine.render(fieldCtx, {
        persona: st.persona,
        phase: st.phase,
        mouth: st.mouth ?? 0,
        emotion: st.emotion,
        energyBurst: st.speaking ? st.mouth : 0,
        now: t,
        dt,
      });

      const rgb = PERSONA_RGB[st.persona] ?? PERSONA_RGB.moonlight;

      // ── 2) speech bubble typewriter, painted as glyphs pre-sample ──
      const speech = (st.partial || st.transcript || "").trim();
      if (st.speaking && speech) {
        bubbleHold = t + 1.2;
        const maxChars = 46;
        const target = speech.slice(-maxChars);
        bubbleShown = Math.min(target.length, bubbleShown + 1);
        const shown = target.slice(0, Math.floor(bubbleShown));
        fieldCtx.font = "600 18px 'JetBrains Mono', monospace";
        fieldCtx.fillStyle = `rgba(${rgb[0]},${rgb[1]},${rgb[2]},0.92)`;
        // bubble sits low-center so it never fights the field core
        const lines = wrapText(shown, 34);
        lines.forEach((ln, i) => {
          fieldCtx.fillText(ln, vw * 0.5 - fieldCtx.measureText(ln).width / 2, vh * 0.83 + i * 22);
        });
      } else if (t > bubbleHold) {
        bubbleShown = 0;
      }

      // ── 3) floating emotion emotes rise from the field ──
      if (t > emoteNext) {
        const e = st.emotion;
        const picks: string[] = [];
        if (e.warmth > 0.6) picks.push("♥");
        if (e.humor > 0.5) picks.push("♪", "☆");
        if (e.curiosity > 0.6) picks.push("?");
        if (e.seriousness > 0.6) picks.push("…");
        if (e.energy > 0.65) picks.push("✦");
        if (st.speaking) picks.push("♪");
        if (picks.length) {
          emotes.push({
            x: vw / 2 + (Math.random() - 0.5) * vw * 0.4,
            y: vh * 0.42,
            vy: -(16 + Math.random() * 18),
            glyph: picks[(Math.random() * picks.length) | 0],
            a: 1,
          });
        }
        emoteNext = t + 0.7 + Math.random() * 1.2;
      }
      for (let i = emotes.length - 1; i >= 0; i--) {
        const em = emotes[i];
        em.y += em.vy * dt;
        em.a -= dt * 0.6;
        if (em.a <= 0) { emotes.splice(i, 1); continue; }
        fieldCtx.font = "16px 'JetBrains Mono', monospace";
        fieldCtx.fillStyle = `rgba(${rgb[0]},${rgb[1]},${rgb[2]},${em.a.toFixed(2)})`;
        fieldCtx.fillText(em.glyph, em.x, em.y);
      }

      // ── 4) diamond-sample the field canvas to ASCII ──
      const { cols, rows } = computeAsciiGrid(vw, vh, CELL_W, CELL_H, 220, 120);
      const cells = sampler.sample(fieldCanvas, cols, rows);
      if (!cells) return;
      ctx.clearRect(0, 0, vw, vh);
      ctx.fillStyle = "#000";
      ctx.fillRect(0, 0, vw, vh);
      const offX = Math.floor((vw - cols * CELL_W) / 2);
      const offY = Math.floor((vh - rows * CELL_H) / 2);
      paintCells(ctx, cells, cols, rows, CELL_W, CELL_H, offX, offY, rgb, 0.5);
    };

    raf = requestAnimationFrame(tick);
    return () => { alive = false; cancelAnimationFrame(raf); };
  }, []);

  const rgb = PERSONA_RGB[persona] ?? PERSONA_RGB.moonlight;
  const lifeState = useHolo((s) => s.lifeState);
  const online = useHolo((s) => s.online);
  return (
    <div className="ascii-mode">
      <canvas ref={outRef} className="ascii-canvas" />
      {/* P2 — life label under the field; offline demo is clearly labeled */}
      <div className="mono" style={{
        position: "absolute", bottom: 64, left: 0, right: 0, textAlign: "center",
        fontSize: 10, letterSpacing: "0.22em", pointerEvents: "none",
        color: lifeState === "ERROR" ? "var(--alert)" : lifeState === "OFFLINE" ? "var(--text-dim)" : "var(--text)",
      }}>
        {lifeState}{!online && lifeState !== "ERROR" ? " · DEMO" : ""}
      </div>
      <ModeMeta pcolor={`rgb(${rgb[0]},${rgb[1]},${rgb[2]})`} />
    </div>
  );
}

function wrapText(s: string, n: number): string[] {
  const words = s.split(/\s+/);
  const lines: string[] = [];
  let cur = "";
  for (const w of words) {
    if ((cur + " " + w).trim().length > n) { lines.push(cur.trim()); cur = w; }
    else cur += " " + w;
    if (lines.length >= 2) break;
  }
  if (cur.trim() && lines.length < 3) lines.push(cur.trim());
  return lines.slice(0, 3);
}
