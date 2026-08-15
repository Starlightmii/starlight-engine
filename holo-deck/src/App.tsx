/**
 * HOLO-DECK — root layout (§3): top bar, center 3D canvas, left vitals+wake,
 * right transcript+ticker+latency, bottom controls. CSS scanlines+vignette.
 */
import { useEffect } from "react";
import { useEngine } from "./store/useEngine";
import { startEngineSocket, stopEngineSocket } from "./net/engineSocket";
import BootSequence from "./hud/BootSequence";
import TopBar from "./hud/TopBar";
import VitalsPanel from "./hud/VitalsPanel";
import WakeMeter from "./hud/WakeMeter";
import TranscriptPanel from "./hud/TranscriptPanel";
import EventTicker from "./hud/EventTicker";
import LatencyPanel from "./hud/LatencyPanel";
import HoloCanvas from "./three/HoloCanvas";
import WakeFlash from "./three/WakeFlash";

const SIDE_W = 250;

export default function App() {
  const persona = useEngine((s) => s.persona);
  const booted = useEngine((s) => s.booted);

  // persona → CSS var theme swap (<300ms crossfade via CSS transition)
  useEffect(() => {
    document.documentElement.setAttribute("data-persona", persona);
  }, [persona]);

  useEffect(() => {
    startEngineSocket();
    // debug hook — lets verification scripts / DEBUG mode poke the store
    (window as unknown as Record<string, unknown>).__holo = useEngine;
    return () => stopEngineSocket();
  }, []);

  return (
    <div style={{ width: "100%", height: "100%", display: "flex", flexDirection: "column" }}>
      <BootSequence />
      <TopBar />

      <div style={{ flex: 1, position: "relative", minHeight: 0 }}>
        {/* center: 3D scene */}
        {booted && <HoloCanvas />}
        <WakeFlash />

        {/* left column: Vitals + WakeMeter */}
        <div
          style={{
            position: "absolute",
            left: 12,
            top: 12,
            bottom: 12,
            width: SIDE_W,
            display: "flex",
            flexDirection: "column",
            gap: 10,
            zIndex: 10,
            pointerEvents: "none",
          }}
        >
          <div style={{ pointerEvents: "auto" }}><VitalsPanel /></div>
          <div style={{ pointerEvents: "auto" }}><WakeMeter /></div>
        </div>

        {/* right column: Transcript + Ticker + Latency */}
        <div
          style={{
            position: "absolute",
            right: 12,
            top: 12,
            bottom: 12,
            width: SIDE_W + 30,
            display: "flex",
            flexDirection: "column",
            gap: 10,
            zIndex: 10,
            minHeight: 0,
            pointerEvents: "none",
          }}
        >
          <div style={{ pointerEvents: "auto" }}><TranscriptPanel /></div>
          <div style={{ flex: 1, minHeight: 0, display: "flex", pointerEvents: "auto" }}>
            <EventTicker />
          </div>
          <div style={{ pointerEvents: "auto" }}><LatencyPanel /></div>
        </div>
      </div>

      <div className="scanlines" />
      <div className="vignette" />
    </div>
  );
}
