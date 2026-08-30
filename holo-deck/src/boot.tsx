/**
 * BOOT SEQUENCE (P5) — staged boot log lines, then a fade to the deck.
 * Reads engine truth: SSE connected → "LINK ESTABLISHED", offline → observer.
 */
import { useEffect, useState } from "react";
import { useHolo } from "./store";

const LINES = [
  "HOLO-DECK v0.1 · read-only engine client",
  "initializing renderer … dpr cap 1.5",
  "binding SSE /engine/events …",
  "polling /health /resources /debug/wake /timeline …",
  "persona field armed · moonlight #C4B5FD",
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
    <div className="boot" style={{ opacity: fading ? 0 : 1, pointerEvents: fading ? "none" : undefined }}>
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