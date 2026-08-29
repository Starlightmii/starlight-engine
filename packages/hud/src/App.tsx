/**
 * HOLO-DECK — Jarvis/Ultron holographic companion HUD.
 * Frontend-only: consumes the engine over the Vite dev proxy. Engine is
 * read-only — no endpoint is added or patched here.
 */
import { useEffect, useState } from "react";
import { useHolo, startMouthSim, startEmotionSim } from "./store/holo";
import { startConnections } from "./net/connections";
import { startWs } from "./net/ws";
import Scene from "./three/Scene";
import AsciiMode from "./ascii/AsciiMode";
import WavePersona from "./wave/WavePersona";
import MindGraph from "./graph/MindGraph";
import Boot from "./Boot";
import {
  TopBar, Vitals, WakeMeter, Transcript, EventTicker, LatencyPanel, Controls,
} from "./hud/Panels";
import TalkBox from "./hud/TalkBox";
import { DrawerRail, Drawers, type DrawerId } from "./hud/Drawers";
import EmotionPanel from "./hud/EmotionPanel";
import StopButton from "./hud/StopButton";
import { useFullscreen, HelpOverlay } from "./hud/Hotkeys";
import ConversationPanel from "./hud/ConversationPanel";
import ThinkingTimer from "./hud/ThinkingTimer";
import Toasts from "./hud/Toasts";
import BioGate from "./hud/BioGate";
import CommandPalette from "./hud/CommandPalette";
import FlightRecorder from "./hud/FlightRecorder";
import AmbientPulse from "./hud/AmbientPulse";
import NowSpeaking from "./hud/NowSpeaking";
import PhaseLane from "./hud/PhaseLane";
import PipelineLane from "./hud/PipelineLane";
import YouSpeaking from "./hud/YouSpeaking";
import { PanelFrame, RestoreTray } from "./hud/PanelFrame";
import ProjectorOverlay from "./hud/ProjectorOverlay";
import { startProjectionWatcher } from "./ascii/objectNouns";

// ?simulate=1 → local event simulator (P2 acceptance without touching engine)
let simStarted = false; // guard: StrictMode double-mounts effects — start once
function startSimulator() {
  if (simStarted) return;
  simStarted = true;
  const st = () => useHolo.getState();
  let persona: "moonlight" | "zero_two" = "moonlight";
  const push = (name: string, data: Record<string, unknown> = {}) =>
    st().ingest(name, data);

  // scripted conversation loop
  const cycle = () => {
    persona = persona === "moonlight" ? "zero_two" : "moonlight";
    push("WakeDetected", { persona, confidence: 0.87 });
    setTimeout(() => push("SpeakerVerified", { score: 0.86 }), 300);
    setTimeout(() => push("SpeechDetected", { confidence: 0.6 }), 500);
    setTimeout(() => push("ASRPartial", { text: "moonlight, what ti" }), 900);
    setTimeout(() => push("ASRPartial", { text: "moonlight, what time is it" }), 1400);
    setTimeout(() => push("ASRCompleted", { transcript: "moonlight, what time is it" }), 1800);
    setTimeout(() => push("LLMStarted", {}), 2100);
    let tok = "";
    const reply = "It's late, Starlight. Time to rest.";
    const words = reply.split(" ");
    words.forEach((w, i) => {
      // real LLM tokens carry their leading whitespace — mirror that
      setTimeout(() => { tok += (i ? " " : "") + w; push("LLMToken", { token: (i ? " " : "") + w }); }, 2300 + i * 120);
    });
    setTimeout(() => push("LLMFinished", {}), 2300 + words.length * 120 + 200);
    // TTS starts AFTER the LLM finishes — the talk envelope must begin HERE,
    // not at cycle start (old bug: TTSFinished fired before TTSStarted)
    setTimeout(() => {
      push("TTSStarted", { voice: persona === "zero_two" ? "mi" : "qiqi" });
      // mouth envelope while "speaking"
      let beats = 0;
      const talk = setInterval(() => {
        beats++;
        st().setMouth(0.3 + 0.6 * Math.abs(Math.sin(beats * 0.9)));
        if (beats % 4 === 0) push("TTSSentencePlayed", {});
        if (beats > 14) {
          clearInterval(talk);
          push("TTSFinished", {});
          // full turn record → conversation history + flight recorder
          push("VoiceLoopComplete", {
            transcript: "moonlight, what time is it",
            response: reply,
            latency: 1400 + Math.random() * 3200,
            stage_ms: { asr_ms: 420, llm_ttft_ms: 700 + Math.random() * 900, tts_ms: 300 },
            text_input: false,
          });
        }
      }, 220);
    }, 2600 + words.length * 120);
  };

  setTimeout(cycle, 1500);
  setInterval(cycle, 16000);
  // occasional interrupt for the shockwave
  setInterval(() => push("UserInterrupted", {}), 23000);
}

