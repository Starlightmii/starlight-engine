/**
 * NowSpeaking — karaoke for her voice.
 * Shows the words she is currently saying, sweeping in sync with playback.
 * Source: pendingResponse (streamed LLM tokens captured at LLMFinished).
 * Pacing: the sweep advances ONLY while real audio is active (liveLevel
 * fresh & > threshold), so it naturally pauses between sentences — it feels
 * synced without any word-timing data from the engine.
 */
import { useEffect, useRef, useState } from "react";
import { useHolo } from "../store/holo";

const WORDS_PER_SEC = 2.7; // natural TTS pace
const WINDOW_WORDS = 22;   // sliding window around the current word

export default function NowSpeaking() {
  const phase = useHolo((s) => s.phase);
  const pendingResponse = useHolo((s) => s.pendingResponse);
  const persona = useHolo((s) => s.persona);

  const [wordIdx, setWordIdx] = useState(0);
  const progressRef = useRef(0); // fractional word progress

  const words = pendingResponse.trim().split(/\s+/).filter(Boolean);
  const active = phase === "SPEAKING" && words.length > 0;

  useEffect(() => {
    if (!active) {
      progressRef.current = 0;
      setWordIdx(0);
      return;
    }
    let raf = 0;
    let last = performance.now();
    const tick = (t: number) => {
      const dt = Math.min(0.1, (t - last) / 1000);
      last = t;
      const s = useHolo.getState();
      // advance only while real audio is fresh & audible (pause between sentences)
      // liveLevelTs is EPOCH SECONDS — compare against Date.now()/1000, not performance.now()
      const fresh = Date.now() / 1000 - s.liveLevelTs < 0.5;
      const audible = fresh ? s.liveLevel > 0.015 : s.mouth > 0.03;
      if (audible) progressRef.current += dt * WORDS_PER_SEC;
      const idx = Math.min(words.length - 1, Math.floor(progressRef.current));
      setWordIdx((prev) => (prev === idx ? prev : idx));
      raf = requestAnimationFrame(tick);
    };
    raf = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(raf);
  }, [active, words.length]);

  if (!active) return null;

  const color = persona === "zero_two" ? "var(--zero-two)" : "var(--moonlight)";
  // sliding window centered on the current word
  const half = Math.floor(WINDOW_WORDS / 2);
  const start = Math.max(0, Math.min(wordIdx - half, words.length - WINDOW_WORDS));
  const visible = words.slice(start, start + WINDOW_WORDS);

  return (
    <div
      style={{
        position: "absolute",
        bottom: 200,
        left: "50%",
        transform: "translateX(-50%)",
        width: "min(720px, 80vw)",
        zIndex: 25,
        pointerEvents: "none",
        textAlign: "center",
        // fade the window edges
        maskImage: "linear-gradient(90deg, transparent 0%, black 12%, black 88%, transparent 100%)",
        WebkitMaskImage: "linear-gradient(90deg, transparent 0%, black 12%, black 88%, transparent 100%)",
      }}
    >
      <div className="micro-label" style={{ marginBottom: 4, opacity: 0.7 }}>NOW SPEAKING</div>
      <div
        className="mono"
        style={{
          fontSize: 15,
          lineHeight: 1.7,
          letterSpacing: "0.04em",
          whiteSpace: "normal",
        }}
      >
        {visible.map((w, i) => {
          const globalIdx = start + i;
          const spoken = globalIdx < wordIdx;
          const current = globalIdx === wordIdx;
          return (
            <span
              key={globalIdx}
              style={{
                color: current ? "#fff" : spoken ? color : "var(--text-dim)",
                opacity: current ? 1 : spoken ? 0.85 : 0.4,
                fontWeight: current ? 600 : 400,
                transition: "color 0.15s, opacity 0.15s",
                textShadow: current ? `0 2px 12px ${color}55` : undefined,
              }}
            >
              {w}{" "}
            </span>
          );
        })}
      </div>
    </div>
  );
}
