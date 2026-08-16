/**
 * CircularTranscript — ASR partial typed along a circular path around the
 * core (§2 outer ring). SVG textPath, pure DOM — zero GPU scene cost.
 */
import { useId } from "react";
import { useEngine } from "../store/useEngine";

export default function CircularTranscript() {
  const asrPartial = useEngine((s) => s.transcript.asrPartial);
  const asrFinal = useEngine((s) => s.transcript.asrFinal);
  const mode = useEngine((s) => s.mode);
  const id = useId().replace(/:/g, "");

  const text = asrPartial || (mode === "thinking" || mode === "talking" ? asrFinal : "");
  if (!text) return null;

  const R = 31; // vmin-ish radius in viewBox units (viewBox 100)

  return (
    <div
      style={{
        position: "absolute",
        left: "50%",
        top: "50%",
        width: "76vmin",
        height: "76vmin",
        transform: "translate(-50%, -50%)",
        zIndex: 9,
        pointerEvents: "none",
      }}
    >
      <svg viewBox="0 0 100 100" style={{ width: "100%", height: "100%", overflow: "visible" }}>
        <defs>
          <path
            id={`arc-${id}`}
            d={`M 50 ${50 - R} A ${R} ${R} 0 1 1 ${50 - 0.01} ${50 - R}`}
            fill="none"
          />
        </defs>
        {/* faint guide ring */}
        <circle
          cx="50"
          cy="50"
          r={R}
          fill="none"
          stroke="color-mix(in srgb, var(--primary) 18%, transparent)"
          strokeWidth="0.15"
          strokeDasharray="0.6 1.4"
        />
        <text
          style={{
            fontFamily: "var(--font-mono)",
            fontSize: "2.6px",
            letterSpacing: "0.35px",
            fill: "color-mix(in srgb, var(--highlight) 85%, transparent)",
            textTransform: "uppercase",
          }}
        >
          <textPath href={`#arc-${id}`} startOffset="2%">
            {text.slice(0, 110)}
            {asrPartial && <tspan className="cursor-blink">▊</tspan>}
          </textPath>
        </text>
      </svg>
    </div>
  );
}
