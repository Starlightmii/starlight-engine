/**
 * HOLO-DECK — root layout (§3): top bar, center canvas, side panels, bottom bar.
 * P1: boot + top bar + live event proof. Scene/HUD panels land in P2–P5.
 */
import { useEffect } from "react";
import { useEngine } from "./store/useEngine";
import { startEngineSocket, stopEngineSocket } from "./net/engineSocket";
import BootSequence from "./hud/BootSequence";
import TopBar from "./hud/TopBar";

function EventProof() {
  // P1 acceptance proof: live events landing in the store
  const events = useEngine((s) => s.events);
  const conn = useEngine((s) => s.conn);
  const persona = useEngine((s) => s.persona);
  const mode = useEngine((s) => s.mode);
  const wake = useEngine((s) => s.wake);

  return (
    <div
      style={{
        position: "absolute",
        left: "50%",
        top: "50%",
        transform: "translate(-50%, -50%)",
        width: "min(560px, 80vw)",
      }}
      className="holo-panel glow-border"
    >
      <div className="mlabel" style={{ color: "var(--primary)", marginBottom: 10 }}>
        ▸ EVENT BUS LIVE — {conn.toUpperCase()}
      </div>
      <div className="data" style={{ fontSize: 11, lineHeight: 1.7, color: "var(--text-dim)" }}>
        persona=<span style={{ color: "var(--highlight)" }}>{persona}</span> · mode=
        <span style={{ color: "var(--highlight)" }}>{mode}</span> · wake m=
        {wake.scores.moonlight?.toFixed(3)} z=
        {wake.scores.zero_two?.toFixed(3)} · rms={wake.rms.toFixed(4)}
      </div>
      <div
        style={{
          marginTop: 10,
          height: 180,
          overflowY: "auto",
          display: "flex",
          flexDirection: "column-reverse",
        }}
      >
        <div>
          {events.slice(-14).map((e, i) => (
            <div key={i} className="data" style={{ fontSize: 10, lineHeight: 1.8, opacity: 0.85 }}>
              <span style={{ color: "var(--text-dim)" }}>
                {new Date(e.ts * 1000).toLocaleTimeString("en-GB", { hour12: false })}
              </span>{" "}
              <span style={{ color: "var(--primary)" }}>{e.event}</span>{" "}
              <span style={{ color: "var(--text-dim)" }}>
                {JSON.stringify(Object.fromEntries(Object.entries(e).filter(([k]) => !["event", "ts"].includes(k)))).slice(0, 90)}
              </span>
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}

export default function App() {
  const persona = useEngine((s) => s.persona);
  const booted = useEngine((s) => s.booted);

  // persona → CSS var theme swap (<300ms crossfade via CSS transition)
  useEffect(() => {
    document.documentElement.setAttribute("data-persona", persona);
  }, [persona]);

  useEffect(() => {
    startEngineSocket();
    return () => stopEngineSocket();
  }, []);

  return (
    <div style={{ width: "100%", height: "100%", display: "flex", flexDirection: "column" }}>
      <BootSequence />
      <TopBar />
      <div style={{ flex: 1, position: "relative" }}>
        {!booted ? null : <EventProof />}
      </div>
      <div className="scanlines" />
      <div className="vignette" />
    </div>
  );
}
