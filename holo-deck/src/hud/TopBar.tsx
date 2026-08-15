/**
 * TopBar — MOONLIGHT OS + boot hash, clock, MODE chip, persona nameplate (§5).
 * Upgraded: prominent central mode readout (primary JARVIS signal), signal tiers,
 * tabular clock, data-tick on mode change.
 */
import { useEffect, useState } from "react";
import { useEngine, PERSONA_TOKENS } from "../store/useEngine";
import { useDataTick } from "./primitives";

const BOOT_HASH = "3f616a7"; // last engine commit — wake UX fix

function formatUptime(s: number): string {
  if (s < 60) return `${Math.round(s)}s`;
  if (s < 3600) return `${Math.floor(s / 60)}m`;
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  return `${h}h${m.toString().padStart(2, "0")}`;
}

const MODE_META: Record<string, { label: string; color: string }> = {
  idle: { label: "STANDBY", color: "var(--text-dim)" },
  listening: { label: "LISTENING", color: "#60a5fa" },
  thinking: { label: "PROCESSING", color: "var(--warn)" },
  talking: { label: "RESPONDING", color: "var(--ok)" },
};

function useClock() {
  const [t, setT] = useState(() => new Date());
  useEffect(() => {
    const iv = setInterval(() => setT(new Date()), 1000);
    return () => clearInterval(iv);
  }, []);
  return t;
}

export default function TopBar() {
  const persona = useEngine((s) => s.persona);
  const conn = useEngine((s) => s.conn);
  const mode = useEngine((s) => s.mode);
  const toggles = useEngine((s) => s.toggles);
  const engineUp = useEngine((s) => s.engineUp);
  const engineUptimeS = useEngine((s) => s.engineUptimeS);
  const clock = useClock();
  const tok = PERSONA_TOKENS[persona];
  const modeTick = useDataTick(mode, [mode]);

  const llmProvider = String(toggles?.llm ?? "cloud");
  const modeChip =
    llmProvider === "local" ? "LOCAL" : llmProvider === "both" ? "BOTH" : "OMNI";

  const hh = clock.toLocaleTimeString("en-GB", { hour12: false });
  const dd = clock
    .toLocaleDateString("en-GB", { day: "2-digit", month: "short" })
    .toUpperCase();

  const mm = MODE_META[mode] ?? MODE_META.idle;

  return (
    <div
      style={{
        display: "flex",
        alignItems: "center",
        justifyContent: "space-between",
        padding: "8px 16px",
        borderBottom: "1px solid var(--panel-border)",
        background: "linear-gradient(180deg, rgba(8,12,22,0.9), rgba(8,12,22,0.4))",
        zIndex: 20,
      }}
    >
      {/* left: OS + hash + link (tier 2/3 — context, not mission-critical) */}
      <div style={{ display: "flex", alignItems: "baseline", gap: 12, minWidth: 260 }}>
        <span
          className="text-glow"
          style={{
            fontFamily: "var(--font-head)",
            fontSize: 15,
            letterSpacing: "0.3em",
            color: "var(--highlight)",
          }}
        >
          MOONLIGHT OS
        </span>
        <span className="data t3" style={{ fontSize: 10 }}>
          v0.4 · {BOOT_HASH}
        </span>
        <span
          className="data"
          style={{
            fontSize: 9,
            color: conn === "ws" ? "var(--ok)" : conn === "sse" ? "var(--warn)" : "var(--alert)",
            letterSpacing: "0.15em",
          }}
        >
          ● {conn.toUpperCase()}
        </span>
        <span
          className="data tabular t3"
          style={{ fontSize: 9, color: engineUp ? undefined : "var(--alert)" }}
          title="engine uptime"
        >
          {engineUp && engineUptimeS != null
            ? `ENG ${formatUptime(engineUptimeS)}`
            : engineUp
              ? "ENG —"
              : "ENG DOWN"}
        </span>
      </div>

      {/* center: MODE — the primary signal (tier 1, prominent) */}
      <div style={{ display: "flex", alignItems: "center", gap: 18 }}>
        <span className="data t3" style={{ fontSize: 11 }}>
          {dd}
        </span>
        <span className="data-big tabular" style={{ fontSize: 16, letterSpacing: "0.12em" }}>
          {hh}
        </span>
        <div
          className={mode !== "idle" ? "mode-pulse" : undefined}
          style={{
            display: "flex",
            alignItems: "center",
            gap: 8,
            padding: "4px 14px",
            border: `1px solid ${mm.color}55`,
            clipPath:
              "polygon(8px 0, 100% 0, 100% calc(100% - 8px), calc(100% - 8px) 100%, 0 100%, 0 8px)",
            background: `color-mix(in srgb, ${mm.color} 8%, transparent)`,
          }}
        >
          <span
            className={modeTick ? "data-tick" : undefined}
            style={{
              fontFamily: "var(--font-head)",
              fontSize: 13,
              letterSpacing: "0.28em",
              color: mm.color,
            }}
          >
            {mm.label}
          </span>
        </div>
        <span
          className="holo-btn active"
          style={{ padding: "3px 10px", fontSize: 9, cursor: "default" }}
        >
          {modeChip}
        </span>
      </div>

      {/* right: persona nameplate (tier 1 — identity) */}
      <div style={{ textAlign: "right", minWidth: 260 }}>
        <div
          className="text-glow"
          style={{
            fontFamily: "var(--font-head)",
            fontSize: 14,
            letterSpacing: "0.25em",
            color: tok.primary,
          }}
        >
          {tok.name}
        </div>
        <div className="mlabel t2" style={{ marginTop: 2 }}>
          WAKE: {tok.wakePhrase}
        </div>
        <div
          style={{
            height: 2,
            width: "100%",
            marginTop: 4,
            background: `linear-gradient(90deg, transparent, ${tok.primary}, transparent)`,
            boxShadow: `0 0 8px ${tok.primary}`,
          }}
        />
      </div>
    </div>
  );
}
