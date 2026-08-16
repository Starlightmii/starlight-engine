/**
 * EventStream — right edge thin vertical stream, fading upward (§3).
 * Latest at bottom, older entries fade out. No box — just glowing text.
 */
import { useEngine } from "../store/useEngine";

const COLORS: Record<string, string> = {
  WakeDetected: "var(--primary)",
  SpeakerRejected: "var(--alert)",
  UserInterrupted: "var(--alert)",
  ASRTimeout: "var(--warn)",
  LLMStarted: "var(--warn)",
  ASRCompleted: "var(--ok)",
  LLMFinished: "var(--ok)",
  TTSFinished: "var(--ok)",
  VoiceLoopComplete: "var(--ok)",
};

export default function EventStream() {
  const events = useEngine((s) => s.events);
  const last = events.slice(-9);

  return (
    <div
      style={{
        position: "absolute",
        right: 26,
        top: "50%",
        transform: "translateY(-50%)",
        zIndex: 11,
        display: "flex",
        flexDirection: "column",
        alignItems: "flex-end",
        gap: 7,
        pointerEvents: "none",
        maxWidth: 220,
      }}
    >
      {last.map((e, i) => {
        const age = last.length - 1 - i; // 0 = newest
        const opacity = Math.max(0.12, 1 - age * 0.13);
        const color = COLORS[e.event] ?? "var(--text-dim)";
        const hh = new Date(e.ts * 1000).toLocaleTimeString("en-GB", { hour12: false });
        return (
          <div
            key={`${e.ts}-${i}`}
            className="row-in"
            style={{
              display: "flex",
              alignItems: "baseline",
              gap: 8,
              opacity,
              transition: "opacity 400ms ease",
            }}
          >
            <span className="data tabular" style={{ fontSize: 8, color: "var(--text-faint)" }}>
              {hh}
            </span>
            <span
              style={{
                fontFamily: "var(--font-body)",
                fontSize: 10,
                fontWeight: 600,
                letterSpacing: "0.16em",
                textTransform: "uppercase",
                color,
                textShadow: age === 0 ? `0 0 8px ${color}` : "none",
                whiteSpace: "nowrap",
              }}
            >
              {e.event}
            </span>
          </div>
        );
      })}
    </div>
  );
}
