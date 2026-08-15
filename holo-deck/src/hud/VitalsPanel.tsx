/**
 * VitalsPanel — /resources 1Hz: VRAM bar vs 5500 budget, per-engine MB rows,
 * GPU util/temp, service dots from /status (§5).
 * Upgraded: signal tiers, segmented gauges, data-ticks, breathing status dots.
 */
import { useEngine, STATUS_COLORS } from "../store/useEngine";
import { Panel, Gauge, useDataTick } from "./primitives";

export default function VitalsPanel() {
  const resources = useEngine((s) => s.resources);
  const dots = useEngine((s) => s.serviceDots);

  const gpu = resources?.gpu;
  const vramUsed = gpu?.vram_used_mb ?? 0;
  const budget = gpu?.vram_budget_mb ?? 5500;
  const overBudget = vramUsed > budget;
  const util = gpu?.util ?? 0;
  const utilHot = util > 85;

  const vramTick = useDataTick(vramUsed, [vramUsed]);
  const utilTick = useDataTick(util, [util]);

  return (
    <Panel title="VITALS" sweep>
      {/* VRAM vs budget — tier 1 (budget-critical) */}
      <div style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 6 }}>
        <span className="mlabel" style={{ width: 34 }}>VRAM</span>
        <Gauge value={vramUsed} max={6144} threshold={budget} alert={overBudget} />
        <span
          className={`data tabular ${vramTick ? "data-tick" : ""}`}
          style={{
            fontSize: 10,
            width: 92,
            textAlign: "right",
            color: overBudget ? "var(--alert)" : "var(--text)",
          }}
        >
          {vramUsed}/{budget}MB
        </span>
      </div>

      {/* GPU util + temp — tier 1 when hot, tier 2 otherwise */}
      <div style={{ display: "flex", gap: 16, marginBottom: 8 }}>
        <div>
          <span className="mlabel">GPU </span>
          <span
            className={`data tabular ${utilTick ? "data-tick" : ""}`}
            style={{ color: utilHot ? "var(--alert)" : "var(--highlight)" }}
          >
            {gpu?.util ?? "--"}%
          </span>
        </div>
        <div>
          <span className="mlabel">TEMP </span>
          <span className="data tabular t2">{gpu?.temp ?? "--"}°C</span>
        </div>
      </div>

      {/* per-engine rows — tier 3 (background telemetry) */}
      {resources &&
        ["asr", "tts", "llm", "rvc"].map((k) => {
          const e = resources.engines?.[k];
          const down = e?.status === "down";
          return (
            <div
              key={k}
              className="t3"
              style={{
                display: "flex",
                justifyContent: "space-between",
                fontSize: 10,
                fontFamily: "var(--font-mono)",
                lineHeight: 1.9,
              }}
            >
              <span style={{ textTransform: "uppercase", letterSpacing: "0.15em" }}>{k}</span>
              <span
                className="tabular"
                style={{ color: down ? "var(--alert)" : e?.status === "ok" ? "var(--text-dim)" : "var(--text-faint)" }}
              >
                {e?.vram_mb != null ? `${e.vram_mb} MB` : e?.status === "off" ? "OFF" : down ? "DOWN" : "—"}
              </span>
            </div>
          );
        })}

      {/* service dots — tier 2, breathing when up */}
      <div style={{ display: "flex", flexWrap: "wrap", gap: 8, marginTop: 10 }}>
        {dots.map((d) => (
          <div key={d.name} style={{ display: "flex", alignItems: "center", gap: 4 }}>
            <span
              className={`${d.up ? "dot-glow-ok dot-breathe" : "dot-glow-alert"}`}
              style={{
                width: 6,
                height: 6,
                borderRadius: "50%",
                background: d.up ? STATUS_COLORS.ok : STATUS_COLORS.alert,
                display: "inline-block",
              }}
            />
            <span className="mlabel t3" style={{ fontSize: 8 }}>
              {d.name} {d.port}
            </span>
          </div>
        ))}
      </div>
    </Panel>
  );
}
