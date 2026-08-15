/**
 * VitalsPanel — /resources 1Hz: VRAM bar vs 5500 budget, per-engine MB rows,
 * GPU util/temp, service dots from /status (§5).
 */
import { useEngine, STATUS_COLORS } from "../store/useEngine";

function Bar({ value, max, color }: { value: number; max: number; color?: string }) {
  const pct = Math.min(100, (value / max) * 100);
  return (
    <div className="bar-track" style={{ flex: 1 }}>
      <div
        className="bar-fill"
        style={{
          width: `${pct}%`,
          background: color ?? undefined,
        }}
      />
    </div>
  );
}

export default function VitalsPanel() {
  const resources = useEngine((s) => s.resources);
  const dots = useEngine((s) => s.serviceDots);

  const gpu = resources?.gpu;
  const vramUsed = gpu?.vram_used_mb ?? 0;
  const budget = gpu?.vram_budget_mb ?? 5500;
  const overBudget = vramUsed > budget;

  return (
    <div className="holo-panel" style={{ width: "100%" }}>
      <div className="mlabel" style={{ color: "var(--primary)", marginBottom: 8 }}>
        ▸ VITALS
      </div>

      {/* VRAM vs budget */}
      <div style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 4 }}>
        <span className="mlabel" style={{ width: 34 }}>VRAM</span>
        <Bar value={vramUsed} max={6144} color={overBudget ? "var(--alert)" : undefined} />
        <span className="data" style={{ fontSize: 10, width: 86, textAlign: "right", color: overBudget ? "var(--alert)" : "var(--text)" }}>
          {vramUsed}/{budget}MB
        </span>
      </div>

      {/* GPU util + temp */}
      <div style={{ display: "flex", gap: 14, marginBottom: 8 }}>
        <div>
          <span className="mlabel">GPU </span>
          <span className="data" style={{ color: (gpu?.util ?? 0) > 85 ? "var(--alert)" : "var(--highlight)" }}>
            {gpu?.util ?? "--"}%
          </span>
        </div>
        <div>
          <span className="mlabel">TEMP </span>
          <span className="data">{gpu?.temp ?? "--"}°C</span>
        </div>
      </div>

      {/* per-engine rows */}
      {resources &&
        ["asr", "tts", "llm", "rvc"].map((k) => {
          const e = resources.engines?.[k];
          return (
            <div
              key={k}
              style={{
                display: "flex",
                justifyContent: "space-between",
                fontSize: 10,
                fontFamily: "var(--font-mono)",
                lineHeight: 1.9,
                color: "var(--text-dim)",
              }}
            >
              <span style={{ textTransform: "uppercase", letterSpacing: "0.15em" }}>{k}</span>
              <span style={{ color: e?.status === "ok" ? "var(--text)" : "var(--text-dim)" }}>
                {e?.vram_mb != null ? `${e.vram_mb} MB` : e?.status === "off" ? "OFF" : e?.status === "down" ? "DOWN" : "—"}
              </span>
            </div>
          );
        })}

      {/* service dots */}
      <div style={{ display: "flex", flexWrap: "wrap", gap: 8, marginTop: 10 }}>
        {dots.map((d) => (
          <div key={d.name} style={{ display: "flex", alignItems: "center", gap: 4 }}>
            <span
              className={d.up ? "dot-glow-ok" : "dot-glow-alert"}
              style={{
                width: 6,
                height: 6,
                borderRadius: "50%",
                background: d.up ? STATUS_COLORS.ok : STATUS_COLORS.alert,
                display: "inline-block",
              }}
            />
            <span className="mlabel" style={{ fontSize: 8 }}>
              {d.name} {d.port}
            </span>
          </div>
        ))}
      </div>
    </div>
  );
}
