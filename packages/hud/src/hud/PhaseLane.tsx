/**
 * PhaseLane — the rhythm of the session.
 * Renders phase transitions (store.phaseHist) as a horizontal lane over the
 * last 10 minutes: each phase is a colored segment (IDLE dim, LISTENING cyan,
 * THINKING amber, SPEAKING persona-color). Shows the IDLE→LISTEN→THINK→SPEAK
 * cadence at a glance. Sits above the flight recorder.
 */
import { useEffect, useState } from "react";
import { useHolo } from "../store/holo";
import type { Phase } from "../store/holo";

const WINDOW_S = 600;

const PHASE_COLOR: Record<Phase, string> = {
  IDLE: "rgba(148,163,184,0.35)",
  LISTENING: "var(--cyan)",
  THINKING: "var(--warn)",
  SPEAKING: "var(--ok)",
};

export default function PhaseLane() {
  const phaseHist = useHolo((s) => s.phaseHist);
  const phase = useHolo((s) => s.phase);
  const persona = useHolo((s) => s.persona);
  const [now, setNow] = useState(Date.now() / 1000);

  useEffect(() => {
    const t = setInterval(() => setNow(Date.now() / 1000), 1000);
    return () => clearInterval(t);
  }, []);

  const speakColor = persona === "zero_two" ? "var(--zero-two)" : "var(--moonlight)";
  const colorOf = (p: Phase) => (p === "SPEAKING" ? speakColor : PHASE_COLOR[p]);

  // build segments: each entry runs until the next transition (or now)
  const segs: Array<{ phase: Phase; x0: number; x1: number }> = [];
  const t0 = now - WINDOW_S;
  for (let i = 0; i < phaseHist.length; i++) {
    const entry = phaseHist[i];
    if (entry.ts > now) continue;
    const end = i + 1 < phaseHist.length ? phaseHist[i + 1].ts : now;
    const x0 = Math.max(0, ((entry.ts - t0) / WINDOW_S) * 100);
    const x1 = Math.min(100, ((end - t0) / WINDOW_S) * 100);
    if (x1 > x0) segs.push({ phase: entry.phase, x0, x1 });
  }

  return (
    <div className="shard" style={{ width: "min(900px, 70vw)", padding: "6px 12px" }}>
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 3 }}>
        <span className="micro-label">PHASE RHYTHM · 10m</span>
        <span className="mono" style={{ fontSize: 9, color: colorOf(phase) }}>{phase}</span>
      </div>
      <div style={{ position: "relative", height: 10, background: "var(--surface-2)", overflow: "hidden" }}>
        {segs.map((s, i) => (
          <div
            key={i}
            title={s.phase}
            style={{
              position: "absolute",
              left: `${s.x0}%`,
              width: `${Math.max(0.4, s.x1 - s.x0)}%`,
              top: 0,
              bottom: 0,
              background: colorOf(s.phase),
              opacity: s.phase === "IDLE" ? 0.5 : 0.9,
            }}
          />
        ))}
        {/* now cursor */}
        <div style={{ position: "absolute", right: 0, top: 0, bottom: 0, width: 2, background: "#fff", opacity: 0.7 }} />
      </div>
      {phaseHist.length === 0 && (
        <div className="mono" style={{ fontSize: 8, color: "var(--text-dim)", marginTop: 2 }}>awaiting transitions…</div>
      )}
    </div>
  );
}
