/**
 * LatencyReadout — bottom-right mono readout: ack ms / first-audio ms (§3).
 */
import { useEngine } from "../store/useEngine";
import Shard from "./Shard";

export default function LatencyReadout() {
  const latency = useEngine((s) => s.latency);
  const last = latency.last_ms;
  const p95 = latency.p95_ms;
  const hot = last != null && last > 800;

  return (
    <div style={{ position: "absolute", bottom: 22, right: 24, zIndex: 12, textAlign: "right" }}>
      <Shard>
        <div className="mlabel" style={{ fontSize: 9, marginBottom: 6 }}>LATENCY</div>
        <div
          className="data-big tabular text-glow"
          style={{
            fontSize: 20,
            lineHeight: 1,
            color: hot ? "var(--alert)" : "var(--highlight)",
          }}
        >
          {last != null ? `${Math.round(last)}` : "---"}
          <span style={{ fontSize: 10, color: "var(--text-faint)", marginLeft: 4 }}>ms</span>
        </div>
        <div className="data tabular t3" style={{ fontSize: 10, marginTop: 6 }}>
          p95 {p95 != null ? `${Math.round(p95)}ms` : "---"} · n={latency.count}
        </div>
      </Shard>
    </div>
  );
}
