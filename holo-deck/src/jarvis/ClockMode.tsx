/**
 * ClockMode — top-right floating shard: clock + LLM mode chip (§3).
 */
import { useEffect, useState } from "react";
import { useEngine } from "../store/useEngine";
import Shard from "./Shard";

function useClock() {
  const [t, setT] = useState(() => new Date());
  useEffect(() => {
    const iv = setInterval(() => setT(new Date()), 1000);
    return () => clearInterval(iv);
  }, []);
  return t;
}

export default function ClockMode() {
  const clock = useClock();
  const toggles = useEngine((s) => s.toggles);
  const llm = String(toggles?.llm ?? "cloud_omni");
  const chip = llm === "local" ? "LOCAL" : llm === "both" ? "BOTH" : "OMNI";

  const hh = clock.toLocaleTimeString("en-GB", { hour12: false });

  return (
    <div style={{ position: "absolute", top: 20, right: 24, zIndex: 12, textAlign: "right" }}>
      <Shard>
        <div
          className="data-big tabular text-glow"
          style={{ fontSize: 24, letterSpacing: "0.14em", lineHeight: 1, color: "var(--highlight)" }}
        >
          {hh}
        </div>
        <div
          style={{
            marginTop: 7,
            display: "flex",
            justifyContent: "flex-end",
            alignItems: "center",
            gap: 8,
          }}
        >
          <span
            className="mlabel"
            style={{ fontSize: 9, color: "var(--text-faint)" }}
          >
            CORE
          </span>
          <span
            className="holo-btn active breathe"
            style={{
              padding: "2px 10px",
              fontSize: 10,
              cursor: "default",
              fontFamily: "var(--font-head)",
              letterSpacing: "0.22em",
            }}
          >
            {chip}
          </span>
        </div>
      </Shard>
    </div>
  );
}
