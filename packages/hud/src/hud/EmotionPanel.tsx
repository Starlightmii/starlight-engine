/**
 * EmotionPanel — the engine emits a 6-axis emotion vector in avatar_state
 * (energy, warmth, humor, confidence, curiosity, seriousness). This renders
 * it as live micro-bars PLUS a trajectory ribbon: how each axis EVOLVED over
 * the last 120s (store.emotionHist, 1Hz samples). Snapshot + history.
 */
import { useHolo } from "../store/holo";

const AXES: Array<[keyof ReturnType<typeof useHolo.getState>["emotion"], string, string]> = [
  ["energy", "ENERGY", "#FBBF24"],
  ["warmth", "WARMTH", "#F472B6"],
  ["humor", "HUMOR", "#34D399"],
  ["confidence", "CONF", "#7DD3FC"],
  ["curiosity", "CURIOS", "#6EE7A0"],
  ["seriousness", "SERIOUS", "#94A3B8"],
];

const WINDOW_S = 120;
const RIBBON_W = 214;
const RIBBON_H = 56;

export default function EmotionPanel() {
  const emotion = useHolo((s) => s.emotion);
  const emotionHist = useHolo((s) => s.emotionHist);
  const persona = useHolo((s) => s.persona);
  const color = persona === "zero_two" ? "var(--zero-two)" : "var(--moonlight)";

  const now = Date.now() / 1000;

  return (
    <div className="shard" style={{ width: 230 }}>
      <div className="micro-label" style={{ marginBottom: 6 }}>EMOTION · 6-AXIS</div>
      {AXES.map(([key, label, axisColor]) => {
        const v = Math.max(0, Math.min(1, emotion[key] ?? 0));
        return (
          <div key={key} style={{ marginBottom: 4 }}>
            <div className="mono" style={{ fontSize: 8, color: "var(--text-dim)", display: "flex", justifyContent: "space-between" }}>
              <span style={{ color: axisColor }}>{label}</span>
              <span>{v.toFixed(2)}</span>
            </div>
            <div
              role="meter"
              aria-label={`${label} emotion`}
              aria-valuenow={Math.round(v * 100)}
              aria-valuemin={0}
              aria-valuemax={100}
              style={{ height: 3, background: "var(--surface-3)", borderRadius: 2 }}
            >
              <div style={{ height: "100%", width: `${v * 100}%`, background: color, opacity: 0.8, transition: "width 0.4s" }} />
            </div>
          </div>
        );
      })}

      {/* trajectory ribbon — how each axis evolved over the last 120s */}
      <div style={{ marginTop: 6, borderTop: "1px solid var(--glass-border)", paddingTop: 4 }}>
        <div className="micro-label" style={{ marginBottom: 2 }}>TRAJECTORY · 120s</div>
        <svg
          width={RIBBON_W}
          height={RIBBON_H}
          role="img"
          aria-label={`emotion trajectory over the last 2 minutes, ${AXES.map(([k, l]) => `${l} ${Math.round((emotion[k] ?? 0) * 100)}%`).join(", ")}`}
          style={{ display: "block" }}
        >
          {/* faint horizontal guides at 0.25/0.5/0.75 */}
          {[0.25, 0.5, 0.75].map((g) => (
            <line
              key={g}
              x1={0} x2={RIBBON_W}
              y1={RIBBON_H - g * RIBBON_H} y2={RIBBON_H - g * RIBBON_H}
              stroke="rgba(120,200,255,0.08)" strokeWidth={1}
            />
          ))}
          {emotionHist.length >= 2 &&
            AXES.map(([key, , axisColor]) => {
              const pts = emotionHist
                .map((h) => {
                  const age = now - h.ts;
                  if (age < 0 || age > WINDOW_S) return null;
                  const x = (1 - age / WINDOW_S) * RIBBON_W;
                  const y = RIBBON_H - Math.max(0, Math.min(1, h[key] ?? 0)) * RIBBON_H;
                  return `${x.toFixed(1)},${y.toFixed(1)}`;
                })
                .filter(Boolean)
                .join(" ");
              if (!pts) return null;
              return (
                <polyline
                  key={key}
                  points={pts}
                  fill="none"
                  stroke={axisColor}
                  strokeWidth={1}
                  opacity={0.75}
                />
              );
            })}
          {emotionHist.length < 2 && (
            <text x={RIBBON_W / 2} y={RIBBON_H / 2} textAnchor="middle" fontSize={8} fill="var(--text-dim)" fontFamily="monospace">
              sampling…
            </text>
          )}
        </svg>
      </div>
    </div>
  );
}
