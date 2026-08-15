/**
 * WakeMeter — /debug/wake 5Hz: two horizontal bars moonlight/zero_two,
 * live score vs threshold + RMS readout; bar flashes on fire (§5).
 * Upgraded: segmented gauges, threshold ticks, data-ticks, tabular numerals.
 */
import { useEffect, useState } from "react";
import { useEngine, PERSONA_TOKENS, type PersonaId } from "../store/useEngine";
import { Panel, Gauge, useDataTick } from "./primitives";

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

  const nearThreshold = score >= threshold * 0.8;

  return (
    <div style={{ marginBottom: 8 }}>
      <div style={{ display: "flex", justifyContent: "space-between", marginBottom: 3 }}>
        <span className="mlabel" style={{ color: tok.primary, fontSize: 9 }}>
          {tok.name}
        </span>
        <span
          className="data tabular"
          style={{
            fontSize: 10,
            color: flash ? tok.highlight : nearThreshold ? tok.primary : "var(--text-dim)",
          }}
        >
          {score.toFixed(3)} / {threshold.toFixed(2)}
        </span>
      </div>
      <Gauge
        value={score}
        max={0.6}
        threshold={threshold}
        height={8}
        color={
          flash
            ? `linear-gradient(90deg, ${tok.highlight}, #fff)`
            : `linear-gradient(90deg, ${tok.secondary}, ${tok.primary})`
        }
      />
    </div>
  );
}

export default function WakeMeter() {
  const rms = useEngine((s) => s.wake.rms);
  const rmsTick = useDataTick(rms.toFixed(3), [rms.toFixed(3)]);

  return (
    <Panel
      title="WAKE DETECTORS"
      right={
        <span className={`data tabular t3 ${rmsTick ? "data-tick" : ""}`} style={{ fontSize: 9 }}>
          RMS {rms.toFixed(4)}
        </span>
      }
    >
      <WakeBar persona="moonlight" />
      <WakeBar persona="zero_two" />
    </Panel>
  );
}
