import { useEffect, useState } from "react";
import { useHolo, startMouthTicker, stopMouthTicker, startMock } from "./store";
import { startConnections } from "./connections";
import { PersonaNameplate, Vitals, WakeMeter, Transcript, EventTicker, Latency } from "./panels";
import { HoloScene } from "./scene";
import "./styles.css";

// P1 = shell + panels; P2 adds the 3D core/rings; P3 waveform+ripples live in
// the same scene; P4 adds ASCII mode + auto-switch; P5 boot polish.
export default function App() {
  const online = useHolo((s) => s.online);
  const [booted, setBooted] = useState(false);

  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    const mock = params.get("mock") === "1";
    if (mock) {
      startMock(); // hermetic: no engine needed
    } else {
      startConnections(); // SSE + GET polls — read-only
    }
    startMouthTicker();
    const t = setTimeout(() => setBooted(true), 900); // boot fade (P5 polishes)
    return () => { clearTimeout(t); stopMouthTicker(); };
  }, []);

  return (
    <div style={{ position: "relative", width: "100%", height: "100%" }}>
      {/* 3D scene (P2/P3): core + rings + waveform + ripples */}
      <HoloScene />
      <div style={{ position: "absolute", inset: 0, background: "radial-gradient(ellipse at 50% 42%, #0a1018 0%, var(--bg) 70%)", zIndex: -1 }} />

      {/* boot fade */}
      {!booted && (
        <div className="boot">
          <div className="head-font" style={{ fontSize: 22, letterSpacing: "0.5em", color: "var(--moonlight)" }}>
            HOLO-DECK
          </div>
          <div className="mono" style={{ fontSize: 10, color: "var(--text-dim)", letterSpacing: "0.3em" }}>
            {online ? "ENGINE LINK ESTABLISHED" : "ENGINE OFFLINE — RENDERING OBSERVER MODE"}
          </div>
        </div>
      )}

      {/* HUD */}
      <div className="hud">
        <div className="hud-row">
          <Vitals />
          <PersonaNameplate />
          <WakeMeter />
        </div>
        <div className="hud-row" style={{ flex: 1, alignItems: "stretch" }}>
          <EventTicker />
          <div style={{ display: "flex", flexDirection: "column", gap: 10, alignItems: "flex-end" }}>
            <Latency />
            <Transcript />
          </div>
        </div>
        <div className="hud-row" style={{ justifyContent: "center" }}>
          <div className="mono" style={{ fontSize: 9, color: "var(--text-dim)", letterSpacing: "0.25em" }}>
            READ-ONLY ENGINE CLIENT · SSE :8771 {online ? "· LIVE" : "· DISCONNECTED"}
          </div>
        </div>
      </div>

      {/* scanlines + vignette */}
      <div className="fx-overlay" />
    </div>
  );
}