export default function App() {
  const uiMode = useHolo((s) => s.uiMode);
  const online = useHolo((s) => s.online);
  const booted = useHolo((s) => s.booted);
  const zen = useHolo((s) => s.zen);
  // AUDIT §03 — panel hierarchy: focus = ALWAYS only, standard = + CONTEXTUAL,
  // debug = + DEBUG ONLY. [D] cycles; persisted.
  const shellDensity = useHolo((s) => s.shellDensity);
  const showContextual = shellDensity !== "focus";
  const showDebug = shellDensity === "debug";
  const persona = useHolo((s) => s.persona);
  const phase = useHolo((s) => s.phase);
  const graphTier = useHolo((s) => s.graphTier);
  const graphView = useHolo((s) => s.graphView);
  // BLUEPRINT #6 — TRANSITION: while a mode switch is dissolving the outgoing
  // renderer, tag it with .mode-out so it fades instead of vanishing.
  const transition = useHolo((s) => s.transition);
  const dissolving = transition?.phase === "dissolve" ? transition.from : null;
  const [bootDone, setBootDone] = useState(false);
  const [drawer, setDrawer] = useState<DrawerId>(null);
  const [showConvo, setShowConvo] = useState(false);
  const [palette, setPalette] = useState(false);
  useFullscreen();

  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    const simulate = params.get("simulate") === "1";
    if (simulate) {
      // hermetic: simulator is the SOLE source of truth — don't connect the
      // real engine SSE/REST/WS, or its live events race the sim's state
      useHolo.setState({ simulate: true, online: true });
      startSimulator();
    } else {
      startConnections();
      startWs();
    }
    startMouthSim();
    startEmotionSim(); // P36 — phase-driven living emotion (yields to real engine)
    startProjectionWatcher(); // P32 — "i saw a car" → live 3D projection

    // drawer hotkeys 1-4 + command palette ⌘K/Ctrl+K (inputs never hijacked)
    const onKey = (e: KeyboardEvent) => {
      // ⌘K / Ctrl+K — command palette (works even in inputs)
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setPalette((p) => !p);
        return;
      }
      const tag = (e.target as HTMLElement)?.tagName;
      if (tag === "INPUT" || tag === "TEXTAREA") return;
      // [Z] cinema/zen mode — hide all chrome, behold the being
      if (e.key.toLowerCase() === "z") {
        useHolo.setState({ zen: !useHolo.getState().zen });
        return;
      }
      // [D] AUDIT §03 — cycle shell density: focus → standard → debug
      if (e.key.toLowerCase() === "d") {
        const cur = useHolo.getState().shellDensity;
        const next = cur === "focus" ? "standard" : cur === "standard" ? "debug" : "focus";
        useHolo.getState().setShellDensity(next);
        return;
      }
      // [Esc] close drawer / conversation panel (P96) — palette + help handle
      // their own Esc; drawers previously stayed open on Esc.
      if (e.key === "Escape") {
        let closed = false;
        setDrawer((d) => { if (d) { closed = true; return null; } return d; });
        // conversation panel is a sibling state — check it too (P96)
        setShowConvo((v) => { if (!closed && v) { closed = true; return false; } return v; });
        return;
      }
      const map: Record<string, DrawerId> = { "1": "persona", "2": "memories", "3": "settings", "4": "tests", "5": "stats" };
      if (map[e.key]) {
        setDrawer((d) => (d === map[e.key] ? null : map[e.key]));
        setShowConvo(false);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  return (
    <div style={{ position: "relative", width: "100%", height: "100%" }}>
      {!bootDone && <Boot onDone={() => { setBootDone(true); useHolo.getState().setBooted(true); }} />}

      {/* 3D scene — ALWAYS mounted (ascii mode samples its live canvas);
          the raw canvas hides itself when uiMode === "ascii" */}
      {booted && <Scene />}
      {/* P3 — the mind graph lives BEHIND everything: invisible in PERSONA
          view (uDim=1), ENTERING GLOBAL fades it in + pulls the camera back.
          Only mounted in holo mode (ascii/wave own their full canvas). */}
      {booted && uiMode === "holo" && <div style={{ position: "absolute", top: 0, left: 0, right: 0, bottom: zen ? 0 : "var(--input-band-h)", zIndex: 1 }}><MindGraph tier={graphTier} /></div>}
      {/* AUDIT §41 — mode switches are recompositions, not instant swaps:
          the incoming renderer dissolves in via .mode-in (450ms).
          BLUEPRINT #5 — every renderer sits ABOVE the composer band. */}
      {booted && uiMode === "ascii" && <div key="ascii-in" className={dissolving === "ascii" ? "mode-out" : "mode-in"} style={{ position: "absolute", top: 0, left: 0, right: 0, bottom: zen ? 0 : "var(--input-band-h)", zIndex: 2 }}><AsciiMode /></div>}
      {booted && uiMode === "wave" && <div key="wave-in" className={dissolving === "wave" ? "mode-out" : "mode-in"} style={{ position: "absolute", top: 0, left: 0, right: 0, bottom: zen ? 0 : "var(--input-band-h)", zIndex: 2 }}><WavePersona /></div>}

      {/* P32 — object projector controls (holo + ascii), hidden in zen */}
      {booted && !zen && <ProjectorOverlay />}

      {/* HUD grid — hidden in zen mode.
          AUDIT §02 — the shell reacts to the current mode instead of staying
          static while only the renderer changes:
            ascii  → compact, text-first (tight padding)
            wave   → larger visual stage (panels step back)
            holo   → minimal + immersive center
            debug  → telemetry-heavy (pack panels in) */}
      {booted && !zen && (
        <div style={{
          position: "absolute", top: 0, left: 0, right: 0, bottom: "var(--input-band-h)", zIndex: 10, pointerEvents: "none",
          display: "flex", flexDirection: "column",
          padding: shellDensity === "debug" ? 10 : uiMode === "ascii" ? 10 : uiMode === "wave" ? 22 : 16,
          gap: shellDensity === "debug" ? 8 : uiMode === "wave" ? 12 : 10,
        }}>
          <div style={{ pointerEvents: "auto" }}><TopBar /></div>
          {/* BLUEPRINT #8 (§34) — the pipeline status line: what is she doing
              right now, at a glance. Always visible (core functional viz). */}
          <div style={{ display: "flex", justifyContent: "center", pointerEvents: "none" }}>
            <PipelineLane />
          </div>
          <div style={{ flex: 1, display: "flex", justifyContent: "space-between", alignItems: "flex-start" }}>
            {/* left column — VITALS is ALWAYS; wake/emotion/latency are CONTEXTUAL (§03) */}
            <div style={{ display: "flex", flexDirection: "column", gap: 10, pointerEvents: "auto" }}>
              <PanelFrame id="vitals" title="VITALS"><Vitals /></PanelFrame>
              {showContextual && <PanelFrame id="wake" title="WAKE CORES"><WakeMeter /></PanelFrame>}
              {showContextual && <PanelFrame id="emotion" title="EMOTION"><EmotionPanel /></PanelFrame>}
              {showContextual && <PanelFrame id="latency" title="LATENCY"><LatencyPanel /></PanelFrame>}
            </div>
            {/* right column — events + controls are CONTEXTUAL (§03) */}
            <div style={{ display: "flex", flexDirection: "column", gap: 10, alignItems: "flex-end", pointerEvents: "auto" }}>
              {showContextual && <PanelFrame id="events" title="EVENT STREAM"><EventTicker /></PanelFrame>}
              {showContextual && <PanelFrame id="controls" title="CONTROLS"><Controls /></PanelFrame>}
            </div>
          </div>
          <div style={{ display: "flex", flexDirection: "column", gap: 8, pointerEvents: "auto" }}>
            {/* phase lane + flight recorder are DEBUG ONLY (§03) */}
            {showDebug && <PanelFrame id="phaselane" title="PHASE LANE"><PhaseLane /></PanelFrame>}
            {showDebug && <PanelFrame id="flightrec" title="FLIGHT RECORDER"><FlightRecorder /></PanelFrame>}
            {/* transcript stays in the grid (CONTEXTUAL); the composer moved
                to its own band below the visual core (BLUEPRINT #5) */}
            {showContextual && (
              <div style={{ display: "flex", justifyContent: "center" }}>
                <PanelFrame id="transcript" title="TRANSCRIPT"><Transcript /></PanelFrame>
              </div>
            )}
          </div>
        </div>
      )}

      {/* BLUEPRINT #5 — COMPOSER BAND: the input no longer floats over the
          visual. The core owns the frame above; this band owns the bottom.
          Transcript-less by design — the words live up in the grid now. */}
      {booted && !zen && (
        <div
          style={{
            position: "absolute", left: 0, right: 0, bottom: 0, height: "var(--input-band-h)",
            zIndex: 12, display: "flex", alignItems: "center", justifyContent: "center",
            gap: 10, padding: "0 16px",
            background: "linear-gradient(to top, rgba(5,7,10,0.88), rgba(5,7,10,0.4) 70%, transparent)",
            borderTop: "1px solid var(--border-subtle)",
            pointerEvents: "auto",
          }}
        >
          <TalkBox />
          <StopButton />
        </div>
      )}

      {/* drawer rail + drawers — hidden in zen */}
      {booted && !zen && (
        <div style={{ pointerEvents: "auto" }}>
          <DrawerRail active={drawer} onSelect={(d) => { setDrawer(d); if (d) setShowConvo(false); }} />
          <Drawers active={drawer} onClose={() => setDrawer(null)} />
        </div>
      )}

      {/* conversation history toggle (left edge) — hidden in zen */}
      {booted && !zen && (
        <div style={{ pointerEvents: "auto" }}>
          <button
            onClick={() => { setShowConvo((v) => !v); if (!showConvo) setDrawer(null); }}
            title="CONVERSATION"
            aria-label="conversation history"
            aria-pressed={showConvo}
            className="mono"
            style={{
              position: "absolute", left: 14, top: "50%", transform: "translateY(-50%)", zIndex: 30,
              width: 40, height: 40, fontSize: 16, display: "flex", alignItems: "center", justifyContent: "center",
              background: showConvo ? "var(--surface-3)" : "transparent",
              border: `1px solid ${showConvo ? "var(--cyan)" : "var(--glass-border)"}`,
              color: showConvo ? "var(--cyan)" : "var(--text-dim)", cursor: "pointer",
              boxShadow: showConvo ? "0 2px 10px rgba(0,0,0,0.35)" : undefined,
            }}
          >
            💬
          </button>
          {showConvo && <ConversationPanel onClose={() => setShowConvo(false)} />}
        </div>
      )}

      {/* zen mode — minimal whisper: persona + phase only. Click the pill or
          press [Z] to exit (P120 made it visible; P127 made it actually work). */}
      {booted && zen && (
        <div
          className="mono"
          role="status"
          aria-live="polite"
          onClick={() => useHolo.setState({ zen: false })}
          style={{
            position: "absolute", bottom: 22, left: "50%", transform: "translateX(-50%)",
            zIndex: 30, fontSize: 10, letterSpacing: "0.04em", padding: "3px 10px", borderRadius: 999,
            background: "rgba(13,18,26,0.6)", border: "1px solid var(--border-standard)",
            color: persona === "zero_two" ? "var(--zero-two)" : "var(--moonlight)",
            opacity: 0.55, cursor: "pointer",
          }}
        >
          {persona === "zero_two" ? "ZERO TWO" : "MOONLIGHT"} · {phase.toLowerCase()} · [Z] exit
        </div>
      )}

      {/* ENGINE OFFLINE overlay — keep last state, dim hologram */}
      {booted && !online && (
        <div className="offline-overlay">
          <div className="big">ENGINE OFFLINE</div>
          <div className="mono" style={{ fontSize: 12, color: "var(--text-dim)" }}>
            reconnecting · last state preserved
          </div>
        </div>
      )}

      {/* scanlines + vignette */}
      {/* P69: scanline/vignette overlay removed — modern minimal glass */}

      {/* restore tray — hidden panels dock here (P30) */}
      {booted && <RestoreTray />}

      {/* the room breathes with her voice (grid alpha ← live audio) */}
      <AmbientPulse />

      {/* karaoke — the words she is currently saying */}
      {booted && !zen && <NowSpeaking />}

      {/* live caption — the words YOU are saying (ASR partial) */}
      {booted && !zen && <YouSpeaking />}

      {/* thinking elapsed timer + toasts + biometric gate */}
      <ThinkingTimer />
      <Toasts />
      <BioGate />

      {/* keyboard help overlay [?] */}
      <HelpOverlay />

      {/* command palette ⌘K */}
      <CommandPalette
        open={palette}
        onClose={() => setPalette(false)}
        openDrawer={(d) => { setDrawer(d); setShowConvo(false); }}
        openConvo={() => { setShowConvo((v) => !v); setDrawer(null); }}
      />
    </div>
  );
}
