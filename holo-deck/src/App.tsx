import { useEffect, useState } from "react";
import { useHolo, startMouthTicker, stopMouthTicker, startMock, startObserverHeartbeat } from "./store";
import { startConnections } from "./connections";
import { TopBar, StateCaption, VoicePanel, PerfPanel, BottomPanel, DebugTicker, OptionsPanel, SideTelemetry, WarpCaption, HelpOverlay } from "./panels";
import { VoiceRegistryPanel } from "./voicereg";
import { HoloScene, webglAvailable } from "./scene";
import AsciiAvatar from "./ascii";
import MindGraph from "./mindgraph";
import Boot from "./boot";
import { WebcamPip } from "./pip";
import { useGesture, startConductor, stopConductor } from "./gesture";
import "./styles.css";

/**
 * HOLO-DECK (P7) — the vision layout:
 *   TOP    persona + wake phrase + MODE + STATE pill + LIVE/DEMO + clock
 *   LEFT   VOICE (rms, VAD, wake scores, spectrum, emotion)
 *   CENTER the dotted sphere (DEFAULT) — B shows ascii beside it
 *   RIGHT  PERFORMANCE (gpu/vram/temp + trend + latency + services)
 *   BOTTOM TRANSCRIPT · ACTIVITY (meaningful lines)
 *   G      warp to the MIND GRAPH (GLOBAL); ESC returns
 *   E      raw event stream debug overlay
 */
