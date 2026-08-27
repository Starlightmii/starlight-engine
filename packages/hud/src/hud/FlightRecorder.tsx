/**
 * FlightRecorder — temporal observability strip (the "flight recorder").
 * Deep-think gap: per-turn latency was visible (waterfall) but the *temporal*
 * story — WHEN each turn happened and how the session unfolded — was not.
 * Best-in-class agent dashboards show history as a time axis.
 *
 * Plots every completed turn on a rolling 10-minute axis:
 *  - x position = when it happened (right edge = now)
 *  - width ∝ total latency, color = ok <2s / warn <5s / alert ≥5s
 *  - ◆ diamond = text-input turn, ▮ bar = voice turn
 *  - hover → tooltip with time, transcript, latency + stage breakdown
 *  - live "now" cursor pulses with the current phase color
 * Pure divs, zero deps, 1s tick.
 */
import { useEffect, useState } from "react";
import { useHolo, type Turn } from "../store/holo";

const WINDOW_S = 600; // 10 minutes

// Phase colors — aligned with PhaseLane + the rest of the app (LISTENING cyan,
// THINKING amber, SPEAKING persona-color). Previously this map had LISTENING/
// THINKING swapped and SPEAKING hardcoded green, so the "now" cursor pulsed
// the wrong color.
const PHASE_COLOR: Record<string, string> = {
  IDLE: "rgba(148,163,184,0.6)",
  LISTENING: "#7DD3FC",
  THINKING: "#FBBF24",
  SPEAKING: "#6EE7A0", // moonlight default; zero_two overridden below
};

function latColor(ms: number): string {
  if (ms < 2000) return "var(--ok)";
  if (ms < 5000) return "var(--warn)";
  return "var(--alert)";
}

function turnLatency(t: Turn): number | null {
  if (t.latency !== null && t.latency > 0) return t.latency;
  const sum = Object.values(t.stageMs).reduce((a, b) => a + (b || 0), 0);
  return sum > 0 ? sum : null; // null = engine emitted no timing for this turn
}

const fmtTime = (epochS: number) =>
  new Date(epochS * 1000).toLocaleTimeString("en-GB", { hour12: false });

