/**
 * MicTestRing — HOLO-DECK H3 MIC TEST overlay.
 * When micTestUntil is in the future, renders a live RMS ring for 3s driven by
 * the REAL pipeline mic RMS (micRms, polled at 200ms from /debug/wake →
 * capture.rms). The mic is exclusively owned by the running voice pipeline, so
 * this is the honest live signal — no separate capture.
 */
import { useEffect, useState } from "react";
import { useEngine } from "../store/useEngine";

export default function MicTestRing() {
  const micTestUntil = useEngine((s) => s.micTestUntil);
  const micRms = useEngine((s) => s.micRms);
  const [now, setNow] = useState(Date.now());

  const active = micTestUntil > now;

  useEffect(() => {
    if (!active) return;
    const iv = setInterval(() => setNow(Date.now()), 100);
    return () => clearInterval(iv);
  }, [active]);

  if (!active) return null;

  const remaining = Math.max(0, (micTestUntil - now) / 1000);
  // RMS 0..~0.3 → ring radius. Clamp.
  const level = Math.min(1, micRms / 0.3);
  const R = 46;
  const C = 2 * Math.PI * R;
  const frac = 0.15 + level * 0.85; // never fully empty so it's visible

  return (
    <div
      style={{
        position: "absolute",
        inset: 0,
        display: "grid",
        placeItems: "center",
        zIndex: 40,
        pointerEvents: "none",
      }}
    >
      <div style={{ textAlign: "center" }}>
        <svg width="140" height="140" viewBox="0 0 140 140">
          {/* track */}
          <circle cx="70" cy="70" r={R} fill="none" stroke="rgba(255,255,255,0.08)" strokeWidth="4" />
          {/* live RMS fill */}
          <circle
            cx="70" cy="70" r={R}
            fill="none"
            stroke="var(--primary)"
            strokeWidth="4"
            strokeLinecap="round"
            strokeDasharray={`${C * frac} ${C}`}
            transform="rotate(-90 70 70)"
            style={{ filter: "drop-shadow(0 0 6px var(--primary))", transition: "stroke-dasharray 90ms linear" }}
          />
          <text x="70" y="66" textAnchor="middle" style={{ fontFamily: "var(--font-mono)", fontSize: "18px", fill: "var(--highlight)" }}>
            {(micRms * 100).toFixed(0)}
          </text>
          <text x="70" y="82" textAnchor="middle" style={{ fontFamily: "var(--font-body)", fontSize: "8px", letterSpacing: "0.2em", fill: "var(--text-faint)" }}>
            RMS
          </text>
        </svg>
        <div className="mlabel" style={{ fontSize: 9, marginTop: 4 }}>
          MIC TEST · {remaining.toFixed(1)}s
        </div>
      </div>
    </div>
  );
}
