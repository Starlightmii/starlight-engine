/**
 * BOOT SEQUENCE (P5) — staged boot log lines, then a fade to the deck.
 * Reads engine truth: SSE connected → "LINK ESTABLISHED", offline → observer.
 */
import { useEffect, useState } from "react";
import { useHolo } from "./store";

const LINES = [
  "STARLIGHT OS v0.4",
  "wake cores… OK",
  "voice cores… OK",
  "biometric gate… ARMED",
  "gesture bus… STANDBY",
];

export default function Boot({ onDone }: { onDone: () => void }) {
  const [step, setStep] = useState(0);
  const [fading, setFading] = useState(false);
  const online = useHolo((s) => s.online);
  const sseOpen = useHolo((s) => s.sseOpen);

  useEffect(() => {
    if (step < LINES.length) {
      const t = setTimeout(() => setStep((s) => s + 1), 170);
      return () => clearTimeout(t);
    }
    const t = setTimeout(() => { setFading(true); onDone(); }, 650);
    return () => clearTimeout(t);
  }, [step, onDone]);

  return (
    <div
      className="boot"
      role="button"
      tabIndex={0}
      aria-label="Skip boot sequence"
      onClick={() => { setStep(LINES.length); setFading(true); onDone(); }}
      onKeyDown={(e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); setStep(LINES.length); setFading(true); onDone(); } }}
      style={{ opacity: fading ? 0 : 1, pointerEvents: fading ? "none" : "auto", cursor: "pointer" }}
    >
      <div className="mono" style={{ fontSize: 10, color: "var(--moonlight)", letterSpacing: "0.32em", marginBottom: 16 }}>
        HOLO-DECK
      </div>
      <div className="mono" style={{ display: "flex", flexDirection: "column", gap: 4, fontSize: 11, color: "var(--text-dim)" }}>
        {LINES.slice(0, step).map((l, i) => (
          <div key={i} style={{ opacity: 0.55 + 0.09 * i }}>
            <span style={{ color: "var(--ok)" }}>✓</span> {l}
          </div>
        ))}
        {step >= LINES.length && (
          <div style={{ color: sseOpen ? "var(--ok)" : "var(--warn)" }}>
            {sseOpen ? "✓ ENGINE LINK ESTABLISHED — LIVE" : online ? "~ POLLING MODE (no SSE)" : "✗ ENGINE OFFLINE — RENDERING OBSERVER MODE"}
          </div>
        )}
      </div>
    </div>
  );
}