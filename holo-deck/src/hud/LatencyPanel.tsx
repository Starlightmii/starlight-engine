/**
 * LatencyPanel — /timeline 2s: last turn total latency + p95 (§5).
 * Red if over targets: ack 300ms / full turn 8000ms.
 */
import { useEngine } from "../store/useEngine";

const TARGET_TURN_MS = 8000;
const TARGET_ACK_MS = 300;

export default function LatencyPanel() {
  const lat = useEngine((s) => s.latency);

  const last = lat.last_ms;
  const p95 = lat.p95_ms;
  const lastOver = last != null && last > TARGET_TURN_MS;

  return (
    <div className="holo-panel" style={{ width: "100%" }}>
      <div className="mlabel" style={{ color: "var(--primary)", marginBottom: 8 }}>
        ▸ LATENCY
      </div>
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "baseline" }}>
        <span className="mlabel">LAST TURN</span>
        <span
          className="data-big"
          style={{
            fontSize: 16,
            color: lastOver ? "var(--alert)" : "var(--ok)",
          }}
        >
          {last != null ? (last >= 1000 ? `${(last / 1000).toFixed(2)}s` : `${last}ms`) : "—"}
        </span>
      </div>
      <div style={{ display: "flex", justifyContent: "space-between", marginTop: 4 }}>
        <span className="mlabel">P95 ({lat.count} turns)</span>
        <span className="data" style={{ fontSize: 11, color: p95 != null && p95 > TARGET_TURN_MS ? "var(--alert)" : "var(--text)" }}>
          {p95 != null ? (p95 >= 1000 ? `${(p95 / 1000).toFixed(2)}s` : `${p95}ms`) : "—"}
        </span>
      </div>
      <div style={{ display: "flex", justifyContent: "space-between", marginTop: 4 }}>
        <span className="mlabel">TARGETS</span>
        <span className="data" style={{ fontSize: 9, color: "var(--text-dim)" }}>
          ack {TARGET_ACK_MS}ms · turn {TARGET_TURN_MS / 1000}s
        </span>
      </div>
    </div>
  );
}
