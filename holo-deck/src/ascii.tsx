/**
 * ASCII MODE (P4) — <pre> avatar, mouth frames from the speaking envelope,
 * blink cycle. Fallback renderer: auto-switches in when FPS<24 or GPU>85%.
 *
 * The avatar is a small parametric face built from safe glyphs (no horror
 * reading): density eyes, soft brows, a mouth that opens with the envelope.
 * 12fps update — cheap enough for any degraded machine.
 */
import { useEffect, useRef, useState } from "react";
import { useHolo } from "./store";

// mouth frames: closed → slightly open → wide (density rows)
const MOUTH_FRAMES = [
  ["  ──  ", "  ──  "],
  ["  ··  ", "  ──  "],
  [" ·──· ", " ···· "],
  ["·────·", "······"],
  ["·────·", " ○ ○  "],
];

// blink states for the eyes
const EYES_OPEN = [" ◉ ◉ ", "     "];
const EYES_CLOSED = [" ─ ─ ", "     "];

export default function AsciiAvatar() {
  const preRef = useRef<HTMLPreElement>(null);
  const [lit, setLit] = useState(false);

  useEffect(() => {
    const pre = preRef.current;
    if (!pre) return;
    let alive = true;
    let last = 0;
    let blinkT = 0;
    let blinkUntil = 0;
    const FPS = 12;

    const tick = (now: number) => {
      if (!alive) return;
      requestAnimationFrame(tick);
      if (now - last < 1000 / FPS) return;
      last = now;
      const t = now / 1000;
      const st = useHolo.getState();

      // blink scheduling: every 2.4-5.6s, 140ms
      if (t > blinkT) {
        blinkUntil = t + 0.14;
        blinkT = t + 2.4 + Math.random() * 3.2;
      }
      const blink = t < blinkUntil;

      // mouth frame from envelope
      const m = Math.max(0, Math.min(1, st.mouth));
      const fi = Math.min(MOUTH_FRAMES.length - 1, Math.floor(m * MOUTH_FRAMES.length));
      const mouth = MOUTH_FRAMES[st.speaking ? fi : 0];
      const eyes = blink ? EYES_CLOSED : EYES_OPEN;

      // aura density reacts to mic rms + wake flash
      const rms = st.wake.rms;
      const aura = Math.random() < 0.02 + rms * 0.3 ? "✦" : "·";

      const L = [
        `      ${aura}        ${aura}  `,
        `   ·─────────────·   `,
        `  ·               ·  `,
        ` ·    ${eyes[0]}      · `,
        ` ·               · `,
        `  ·    ${mouth[0]}    ·  `,
        `   ·    ${mouth[1]}   ·   `,
        `    ·─────────·     `,
        `  ·               ·  `,
      ];
      pre.textContent = L.join("\n");
      pre.style.color = st.personaColor;
    };
    requestAnimationFrame(tick);
    setLit(true);
    return () => { alive = false; };
  }, []);

  return (
    <pre
      ref={preRef}
      className="ascii-pre"
      aria-label="ascii avatar"
      style={{ opacity: lit ? 1 : 0, transition: "opacity 0.5s ease" }}
    />
  );
}