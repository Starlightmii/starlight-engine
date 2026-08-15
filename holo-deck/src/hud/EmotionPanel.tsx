/**
 * EmotionPanel — live avatar_state.emotion readout (6 axes).
 * Unique HOLO-DECK feature: visualizes the persona's emotional state,
 * data already streamed at 10Hz by the engine.
 */
import { useEngine } from "../store/useEngine";
import { Panel } from "./primitives";

const AXES: { key: keyof import("../store/useEngine").EmotionState; label: string }[] = [
  { key: "energy", label: "ENERGY" },
  { key: "warmth", label: "WARMTH" },
  { key: "humor", label: "HUMOR" },
  { key: "confidence", label: "CONF" },
  { key: "curiosity", label: "CURIOS" },
  { key: "seriousness", label: "SERIOUS" },
];

export default function EmotionPanel() {
  const emotion = useEngine((s) => s.avatar.emotion);
  const mode = useEngine((s) => s.avatar.mode);

  return (
    <Panel
      title="EMOTION CORE"
      right={
        <span className="data t3" style={{ fontSize: 8, textTransform: "uppercase" }}>
          {mode}
        </span>
      }
    >
      {AXES.map(({ key, label }) => {
        const v = emotion[key] ?? 0;
        const pct = Math.min(100, Math.max(0, v * 100));
        return (
          <div
            key={key}
            style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 4 }}
          >
            <span className="mlabel t2" style={{ width: 52, fontSize: 8 }}>
              {label}
            </span>
            <div className="bar-track" style={{ height: 4, flex: 1 }}>
              <div
                className="bar-fill"
                style={{
                  width: `${pct}%`,
                  opacity: 0.55 + v * 0.45,
                  transition: "width 180ms cubic-bezier(0.22, 1, 0.36, 1), opacity 180ms ease",
                }}
              />
            </div>
            <span className="data tabular t3" style={{ width: 30, textAlign: "right", fontSize: 9 }}>
              {v.toFixed(2)}
            </span>
          </div>
        );
      })}
    </Panel>
  );
}
