/**
 * TopBar — MOONLIGHT OS v0.4 + boot hash, clock, MODE chip, persona nameplate (§5).
 */
import { useEffect, useState } from "react";
import { useEngine, PERSONA_TOKENS } from "../store/useEngine";

const BOOT_HASH = "3f616a7"; // last engine commit — wake UX fix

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
        padding: "8px 16px",
        borderBottom: "1px solid var(--panel-border)",
        background: "linear-gradient(180deg, rgba(8,12,22,0.9), rgba(8,12,22,0.4))",
        zIndex: 20,
      }}
    >
      {/* left: OS + hash */}
      <div style={{ display: "flex", alignItems: "baseline", gap: 12 }}>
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
        <span className="data" style={{ color: "var(--text-dim)", fontSize: 10 }}>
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
      </div>

      {/* center: clock + mode chip */}
      <div style={{ display: "flex", alignItems: "center", gap: 16 }}>
        <span className="data" style={{ fontSize: 11, color: "var(--text-dim)" }}>
          {dd}
        </span>
        <span
          className="data-big"
          style={{ fontSize: 16, letterSpacing: "0.12em" }}
        >
          {hh}
        </span>
        <span
          className="holo-btn active"
          style={{ padding: "3px 10px", fontSize: 9, cursor: "default" }}
        >
          MODE: {modeChip}
        </span>
        <span className="mlabel" style={{ color: "var(--primary)" }}>
          {mode.toUpperCase()}
        </span>
      </div>

      {/* right: persona nameplate */}
      <div style={{ textAlign: "right" }}>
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
        <div className="mlabel" style={{ marginTop: 2 }}>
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