export default function FlightRecorder() {
  const turns = useHolo((s) => s.turns);
  const phase = useHolo((s) => s.phase);
  const online = useHolo((s) => s.online);
  const persona = useHolo((s) => s.persona);
  const [hover, setHover] = useState<{ turn: Turn; xPct: number } | null>(null);
  const [, setTick] = useState(0);

  // 1s tick so segments slide left and expire
  useEffect(() => {
    const t = setInterval(() => setTick((x) => x + 1), 1000);
    return () => clearInterval(t);
  }, []);

  const now = Date.now() / 1000;
  const visible = turns.filter((t) => {
    const age = now - t.ts;
    return age >= 0 && age <= WINDOW_S;
  });

  // SPEAKING uses the persona color (matches PhaseLane); others from the map
  const speakColor = persona === "zero_two" ? "#F87171" : "#6EE7A0";
  const phaseColor = phase === "SPEAKING" ? speakColor : (PHASE_COLOR[phase] ?? "#7DD3FC");

  return (
    <div
      className="shard"
      style={{ width: "100%", height: 52, position: "relative", padding: "0 12px" }}
    >
      <div className="micro-label" style={{ position: "absolute", top: 3, left: 12 }}>
        FLIGHT RECORDER · 10 MIN · {visible.length} TURNS
      </div>

      {/* axis area */}
      <div style={{ position: "absolute", left: 12, right: 12, top: 18, bottom: 6 }}>
        {/* minute gridlines */}
        {[1, 2, 3, 4, 5, 6, 7, 8, 9].map((m) => {
          const xPct = (1 - (m * 60) / WINDOW_S) * 100;
          return (
            <div
              key={m}
              style={{
                position: "absolute", left: `${xPct}%`, top: 0, bottom: 0, width: 1,
                background: "rgba(120,200,255,0.07)",
              }}
            >
              {m % 5 === 0 && (
                <span
                  className="mono"
                  style={{ position: "absolute", top: -1, left: 2, fontSize: 8, color: "var(--text-dim)" }}
                >
                  -{m}m
                </span>
              )}
            </div>
          );
        })}
        {/* baseline */}
        <div style={{ position: "absolute", left: 0, right: 0, bottom: 4, height: 1, background: "rgba(120,200,255,0.15)" }} />

        {/* turn segments */}
        {visible.map((t, i) => {
          const age = now - t.ts;
          const xPct = (1 - age / WINDOW_S) * 100;
          const lat = turnLatency(t);
          const unknown = lat === null; // engine emitted no timing — honest dim tick
          const latV = lat ?? 800;
          const w = unknown ? 3 : Math.max(3, Math.min(20, (latV / 1000) * 3));
          const h = unknown ? 10 : Math.max(6, Math.min(20, 6 + (latV / 1000) * 2.2));
          const col = unknown ? "rgba(125,211,252,0.45)" : latColor(latV);
          const glow = "none"; // P69: flat latency ticks — color carries the state
          return (
            <div
              key={`${t.ts}-${i}`}
              onMouseEnter={() => setHover({ turn: t, xPct })}
              onMouseLeave={() => setHover(null)}
              style={{
                position: "absolute",
                left: `calc(${xPct}% - ${w / 2}px)`,
                bottom: 5,
                width: w,
                height: t.textInput ? 8 : h,
                background: t.textInput || unknown ? "transparent" : col,
                border: t.textInput || unknown ? `1px solid ${col}` : "none",
                transform: t.textInput ? "rotate(45deg) translateY(3px)" : undefined,
                boxShadow: glow,
                cursor: "pointer",
                opacity: unknown ? 0.6 : 0.9,
              }}
            />
          );
        })}

        {/* live "now" cursor — pulses with phase */}
        <div
          style={{
            position: "absolute", right: 0, top: 0, bottom: 0, width: 2,
            background: phaseColor,
            boxShadow: `0 0 4px ${phaseColor}55`,
            animation: "blink 1s step-end infinite",
          }}
        />
      </div>

      {/* hover tooltip */}
      {hover && (
        <div
          className="mono"
          style={{
            position: "absolute",
            left: `calc(12px + (100% - 24px) * ${hover.xPct / 100})`,
            transform: "translateX(-50%)",
            bottom: 56,
            zIndex: 40,
            minWidth: 200,
            maxWidth: 300,
            background: "rgba(6,10,18,0.95)",
            border: "1px solid var(--glass-border)",
            padding: "8px 10px",
            fontSize: 10,
            color: "var(--text)",
            pointerEvents: "none",
          }}
        >
          <div style={{ color: "var(--cyan)", marginBottom: 3 }}>
            {fmtTime(hover.turn.ts)} · {hover.turn.textInput ? "TEXT" : "VOICE"} ·{" "}
            {turnLatency(hover.turn) === null ? (
              <span style={{ color: "var(--text-dim)" }}>no timing data</span>
            ) : (
              <span style={{ color: latColor(turnLatency(hover.turn) as number) }}>
                {((turnLatency(hover.turn) as number) / 1000).toFixed(2)}s
              </span>
            )}
          </div>
          {hover.turn.transcript && (
            <div style={{ color: "var(--text-dim)", marginBottom: 3 }}>
              “{hover.turn.transcript.slice(0, 48)}{hover.turn.transcript.length > 48 ? "…" : ""}”
            </div>
          )}
          {Object.entries(hover.turn.stageMs)
            .filter(([, v]) => v > 0)
            .map(([k, v]) => (
              <div key={k} style={{ display: "flex", justifyContent: "space-between", color: "var(--text-dim)" }}>
                <span>{k.toUpperCase()}</span>
                <span>{(v / 1000).toFixed(2)}s</span>
              </div>
            ))}
        </div>
      )}

      {/* legend */}
      <div
        className="mono"
        style={{ position: "absolute", right: 12, top: 3, fontSize: 8, color: "var(--text-dim)", display: "flex", gap: 8 }}
      >
        <span><span style={{ color: "var(--ok)" }}>▮</span> &lt;2s</span>
        <span><span style={{ color: "var(--warn)" }}>▮</span> &lt;5s</span>
        <span><span style={{ color: "var(--alert)" }}>▮</span> ≥5s</span>
        <span>◆ text</span>
        <span style={{ opacity: 0.6 }}>▯ no timing</span>
        <span style={{ color: online ? "var(--ok)" : "var(--alert)" }}>
          {phase}
        </span>
      </div>
    </div>
  );
}