export default function App() {
  const view = useHolo((s) => s.view);
  const uiVisible = useHolo((s) => s.uiVisible);
  const showCaption = useHolo((s) => s.showCaption);
  const helpOpen = useHolo((s) => s.helpOpen);
  const [booted, setBooted] = useState(false);
  const [debugOpen, setDebugOpen] = useState(false);
  const [toast, setToast] = useState("");

  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    if (params.get("mock") === "1") {
      startMock();
    } else {
      startConnections();
      startObserverHeartbeat(); // P7e: alive observer mode
    }
    // P12: WebGL blocklisted (Firefox AllowWebgl2:false etc.) → the 3D
    // sphere/mindgraph can't exist. Force the 2D-canvas ascii avatar so the
    // app still boots instead of crashing on the renderer ctor.
    if (!webglAvailable()) {
      useHolo.getState().setView("ascii");
    }
    startMouthTicker();
    return () => { stopMouthTicker(); };
  }, []);

  // ── keyboard: V sphere / A ascii / B both / E debug / auto-switch meter ──
  useEffect(() => {
    let frames = 0;
    let winStart = performance.now();
    let lowStreak = 0;
    let lowTierStreak = 0; // P8f: auto-degrade window
    let tierManual = false; // P8f: F pins tier for the session
    // ?noauto=1 — disable auto-ascii/tier fallbacks (headless verification,
    // low-power machines that prefer the 3D scene even at low fps). Same
    // escape hatch the original HUD had (Scene.tsx PerfMonitor).
    const noAuto = new URLSearchParams(window.location.search).has("noauto");

    const onKey = (e: KeyboardEvent) => {
      const tag = (e.target as HTMLElement)?.tagName;
      if (tag === "INPUT" || tag === "TEXTAREA") return;
      const k = e.key.toLowerCase();
      // P11a: a keystroke is her user reaching out — wake her if asleep
      useHolo.getState().markActivity();
      // manual override wins: reset the auto streak
      if (k === "v") { lowStreak = 0; useHolo.getState().setView("sphere"); setToast(""); }
      if (k === "a") { lowStreak = 0; useHolo.getState().setView("ascii"); setToast(""); }
      if (k === "b") { lowStreak = 0; useHolo.getState().setView("both"); setToast(""); }
      if (k === "e") setDebugOpen((d) => !d);
      // P9b: R toggles the voice registry panel (read-only RVC browser)
      if (k === "r") useHolo.getState().setVoicePanelOpen(!useHolo.getState().voicePanelOpen);
      // P8: H hide UI · O options
      if (k === "h") useHolo.getState().setUiVisible(!useHolo.getState().uiVisible);
      if (k === "o") useHolo.getState().setOptionsOpen(!useHolo.getState().optionsOpen);
      // P8b: 1-4 shape morph (pins the shape; LifeState bias yields)
      if (k === "1") useHolo.getState().setShapeLock(0);
      if (k === "2") useHolo.getState().setShapeLock(1);
      if (k === "3") useHolo.getState().setShapeLock(2);
      if (k === "4") useHolo.getState().setShapeLock(3);
      // P8d: C toggles the gesture conductor (camera permission-gated)
      if (k === "c") {
        const gs = useGesture.getState();
        if (gs.state.on) { stopConductor(); }
        else {
          const video = document.querySelector("video");
          if (video) startConductor(video as HTMLVideoElement);
          else gs.set({ on: true, camStatus: "no-cam" });
        }
      }
      // P8e/P8f: F cycle tier · SPACE pause · ? help
      if (k === "f") {
        tierManual = true; // manual pin — auto-tier yields for the session
        const tiers = ["FULL", "MED", "LOW", "TEXT"] as const;
        const cur = useHolo.getState().tier;
        useHolo.getState().setTier(tiers[(tiers.indexOf(cur) + 1) % tiers.length]);
      }
      if (e.key === " ") { e.preventDefault(); useHolo.getState().setPaused(!useHolo.getState().paused); }
      if (e.key === "?") useHolo.getState().setHelpOpen(!useHolo.getState().helpOpen);
      // any non-modifier key closes help
      if (useHolo.getState().helpOpen && e.key !== "?" && e.key.length === 1) {
        useHolo.getState().setHelpOpen(false);
      }
    };
    window.addEventListener("keydown", onKey);

    const meter = window.setInterval(() => {
      const now = performance.now();
      const fps = (frames * 1000) / (now - winStart);
      frames = 0;
      winStart = now;
      useHolo.getState().setFps(Math.round(fps));

      const st = useHolo.getState();
      if (!noAuto && (st.view === "sphere" || st.view === "both")) {
        const gpuHot = (st.vitals.gpuUtil ?? 0) > 85;
        if (fps < 24 || gpuHot) lowStreak++; else lowStreak = 0;
        if (lowStreak >= 3) {
          st.setView("ascii", true);
          setToast("AUTO → ASCII (performance)");
        }
      }

      // P8f: auto-tier — degrade <45 sustained (3 windows), recover >55.
      // Manual F pins for the session. TEXT tier = ascii hub-list stage.
      if (!noAuto && !tierManual && st.tier !== "TEXT") {
        const order = ["FULL", "MED", "LOW"] as const;
        const idx = order.indexOf(st.tier as "FULL" | "MED" | "LOW");
        if (fps < 45) {
          lowTierStreak++;
          if (lowTierStreak >= 3 && idx < order.length - 1) {
            st.setTier(order[idx + 1]);
            setToast(`AUTO TIER → ${order[idx + 1]}`);
            lowTierStreak = 0;
          }
        } else {
          lowTierStreak = 0;
          if (fps > 55 && idx > 0) {
            st.setTier(order[idx - 1]);
            setToast(`AUTO TIER → ${order[idx - 1]} (recovered)`);
          }
        }
      }
      // TEXT tier renders the ascii hub-list (the existing ascii view)
      if (st.tier === "TEXT" && st.view !== "ascii" && !st.autoAscii) {
        st.setView("ascii", true);
        setToast("AUTO → TEXT TIER (ascii)");
      }
    }, 1000);

    let raf = 0;
    const onFrame = () => {
      if (!document.hidden) frames++;
      raf = requestAnimationFrame(onFrame);
    };
    raf = requestAnimationFrame(onFrame);

    return () => {
      window.removeEventListener("keydown", onKey);
      window.clearInterval(meter);
      cancelAnimationFrame(raf);
    };
  }, []);

  // toast auto-clear
  useEffect(() => {
    if (!toast) return;
    const t = setTimeout(() => setToast(""), 2600);
    return () => clearTimeout(t);
  }, [toast]);

  const showSphere = view === "sphere" || view === "both";
  const showAscii = view === "ascii" || view === "both";

  return (
    <main className="deck-shell" aria-label="Holo-deck system monitor">
      {/* center stage */}
      <div style={{ position: "absolute", inset: 0 }}>
        {showSphere && (
          <div id="sphere-stage" style={{ position: "absolute", inset: 0, left: view === "both" ? "0%" : 0, width: view === "both" ? "50%" : "100%" }}>
            <HoloScene />
          </div>
        )}
        {showAscii && (
          <div style={{ position: "absolute", inset: 0, left: view === "both" ? "50%" : 0, width: view === "both" ? "50%" : "100%" }}>
            <AsciiAvatar />
          </div>
        )}
      </div>
      {/* MindGraph layer (GLOBAL view; hidden in PERSONA via uniforms) */}
      <MindGraph />

      {/* state caption under the sphere (option-gated) */}
      {(showSphere || showAscii) && showCaption && <StateCaption />}

      {/* mode toast */}
      {toast && (
        <div className="mono" style={{
          position: "absolute", top: 64, left: "50%", transform: "translateX(-50%)",
          fontSize: 10, letterSpacing: "0.2em", color: "var(--warn)",
          background: "var(--panel)", border: "1px solid var(--glass-border)",
          padding: "4px 10px", borderRadius: 4, zIndex: 25,
        }}>
          {toast}
        </div>
      )}

      {/* boot sequence */}
      {!booted && <Boot onDone={() => { setBooted(true); useHolo.getState().setBooted(true); }} />}

      {/* HUD vision layout (H hides all chrome) */}
      {uiVisible && (
        <div className="hud" aria-label="System telemetry">
          <TopBar />
          <div className="hud-row hud-main">
            <div className="hud-voice"><VoicePanel /></div>
            <div className="hud-spacer" />
            <div className="hud-performance"><PerfPanel /></div>
          </div>
          <BottomPanel />
          <div className="hud-row hud-shortcuts">
            <div className="mono">
              V SPHERE · A ASCII · B BOTH · G MIND · C GESTURE · 1-4 SHAPE · F {useHolo.getState().tier} · O OPTIONS · ? HELP · H HIDE
            </div>
          </div>
        </div>
      )}
      {!uiVisible && (
        <div className="mono" style={{
          position: "absolute", bottom: 14, left: 0, right: 0, textAlign: "center",
          fontSize: 9, color: "var(--text-dim)", letterSpacing: "0.28em", opacity: 0.55,
          pointerEvents: "none",
        }}>
          H SHOW UI
        </div>
      )}

      {/* P8: options panel (key O) */}
      <OptionsPanel />

      {/* P9b: voice registry (key R) — read-only RVC/model browser */}
      <VoiceRegistryPanel />

      {/* P8e: video-style side telemetry (GLOBAL) + warp captions (WARP) */}
      <SideTelemetry />
      <WarpCaption />

      {/* P8d: gesture conductor + webcam pip (camera off by default) */}
      <WebcamPip />

      {/* P8e: help overlay (?) */}
      {helpOpen && <HelpOverlay />}

      {/* debug overlay */}
      <DebugTicker open={debugOpen} />

      {/* scanlines + vignette */}
      <div className="fx-overlay" />
    </main>
  );
}
