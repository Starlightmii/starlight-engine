/**
 * VramArc — bottom-left RADIAL arc gauge for VRAM (§3: never a bar).
 * SVG arc, persona-colored, breathing. Tiny floating readout.
 */
import { useEngine } from "../store/useEngine";
import Shard from "./Shard";

export default function VramArc() {
  const resources = useEngine((s) => s.resources);
  const gpu = resources?.gpu;
  const used = gpu?.vram_used_mb ?? 0;
  const budget = gpu?.vram_budget_mb ?? 5500;
  const total = gpu?.vram_total_mb ?? 6144;
  const frac = Math.min(1, used / total);
  const over = used > budget;

  // arc geometry: 270° sweep starting at 135°
  const R = 30;
  const C = 2 * Math.PI * R;
  const sweep = 0.75; // 270°
  const dash = C * sweep * frac;

  return (
    <div style={{ position: "absolute", bottom: 22, left: 24, zIndex: 12 }}>
      <Shard style={{ display: "flex", alignItems: "center", gap: 14 }}>
        <svg width="76" height="76" viewBox="0 0 76 76" style={{ display: "block" }}>
          {/* track */}
          <circle
            cx="38" cy="38" r={R}
            fill="none"
            stroke="rgba(255,255,255,0.07)"
            strokeWidth="3"
            strokeDasharray={`${C * sweep} ${C}`}
            strokeLinecap="round"
            transform="rotate(135 38 38)"
          />
          {/* fill */}
          <circle
            cx="38" cy="38" r={R}
            fill="none"
            stroke={over ? "var(--alert)" : "var(--primary)"}
            strokeWidth="3"
            strokeDasharray={`${dash} ${C}`}
            strokeLinecap="round"
            transform="rotate(135 38 38)"
            style={{
              filter: `drop-shadow(0 0 4px ${over ? "var(--alert)" : "var(--primary)"})`,
              transition: "stroke-dasharray 400ms cubic-bezier(0.22,1,0.36,1)",
            }}
          />
          {/* budget tick */}
          <circle
            cx="38" cy="38" r={R}
            fill="none"
            stroke="var(--warn)"
            strokeWidth="5"
            strokeDasharray={`1.5 ${C}`}
            strokeDashoffset={-C * sweep * (budget / total)}
            transform="rotate(135 38 38)"
            opacity="0.8"
          />
          <text
            x="38" y="36" textAnchor="middle"
            style={{ fontFamily: "var(--font-mono)", fontSize: "13px", fill: over ? "var(--alert)" : "var(--highlight)" }}
          >
            {used >= 1000 ? `${(used / 1024).toFixed(1)}G` : `${used}M`}
          </text>
          <text
            x="38" y="49" textAnchor="middle"
            style={{ fontFamily: "var(--font-body)", fontSize: "7px", letterSpacing: "0.2em", fill: "var(--text-faint)" }}
          >
            VRAM
          </text>
        </svg>
        <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
          <div className="data tabular" style={{ fontSize: 11, color: over ? "var(--alert)" : "var(--text)" }}>
            {used}/{budget}MB
          </div>
          <div className="data tabular t3" style={{ fontSize: 10 }}>
            GPU {gpu?.util ?? "--"}% · {gpu?.temp ?? "--"}°C
          </div>
        </div>
      </Shard>
    </div>
  );
}
