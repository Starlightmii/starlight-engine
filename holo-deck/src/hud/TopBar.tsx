/**
 * TopBar — MOONLIGHT OS + boot hash, clock, MODE chip, persona nameplate (§5).
 * Upgraded: prominent central mode readout (primary JARVIS signal), signal tiers,
 * tabular clock, data-tick on mode change.
 */
import { useEffect, useState } from "react";
import { useEngine, PERSONA_TOKENS } from "../store/useEngine";

const BOOT_HASH = "3f616a7"; // last engine commit — wake UX fix

function formatUptime(s: number): string {
  if (s < 60) return `${Math.round(s)}s`;
  if (s < 3600) return `${Math.floor(s / 60)}m`;
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  return `${h}h${m.toString().padStart(2, "0")}`;
}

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
  const toggles = useEngine((s) => s.toggles);
  const engineUp = useEngine((s) => s.engineUp);
  const engineUptimeS = useEngine((s) => s.engineUptimeS);
  const clock = useClock();
  const tok = PERSONA_TOKENS[persona];

  const llmProvider = String(toggles?.llm ?? "cloud");
  const modeChip =
    llmProvider === "local" ? "LOCAL" : llmProvider === "both" ? "BOTH" : "OMNI";

  const hh = clock.toLocaleTimeString("en-GB", { hour12: false });
  const dd = clock
    .toLocaleDateString("en-GB", { day: "2-digit", month: "short" })
    .toUpperCase();

  return (
    <div
      style={{
        display: "flex",
        alignItems: "center",
        justifyContent: "space-between",
        padding: "12px 20px",
        borderBottom: "1px solid var(--panel-border)",
        background: "rgba(10, 12, 18, 0.5)",
        backdropFilter: "blur(16px)",
        zIndex: 20,
      }}
    >
      {/* left: OS + hash + link */}
      <div style={{ display: "flex", alignItems: "center", gap: 14, minWidth: 260 }}>
        <span
          style={{
            fontFamily: "var(--font-head)",
            fontSize: 14,
            fontWeight: 700,
            letterSpacing: "0.14em",
            color: "var(--text)",
          }}
        >
          MOONLIGHT OS
        </span>
        <span className="data t3" style={{ fontSize: 10 }}>
          v0.4 · {BOOT_HASH}
        </span>
        <span
          style={{
            display: "inline-flex",
            alignItems: "center",
            gap: 5,
            fontSize: 10,
            fontWeight: 600,
            letterSpacing: "0.08em",
            color: conn === "ws" ? "var(--ok)" : conn === "sse" ? "var(--warn)" : "var(--alert)",
          }}
        >
          <span
            className="dot-breathe"
            style={{
              width: 6,
              height: 6,
              borderRadius: "50%",
              background: "currentColor",
              boxShadow: "0 0 6px currentColor",
            }}
          />
          {conn.toUpperCase()}
        </span>
        <span
          className="data tabular t3"
          style={{ fontSize: 10, color: engineUp ? undefined : "var(--alert)" }}
          title="engine uptime"
        >
          {engineUp && engineUptimeS != null
            ? `ENG ${formatUptime(engineUptimeS)}`
            : engineUp
              ? "ENG —"
              : "ENG DOWN"}
        </span>
      </div>

      {/* center: clock + LLM chip */}
      <div style={{ display: "flex", alignItems: "center", gap: 16 }}>
        <span className="data t3" style={{ fontSize: 11 }}>
          {dd}
        </span>
        <span className="data-big tabular" style={{ fontSize: 18, letterSpacing: "0.06em", color: "var(--text)" }}>
          {hh}
        </span>
        <span
          className="holo-btn active"
          style={{ padding: "4px 12px", fontSize: 10, cursor: "default" }}
        >
          {modeChip}
        </span>
      </div>

      {/* right: persona nameplate */}
      <div style={{ textAlign: "right", minWidth: 260 }}>
        <div
          style={{
            fontFamily: "var(--font-head)",
            fontSize: 14,
            fontWeight: 700,
            letterSpacing: "0.12em",
            color: tok.primary,
          }}
        >
          {tok.name}
        </div>
        <div className="mlabel t2" style={{ marginTop: 3 }}>
          WAKE: {tok.wakePhrase}
        </div>
        <div
          style={{
            height: 2,
            borderRadius: 999,
            width: "100%",
            marginTop: 6,
            background: `linear-gradient(90deg, transparent, ${tok.primary}, transparent)`,
            opacity: 0.7,
          }}
        />
      </div>
    </div>
  );
}
