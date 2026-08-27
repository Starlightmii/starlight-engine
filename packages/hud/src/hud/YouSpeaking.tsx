/**
 * YouSpeaking — live caption of YOUR words as you say them.
 * The counterpart to NowSpeaking (her karaoke). While LISTENING, the ASR
 * partial transcript streams in; this renders it prominently above the core
 * so both sides of the conversation are visible — you AND her.
 * Cyan (you) vs persona-color (her) keeps the two voices distinct.
 *
 * P64 — listening-level feedback. Before, this rendered NOTHING until a
 * transcript partial existed, so in the first moments of speaking there was
 * no sign she was hearing you (the #1 2026 UX theme is "design for waiting /
 * feedback is critical"). Now, while LISTENING, a live level meter driven by
 * wake.rms (the engine's mic RMS, already streamed @~20Hz and used by
 * MicRipples in 3D) pulses under the YOU label — so you see her listening the
 * instant you start talking, before any words are transcribed.
 */
import { useEffect, useRef, useState } from "react";
import { useHolo } from "../store/holo";

const BARS = 14; // meter segments

export default function YouSpeaking() {
  const phase = useHolo((s) => s.phase);
  const partial = useHolo((s) => s.partial);

  const listening = phase === "LISTENING";
  const hasWords = partial.trim().length > 0;

  // live mic level — smoothed so the meter breathes instead of jittering
  const [level, setLevel] = useState(0);
  const levelRef = useRef(0);
  useEffect(() => {
    if (!listening) { levelRef.current = 0; setLevel(0); return; }
    let raf = 0;
    const tick = () => {
      const rms = useHolo.getState().wake.rms;
      // fast attack, slow release — feels like a real VU meter
      const target = Math.min(1, rms * 3.2);
      levelRef.current += (target - levelRef.current) * (target > levelRef.current ? 0.5 : 0.12);
      setLevel(levelRef.current);
      raf = requestAnimationFrame(tick);
    };
    raf = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(raf);
  }, [listening]);

  if (!listening) return null;

  return (
    <div
      style={{
        position: "absolute",
        bottom: 260, // above NowSpeaking (200) so both can coexist
        left: "50%",
        transform: "translateX(-50%)",
        width: "min(720px, 80vw)",
        zIndex: 24,
        pointerEvents: "none",
        textAlign: "center",
        maskImage: "linear-gradient(90deg, transparent 0%, black 12%, black 88%, transparent 100%)",
        WebkitMaskImage: "linear-gradient(90deg, transparent 0%, black 12%, black 88%, transparent 100%)",
      }}
    >
      <div className="micro-label" style={{ marginBottom: 4 }}>
        YOU{!hasWords && <span style={{ opacity: 0.6 }}> · LISTENING</span>}
      </div>

      {/* P64: live level meter — visible the moment you start talking */}
      <div
        style={{
          display: "flex",
          justifyContent: "center",
          alignItems: "flex-end",
          gap: 3,
          height: 18,
          marginBottom: hasWords ? 6 : 0,
        }}
      >
        {Array.from({ length: BARS }, (_, i) => {
          // center-out: bars near the middle light first
          const distFromCenter = Math.abs(i - (BARS - 1) / 2) / ((BARS - 1) / 2); // 0 center → 1 edge
          const threshold = distFromCenter * 0.9; // center bars have the lowest threshold
          const lit = level > threshold;
          const h = 4 + (1 - distFromCenter) * 12; // taller in the middle
          return (
            <div
              key={i}
              style={{
                width: 3,
                height: h,
                borderRadius: 1.5,
                background: lit ? "var(--cyan)" : "rgba(255,255,255,0.08)",
                transition: "background 0.08s",
              }}
            />
          );
        })}
      </div>

      {hasWords && (
        <div
          className="mono"
          aria-live="polite"
          style={{
            fontSize: 15,
            lineHeight: 1.7,
            letterSpacing: "0.04em",
            color: "var(--cyan)",
            opacity: 0.9,
          }}
        >
          {partial}
          <span className="caret">▌</span>
        </div>
      )}
    </div>
  );
}
