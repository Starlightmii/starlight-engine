/**
 * LatencyPanel — /timeline 2s: last turn total latency + p95 (§5).
 * Red if over targets: ack 300ms / full turn 8000ms.
 * Upgraded: signal tiers, data-tick on new turn, tabular numerals.
 */
import { useEngine } from "../store/useEngine";
import { Panel, useDataTick } from "./primitives";

const TARGET_TURN_MS = 8000;
const TARGET_ACK_MS = 300;

function fmt(ms: number | null): string {
  if (ms == null) return "—";
  return ms >= 1000 ? `${(ms / 1000).toFixed(2)}s` : `${Math.round(ms)}ms`;
}

export default function LatencyPanel() {
  const lat = useEngine((s) => s.latency);
  const lastTick = useDataTick(lat.last_ms, [lat.last_ms]);

  const last = lat.last_ms;
  const p95 = lat.p95_ms;
  const lastOver = last != null && last > TARGET_TURN_MS;
  const p95Over = p95 != null && p95 > TARGET_TURN_MS;

  return (
    <Panel title="LATENCY">
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "baseline" }}>
        <span className="mlabel">LAST TURN</span>
        <span
          className={`data-big tabular ${lastTick ? "data-tick" : ""}`}
          style={{
            fontSize: 16,
            color: lastOver ? "var(--alert)" : "var(--ok)",
          }}
        >
          {fmt(last)}
        </span>
      </div>
      <div style={{ display: "flex", justifyContent: "space-between", marginTop: 4 }}>
        <span className="mlabel t2">P95 ({lat.count} turns)</span>
        <span
          className="data tabular t2"
          style={{ fontSize: 11, color: p95Over ? "var(--alert)" : undefined }}
        >
          {fmt(p95)}
        </span>
      </div>
      <div style={{ display: "flex", justifyContent: "space-between", marginTop: 4 }}>
        <span className="mlabel t3">TARGETS</span>
        <span className="data tabular t3" style={{ fontSize: 9 }}>
          ack {TARGET_ACK_MS}ms · turn {TARGET_TURN_MS / 1000}s
        </span>
      </div>
    </Panel>
  );
}
