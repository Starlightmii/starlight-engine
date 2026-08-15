/**
 * HOLO-DECK — root layout (§3): top bar, center canvas, side panels, bottom bar.
 * P1: boot + top bar + live event proof. Scene/HUD panels land in P2–P5.
 */
import { useEffect } from "react";
import { useEngine } from "./store/useEngine";
import { startEngineSocket, stopEngineSocket } from "./net/engineSocket";
import BootSequence from "./hud/BootSequence";
import TopBar from "./hud/TopBar";
import HoloCanvas from "./three/HoloCanvas";
import WakeFlash from "./three/WakeFlash";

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
      <div style={{ flex: 1, position: "relative" }}>
        {booted && <HoloCanvas />}
        <WakeFlash />
      </div>
      <div className="scanlines" />
      <div className="vignette" />
    </div>
  );
}
