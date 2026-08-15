/**
 * WakeMeter — /debug/wake 5Hz: two horizontal bars moonlight/zero_two,
 * live score vs threshold + RMS readout; bar flashes on fire (§5).
 */
import { useEffect, useRef, useState } from "react";
import { useEngine, PERSONA_TOKENS, type PersonaId } from "../store/useEngine";

function WakeBar({ persona }: { persona: PersonaId }) {
  const score = useEngine((s) => s.wake.scores[persona] ?? 0);
  const threshold = useEngine((s) => s.wake.thresholds[persona] ?? 0.3);
  const fired = useEngine((s) => s.wake.fired);
  const firedTs = useEngine((s) => s.wake.firedTs);
  const tok = PERSONA_TOKENS[persona];

  const [flash, setFlash] = useState(false);
  useEffect(() => {
    if (fired === persona && Date.now() / 1000 - firedTs < 1.5) {
      setFlash(true);
      const t = setTimeout(() => setFlash(false), 900);
      return () => clearTimeout(t);
    }
  }, [fired, firedTs, persona]);

  // bar scale: score 0..1 but thresholds are low — show 0..0.6 range for detail
  const pct = Math.min(100, (score / 0.6) * 100);
  const thPct = Math.min(100, (threshold / 0.6) * 100);

  return (
    <div style={{ marginBottom: 8 }}>
      <div style={{ display: "flex", justifyContent: "space-between", marginBottom: 3 }}>
        <span className="mlabel" style={{ color: tok.primary, fontSize: 9 }}>
          {tok.name}
        </span>
        <span
          className="data"
          style={{
            fontSize: 10,
            color: flash ? tok.highlight : score >= threshold ? tok.primary : "var(--text-dim)",
          }}
        >
          {score.toFixed(3)} / {threshold.toFixed(2)}
        </span>
      </div>
      <div className="bar-track" style={{ position: "relative", height: 8 }}>
        <div
          className="bar-fill"
          style={{
            width: `${pct}%`,
            background: flash
              ? `linear-gradient(90deg, ${tok.highlight}, #fff)`
              : `linear-gradient(90deg, ${tok.secondary}, ${tok.primary})`,
            boxShadow: flash ? `0 0 12px ${tok.primary}` : undefined,
            transition: "width 90ms linear",
          }}
        />
        {/* threshold tick */}
        <div
          style={{
            position: "absolute",
            left: `${thPct}%`,
            top: -2,
            bottom: -2,
            width: 1,
            background: "rgba(255,255,255,0.45)",
          }}
        />
      </div>
    </div>
  );
}

export default function WakeMeter() {
  const rms = useEngine((s) => s.wake.rms);
  const rmsRef = useRef<HTMLSpanElement>(null);

  return (
    <div className="holo-panel" style={{ width: "100%" }}>
      <div
        className="mlabel"
        style={{ color: "var(--primary)", marginBottom: 8, display: "flex", justifyContent: "space-between" }}
      >
        <span>▸ WAKE DETECTORS</span>
        <span ref={rmsRef} style={{ color: "var(--text-dim)" }}>
          RMS {rms.toFixed(4)}
        </span>
      </div>
      <WakeBar persona="moonlight" />
      <WakeBar persona="zero_two" />
    </div>
  );
}
