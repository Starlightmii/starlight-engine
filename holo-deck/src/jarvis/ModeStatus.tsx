/**
 * ModeStatus — the being's state word, floating under the core.
 * Orbitron display, glowing, flickers on state change (§0, §4).
 */
import { useEffect, useRef, useState } from "react";
import { useEngine } from "../store/useEngine";

const WORDS: Record<string, { word: string; sub: string }> = {
  idle: { word: "STANDBY", sub: "core stable · awaiting voice" },
  listening: { word: "LISTENING", sub: "audio capture active" },
  thinking: { word: "PROCESSING", sub: "neural inference running" },
  talking: { word: "RESPONDING", sub: "voice synthesis live" },
};

export default function ModeStatus() {
  const mode = useEngine((s) => s.mode);
  const audioLevel = useEngine((s) => s.audioLevel);
  const w = WORDS[mode] ?? WORDS.idle;
  const [flicker, setFlicker] = useState(false);
  const prev = useRef(mode);

  useEffect(() => {
    if (prev.current !== mode) {
      prev.current = mode;
      setFlicker(true);
      const t = setTimeout(() => setFlicker(false), 450);
      return () => clearTimeout(t);
    }
  }, [mode]);

  const active = mode !== "idle";

  return (
    <div
      style={{
        position: "absolute",
        left: "50%",
        bottom: "13%",
        transform: "translateX(-50%)",
        textAlign: "center",
        zIndex: 12,
        pointerEvents: "none",
        userSelect: "none",
      }}
    >
      <div
        className={flicker ? "holo-flicker" : undefined}
        style={{
          fontFamily: "var(--font-head)",
          fontSize: "clamp(24px, 3.6vmin, 40px)",
          fontWeight: 700,
          letterSpacing: "0.5em",
          textIndent: "0.5em",
          color: active ? "var(--primary)" : "var(--text-dim)",
          textShadow: active
            ? "0 0 16px color-mix(in srgb, var(--primary) 60%, transparent), 0 0 44px color-mix(in srgb, var(--primary) 30%, transparent)"
            : "none",
          lineHeight: 1,
          whiteSpace: "nowrap",
          transition: "color 280ms ease",
        }}
      >
        {w.word}
      </div>
      <div
        style={{
          marginTop: 10,
          fontFamily: "var(--font-mono)",
          fontSize: 11,
          letterSpacing: "0.3em",
          textIndent: "0.3em",
          textTransform: "uppercase",
          color: "var(--text-faint)",
        }}
      >
        {w.sub}
        {mode === "talking" && (
          <span style={{ color: "var(--ok)", marginLeft: 10 }}>
            ∿ {Math.round(audioLevel * 100)}%
          </span>
        )}
      </div>
    </div>
  );
}
