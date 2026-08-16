/**
 * HOLO-DECK — root layout (§3): top bar, center 3D canvas, left vitals+wake,
 * right transcript+ticker+latency, bottom controls. CSS scanlines+vignette.
 * P5: ASCII auto-switch (GPU>85% for 10s OR ResourceModeChanged gaming),
 * manual override via V/A/D keys.
 */
import { useEffect, useRef, useState } from "react";
import { useEngine, type UiMode } from "./store/useEngine";
import { startEngineSocket, stopEngineSocket } from "./net/engineSocket";
import BootSequence from "./hud/BootSequence";
import TopBar from "./hud/TopBar";
import VitalsPanel from "./hud/VitalsPanel";
import WakeMeter from "./hud/WakeMeter";
import TranscriptPanel from "./hud/TranscriptPanel";
import EventTicker from "./hud/EventTicker";
import LatencyPanel from "./hud/LatencyPanel";
import ControlsBar from "./hud/ControlsBar";
import SettingsDrawer from "./hud/SettingsDrawer";
import MemoryPanel from "./hud/MemoryPanel";
import StageRail from "./hud/StageRail";
import EmotionPanel from "./hud/EmotionPanel";
import ViewportFrame from "./hud/ViewportFrame";
import Reticle from "./hud/Reticle";
import HelpOverlay from "./hud/HelpOverlay";
import OfflineBanner from "./hud/OfflineBanner";
import HeroStatus from "./hud/HeroStatus";
import HoloCanvas from "./three/HoloCanvas";
import WakeFlash from "./three/WakeFlash";
import AsciiAvatar from "./ascii/AsciiAvatar";

const SIDE_W = 250;

/**
 * Auto ASCII switch (§6): GPU util > 85% sustained 10s OR gaming resource mode
 * → ASCII; recover to HOLO when cool (<70% for 5s) and no gaming mode.
 * Manual V/A/D selection pins the mode until the user changes it again.
 */
function useAutoAscii() {
  const manualRef = useRef<UiMode | null>(null); // last manual pick
  const hotSince = useRef<number | null>(null);
  const coolSince = useRef<number | null>(null);

  useEffect(() => {
    const iv = setInterval(() => {
      const s = useEngine.getState();
      const util = s.resources?.gpu?.util ?? 0;
      const gaming = s.resourceMode === "gaming";
      const now = Date.now();

      // track manual picks (uiMode changed outside this hook is manual)
      // — we detect manual via a store flag set by the keyboard handler

      if (util > 85 || gaming) {
        hotSince.current ??= now;
        coolSince.current = null;
        if (now - hotSince.current > 10000 || gaming) {
          if (s.uiMode !== "ASCII") s.setUiMode("ASCII");
        }
      } else {
        hotSince.current = null;
        if (util < 70) {
          coolSince.current ??= now;
          // recover after 5s cool, only if we auto-switched (no manual pin)
          if (now - coolSince.current > 5000 && s.uiMode === "ASCII" && manualRef.current !== "ASCII") {
            s.setUiMode("HOLO");
          }
        } else {
          coolSince.current = null;
        }
      }
    }, 1000);
    return () => clearInterval(iv);
  }, []);

  return manualRef;
}

export default function App() {
  const persona = useEngine((s) => s.persona);
  const booted = useEngine((s) => s.booted);
  const uiMode = useEngine((s) => s.uiMode);
  const manualRef = useAutoAscii();
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [memoryOpen, setMemoryOpen] = useState(false);
  const [helpOpen, setHelpOpen] = useState(false);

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

  // keyboard: V=HOLO A=ASCII D=DEBUG · ?=help · Esc=close overlays (§5)
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.target instanceof HTMLInputElement) return;
      const k = e.key.toLowerCase();
      const map: Record<string, UiMode> = { v: "HOLO", a: "ASCII", d: "DEBUG" };
      if (map[k]) {
        manualRef.current = map[k];
        useEngine.getState().setUiMode(map[k]);
      } else if (e.key === "?") {
        setHelpOpen((v) => !v);
      } else if (e.key === "Escape") {
        setHelpOpen(false);
        setSettingsOpen(false);
        setMemoryOpen(false);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [manualRef]);

  const showAscii = uiMode === "ASCII";
  const showDebug = uiMode === "DEBUG";

  return (
    <div style={{ width: "100%", height: "100%", display: "flex", flexDirection: "column" }}>
      <div className="holo-grid-bg" />
      <div className="holo-core-glow" />
      <BootSequence />
      <TopBar />

      <div style={{ flex: 1, position: "relative", minHeight: 0 }}>
        {/* center: 3D scene (dimmed in ASCII mode for instant recovery) */}
        {booted && <HoloCanvas dimmed={showAscii} />}
        {showAscii && <AsciiAvatar />}
        <WakeFlash />
        {!showAscii && <StageRail />}
        {!showAscii && <ViewportFrame />}
        {!showAscii && <Reticle />}
        {!showAscii && <HeroStatus />}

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
          <div style={{ pointerEvents: "auto" }}><EmotionPanel /></div>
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

        {/* DEBUG overlay: raw store dump */}
        {showDebug && <DebugOverlay />}
      </div>

      <ControlsBar
        onSettings={() => setSettingsOpen((v) => !v)}
        onMemory={() => setMemoryOpen((v) => !v)}
        onHelp={() => setHelpOpen((v) => !v)}
      />
      <SettingsDrawer open={settingsOpen} onClose={() => setSettingsOpen(false)} />
      <MemoryPanel open={memoryOpen} onClose={() => setMemoryOpen(false)} />
      {helpOpen && <HelpOverlay onClose={() => setHelpOpen(false)} />}
      <OfflineBanner />
      <div className="scanlines" />
      <div className="vignette" />
    </div>
  );
}

function DebugOverlay() {
  const s = useEngine();
  return (
    <pre
      className="data"
      style={{
        position: "absolute",
        left: SIDE_W + 24,
        top: 12,
        right: SIDE_W + 44,
        bottom: 12,
        overflow: "auto",
        fontSize: 9,
        lineHeight: 1.5,
        color: "var(--ok)",
        background: "rgba(0,0,0,0.75)",
        padding: 10,
        zIndex: 15,
        pointerEvents: "auto",
      }}
    >
      {JSON.stringify(
        {
          conn: s.conn,
          persona: s.persona,
          mode: s.mode,
          audioLevel: s.audioLevel,
          micRms: s.micRms,
          wake: s.wake,
          transcript: s.transcript,
          latency: s.latency,
          resources: s.resources,
          avatar: s.avatar,
          events: s.events.slice(-8),
        },
        null,
        1
      )}
    </pre>
  );
}
