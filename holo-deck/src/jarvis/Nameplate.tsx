/**
 * Nameplate — top-left floating shard: persona name + wake phrase (§3).
 */
import { useEngine, PERSONA_TOKENS } from "../store/useEngine";
import Shard from "./Shard";

export default function Nameplate() {
  const persona = useEngine((s) => s.persona);
  const conn = useEngine((s) => s.conn);
  const tok = PERSONA_TOKENS[persona];

  return (
    <div style={{ position: "absolute", top: 20, left: 24, zIndex: 12 }}>
      <Shard>
        <div
          className="text-glow"
          style={{
            fontFamily: "var(--font-head)",
            fontSize: 16,
            fontWeight: 700,
            letterSpacing: "0.32em",
            color: tok.primary,
            lineHeight: 1,
          }}
        >
          {tok.name}
        </div>
        <div
          style={{
            marginTop: 6,
            fontFamily: "var(--font-body)",
            fontSize: 11,
            fontWeight: 500,
            letterSpacing: "0.2em",
            color: "var(--text-dim)",
            textTransform: "uppercase",
          }}
        >
          wake: {tok.wakePhrase}
        </div>
        <div
          style={{
            marginTop: 5,
            display: "flex",
            alignItems: "center",
            gap: 6,
            fontFamily: "var(--font-mono)",
            fontSize: 9,
            letterSpacing: "0.18em",
            color: conn === "ws" ? "var(--ok)" : conn === "sse" ? "var(--warn)" : "var(--alert)",
          }}
        >
          <span
            className="dot-breathe"
            style={{
              width: 5,
              height: 5,
              borderRadius: "50%",
              background: "currentColor",
              boxShadow: "0 0 6px currentColor",
            }}
          />
          LINK {conn.toUpperCase()}
        </div>
      </Shard>
    </div>
  );
}
