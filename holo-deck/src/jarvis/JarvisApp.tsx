/**
 * JarvisApp — the JARVIS radial interface (default view).
 * Layout is RADIAL around the central core: floating glass shards at the
 * edges, no rectangular panels as primary layout, no opaque fills (§0, §3).
 * ?mode=mechanic keeps the old TUI for debugging (App.tsx branch).
 */
import { useEffect, useState } from "react";
import { useEngine } from "../store/useEngine";
import HoloCanvas from "../three/HoloCanvas";
import WakeFlash from "../three/WakeFlash";
import AsciiAvatar from "../ascii/AsciiAvatar";
import JarvisBoot from "./JarvisBoot";
import CircularTranscript from "./CircularTranscript";
import ModeStatus from "./ModeStatus";
import Nameplate from "./Nameplate";
import ClockMode from "./ClockMode";
import VramArc from "./VramArc";
import LatencyReadout from "./LatencyReadout";
import EventStream from "./EventStream";
import MicTestRing from "./MicTestRing";
import CoreHint from "./CoreHint";
import SettingsDrawer from "../hud/SettingsDrawer";
import MemoryPanel from "../hud/MemoryPanel";
import HelpOverlay from "../hud/HelpOverlay";
import OfflineBanner from "../hud/OfflineBanner";
import { postToggle, sendWsCommand } from "../net/engineSocket";

/** Tiny floating control cluster — bottom center, angular holo chips. */
function ControlCluster({
  onSettings,
  onMemory,
  onHelp,
}: {
  onSettings: () => void;
  onMemory: () => void;
  onHelp: () => void;
}) {
  const persona = useEngine((s) => s.persona);
  return (
    <div
      style={{
        position: "absolute",
        bottom: 20,
        left: "50%",
        transform: "translateX(-50%)",
        zIndex: 13,
        display: "flex",
        gap: 8,
        alignItems: "center",
      }}
    >
      <button
        className="holo-btn"
        style={{ color: "var(--alert)", borderColor: "rgba(239,68,68,0.35)" }}
        onClick={() => sendWsCommand({ type: "stop_tts" })}
      >
        STOP
      </button>
      <button
        className="holo-btn"
        onClick={() =>
          sendWsCommand({ type: "force_persona", persona: persona === "moonlight" ? "zero_two" : "moonlight" })
        }
      >
        PERSONA ⇄
      </button>
      <button
        className="holo-btn"
        onClick={() => useEngine.getState().startMicTest()}
      >
        MIC TEST
      </button>
      <button className="holo-btn" onClick={() => postToggle("providers.llm", "local")}>
        LOCAL
      </button>
      <button className="holo-btn" onClick={() => postToggle("providers.llm", "cloud_omni")}>
        OMNI
      </button>
      <span style={{ width: 8 }} />
      <button className="holo-btn" onClick={onMemory}>MEMORY</button>
      <button className="holo-btn" onClick={onSettings}>SETTINGS</button>
      <button className="holo-btn" onClick={onHelp}>?</button>
    </div>
  );
}

export default function JarvisApp() {
  const persona = useEngine((s) => s.persona);
  const booted = useEngine((s) => s.booted);
  const uiMode = useEngine((s) => s.uiMode);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [memoryOpen, setMemoryOpen] = useState(false);
  const [helpOpen, setHelpOpen] = useState(false);

  // persona → CSS var theme swap (<300ms crossfade)
  useEffect(() => {
    document.documentElement.setAttribute("data-persona", persona);
  }, [persona]);

  // keyboard: ?=help · Esc=close overlays · D=debug overlay
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.target instanceof HTMLInputElement) return;
      if (e.key === "?") setHelpOpen((v) => !v);
      else if (e.key === "Escape") {
        setHelpOpen(false);
        setSettingsOpen(false);
        setMemoryOpen(false);
      } else if (e.key.toLowerCase() === "d") {
        useEngine.getState().setUiMode(useEngine.getState().uiMode === "DEBUG" ? "HOLO" : "DEBUG");
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  const showAscii = uiMode === "ASCII";
  const showDebug = uiMode === "DEBUG";

  return (
    <div style={{ width: "100%", height: "100%", position: "relative" }}>
      <div className="holo-grid-bg" />
      <div className="holo-core-glow" />
      <JarvisBoot />

      {/* the being */}
      {booted && <HoloCanvas dimmed={showAscii} />}
      {showAscii && <AsciiAvatar />}
      <WakeFlash />

      {/* radial HUD — floating shards, no boxes */}
      {booted && !showAscii && (
        <>
          <CircularTranscript />
          <ModeStatus />
          <Nameplate />
          <ClockMode />
          <VramArc />
          <LatencyReadout />
          <EventStream />
          <MicTestRing />
          <CoreHint />
          <ControlCluster
            onSettings={() => setSettingsOpen((v) => !v)}
            onMemory={() => setMemoryOpen((v) => !v)}
            onHelp={() => setHelpOpen((v) => !v)}
          />
        </>
      )}

      {showDebug && <DebugDump />}

      <SettingsDrawer open={settingsOpen} onClose={() => setSettingsOpen(false)} />
      <MemoryPanel open={memoryOpen} onClose={() => setMemoryOpen(false)} />
      {helpOpen && <HelpOverlay onClose={() => setHelpOpen(false)} />}
      <OfflineBanner />

      {/* overlays: scanlines + vignette + chromatic aberration (§0) */}
      <div className="chromatic" />
      <div className="scanlines" />
      <div className="vignette" />
    </div>
  );
}

/** Minimal debug dump for D key (mechanic's full overlay lives in the TUI). */
function DebugDump() {
  const s = useEngine();
  return (
    <pre
      className="data"
      style={{
        position: "absolute",
        left: "50%",
        top: 90,
        transform: "translateX(-50%)",
        width: "min(680px, 80vw)",
        maxHeight: "60vh",
        overflow: "auto",
        fontSize: 10,
        lineHeight: 1.5,
        color: "var(--ok)",
        background: "rgba(2, 4, 10, 0.8)",
        border: "1px solid var(--panel-border)",
        padding: 12,
        zIndex: 15,
      }}
    >
      {JSON.stringify(
        {
          conn: s.conn,
          persona: s.persona,
          mode: s.mode,
          audioLevel: s.audioLevel,
          wake: s.wake,
          transcript: s.transcript,
          latency: s.latency,
          events: s.events.slice(-8),
        },
        null,
        1
      )}
    </pre>
  );
}
