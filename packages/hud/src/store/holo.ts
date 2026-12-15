import { create } from "zustand";
import { SoundFX } from "../sound/SoundFX";

// ─── Types ──────────────────────────────────────────────────────────────────
export type PersonaId = "moonlight" | "zero_two";
export type Phase = "IDLE" | "LISTENING" | "THINKING" | "SPEAKING";
export type UiMode = "holo" | "ascii" | "wave";

// P2 — LIVING STATE MACHINE. The full life of the being, event-driven.
// `phase` stays as the engine's 4-state pipeline; `lifeState` is the richer
// derived life: OFFLINE (no engine), BOOTING (UI cold start), the 4 pipeline
// states, INTERRUPTED (user cut in — sharp contraction), ERROR (fault).
export type LifeState =
  | "OFFLINE" | "BOOTING" | "IDLE" | "LISTENING"
  | "THINKING" | "SPEAKING" | "INTERRUPTED" | "ERROR";

// P2 — persona crossfade colors (spec: moonlight #C4B5FD, zero_two #F472B6)
export const LIFE_PERSONA_RGB: Record<PersonaId, [number, number, number]> = {
  moonlight: [196, 181, 253],
  zero_two: [244, 114, 182],
};
// BLUEPRINT #8 — AUDIT §34: the voice pipeline as a status line.
export type PipelineStage = "idle" | "mic" | "wake" | "verify" | "asr" | "llm" | "tts" | "speak";
export const PIPELINE_ORDER: PipelineStage[] = ["mic", "wake", "verify", "asr", "llm", "tts", "speak"];

// AUDIT §38/§39 — per-tier render scales. Decorative layers (stars, glyphs,
// aura, ripples, dpr) scale down FIRST; core geometry and the pipeline
// visualization are never touched (§39 "do not reduce identity first").
export type QualityTier = "low" | "med" | "high" | "ultra";
export const QUALITY_SCALE: Record<QualityTier, {
  stars: number; glyphs: number; aura: number; ripples: number; dpr: number;
}> = {
  low:   { stars: 0.25, glyphs: 0.3, aura: 0.5, ripples: 0.5, dpr: 1.0 },
  med:   { stars: 0.5,  glyphs: 0.6, aura: 0.75, ripples: 0.75, dpr: 1.25 },
  high:  { stars: 1.0,  glyphs: 1.0, aura: 1.0, ripples: 1.0, dpr: 1.5 },
  ultra: { stars: 1.5,  glyphs: 1.4, aura: 1.0, ripples: 1.25, dpr: 2.0 },
};
export const QUALITY_ORDER: QualityTier[] = ["low", "med", "high", "ultra"];

// BLUEPRINT #8 (§34) — map normalized engine event names to a live pipeline
// stage. The engine already emits every one of these; we just light the lane.
// "mic" is set separately from the LISTENING phase (ambient capture pre-wake).
const STAGE_BY_EVENT: Record<string, PipelineStage> = {
  voiceloopstart: "mic",
  wakedetected: "wake",
  speakerverified: "verify",
  speakerrejected: "verify",
  speechdetected: "asr",
  asrpartial: "asr",
  asrcompleted: "asr",
  asrfinished: "asr",
  llmstarted: "llm",
  llmtoken: "llm",
  llmfinished: "llm",
  ttsstarted: "tts",
  ttssentenceplayed: "speak",
  ttsfinished: "idle",
  voiceloopcomplete: "idle",
  userinterrupted: "idle",
};

export interface EmotionEvent {
  energy: number; warmth: number; humor: number;
  confidence: number; curiosity: number; seriousness: number;
}

export interface Turn {
  ts: number;
  transcript: string;
  response: string;
  latency: number | null;
  stageMs: Record<string, number>;
  textInput: boolean;
}

export interface Toast {
  id: number;
  msg: string;
  kind: "info" | "ok" | "warn" | "alert";
}

export interface HoloEvent {
  id: number;
  name: string;          // normalized display name
  raw: string;           // original event name (case preserved)
  ts: number;            // epoch seconds (engine) or Date.now()/1000
  data: Record<string, unknown>;
}

export interface Vitals {
  gpu: { util: number | null; temp: number | null; vram_used_mb: number | null; vram_total_mb: number | null; vram_budget_mb: number | null };
  engines: Record<string, { vram_mb: number | null; status: string }>;
  ts: number;
}

export interface WakeInfo {
  rms: number;
  gain: number | null;
  scores: Record<string, number>;   // persona → score (may be empty)
  thresholds: Record<string, number>;
  spike: number;                    // ts of last spike flash
}

export interface ServiceState {
  engine: boolean; tts: boolean; fast: boolean; asr: boolean; router: boolean;
}

export interface LatencyTurn {
  ack: number | null; first_audio: number | null; total: number | null; ts: number;
}

// ─── Store ──────────────────────────────────────────────────────────────────
export interface HoloState {
  // core
  persona: PersonaId;
  phase: Phase;
  /** P2 — the full life state (richer than the engine's 4-state phase). */
  lifeState: LifeState;
  online: boolean;
  uiMode: UiMode;
  // BLUEPRINT #6 — TRANSITION state. Mode switches are DISSOLVE → REFORM,
  // persona switches are MORPH — the engine recomposes instead of cutting.
  //   dissolve: the OUTGOING renderer is fading out (uiMode still = from)
  //   reform:   the swap happened, the INCOMING renderer is settling in
  // null when the engine is stable. Reduced motion collapses it to a cut.
  transition: { from: UiMode; to: UiMode; phase: "dissolve" | "reform" } | null;
  transitionTimer?: number;
  booted: boolean;

  // cinema/zen mode — hide all HUD chrome, just behold the being. [Z]
  zen: boolean;

  // AUDIT §03 — panel hierarchy. Not every feature deserves permanent
  // screen space; the shell distinguishes three tiers:
  //   focus    → ALWAYS panels only (status, vitals, primary interaction)
  //   standard → + CONTEXTUAL (ASR, emotion, latency, events, controls, transcript)
  //   debug    → + DEBUG ONLY (phase lane, flight recorder, experimental toggles)
  // [D] cycles. Persisted with the other prefs.
  shellDensity: "focus" | "standard" | "debug";

  // P103: calm mode — tone down ambient motion (spin, twinkle, wave amp)
  // regardless of the OS prefers-reduced-motion setting. Default follows the
  // media query; user can override here. Persisted with the other prefs.
  calmMode: boolean;

  // P60: keyboard-help overlay open state — lifted into the store so the
  // TopBar "?" button and the [?] hotkey both drive the same overlay.
  helpOpen: boolean;

  // session awareness — when this UI session started (for uptime + avg latency)
  sessionStart: number;

  // speech
  partial: string;
  transcript: string;
  llmTokens: string;
  speaking: boolean;
  mouth: number;          // 0-1 (avatar_state or envelope sim)
  blink: boolean;
  emotion: EmotionEvent;

  // emotion trajectory — 1Hz samples of the 6-axis vector, 120s window.
  // Lets the UI show how her emotional state EVOLVES, not just the snapshot.
  emotionHist: Array<{ ts: number } & EmotionEvent>;

  // karaoke — the response she is currently speaking (captured at LLMFinished
  // from the streamed tokens) + when SPEAKING started, for word-sweep pacing.
  pendingResponse: string;
  speakStartTs: number;

  // phase lane — every phase transition (ts + phase), 10-min window.
  phaseHist: Array<{ ts: number; phase: Phase }>;

  // data
  events: HoloEvent[];    // cap 50
  vitals: Vitals | null;
  vitalsReceivedAt: number;
  vitalsConnected: boolean;
  serviceObservedAt: Partial<Record<keyof ServiceState, number>>;
  wake: WakeInfo;
  services: ServiceState;
  latency: { last: LatencyTurn | null; p95: { ack: number | null; first_audio: number | null; total: number | null } };
  timeline: Array<{ event: string; timestamp: number; data: Record<string, unknown> }>;

  // fx triggers (monotonic counters — components watch for change)
  wakeFlash: number;       // WakeDetected flash
  shockwave: number;       // UserInterrupted red shockwave
  hexLock: number;         // SpeakerRejected red hex-lock
  momentFlare: number;     // P63: emotional moment (notice creation/return, share object) → gentle ring flare
  nameplateTs: number;

  // biometric gate — SpeakerVerified{score} / SpeakerRejected{score}
  bioScore: number | null;
  bioState: "idle" | "verified" | "rejected";
  bioTs: number;

  // simulate mode (?simulate=1) — local event simulator is authoritative for
  // persona/phase; avatar_state still feeds mouth/emotion but not persona.
  simulate: boolean;

  // WS connection state (/engine/ws — force_persona, stop_tts, synthetic_wake)
  wsConnected: boolean;

  // engine uptime (from /engine/health)
  uptimeS: number;

  // REAL audio level — engine emits audio_level {level:0-1} @20Hz from
  // PipeWire playback RMS while TTS plays. When fresh (<500ms) it drives the
  // mouth/core instead of the envelope simulator.
  liveLevel: number;
  liveLevelTs: number;

  // turn history — VoiceLoopComplete carries transcript + response + latency
  // + stage_ms breakdown. Capped.
  turns: Turn[];

  // BLUEPRINT #8 (§34) — live pipeline stage. The engine already emits every
  // event needed; we track which stage is currently active so the HUD can
  // illuminate MIC → WAKE → VERIFY → ASR → LLM → TTS → SPEAK.
  pipelineStage: PipelineStage;
  pipelineTs: number;   // when the stage was last set (staleness → dim)

  // thinking timer — set on LLMStarted, cleared when speech/answer begins.
  // Surfaces perceived latency (LiveKit pattern).
  thinkingSince: number | null;

  // toast queue — transient notifications (persona switch, errors, etc.)
  toasts: Toast[];
  pushToast: (msg: string, kind?: Toast["kind"]) => void;

  // metric history — ring buffers for sparkline trends (snapshots → trends)
  vramHist: number[];
  latHist: number[];
  rmsHist: number[];

  // fps / perf — AUDIT §37: FPS needs context → frame time in ms
  fps: number;
  frameMs: number;
  // AUDIT §73 — live entity counts straight from the renderer (renderer.info)
  drawPoints: number;
  drawTris: number;
  drawCalls: number;
  autoAscii: boolean;

  // AUDIT §38/§39 — QUALITY control. `quality` is the user setting (AUTO by
  // default); `qualityTier` is the resolved tier the renderer actually uses.
  // AUTO steps DOWN when fps is sustained-low (decorative layers first —
  // never core geometry, §39) and steps back UP after sustained recovery.
  quality: "auto" | "low" | "med" | "high" | "ultra";
  qualityTier: "low" | "med" | "high" | "ultra";
  // P32 — Jarvis object projector: live 3D wireframe summoned by speech
  // ("i saw a car" → car materializes). Rendered as ASCII in ascii mode.
  projected: { id: string; ts: number; seed?: number } | null;
  // P32 — ascii style: "circle" (the live hologram → ASCII, the original)
  // or "persona" (anime girl ASCII bust of the active persona).
  asciiStyle: "circle" | "persona";

  /** P2 — lifeState transient: UserInterrupted holds INTERRUPTED briefly. */
  interruptedUntil?: number;
  /** P2 — system fault latch (SystemFault event / ErrorBoundary). */
  faultActive?: boolean;
  setLifeFault: (f: boolean) => void;

  /** P3 — mind-graph view (PERSONA / WARP / GLOBAL) + perf tier. */
  graphView: "PERSONA" | "WARP" | "GLOBAL";
  setGraphView: (v: "PERSONA" | "WARP" | "GLOBAL") => void;
  graphTier: "FULL" | "MED" | "LOW" | "TEXT";
  setGraphTier: (t: "FULL" | "MED" | "LOW" | "TEXT") => void;
  /** P3 — live graph counts + fps (published by MindGraph @2s). */
  graphStats: { nodes: number; edges: number; fps: number };
  setGraphStats: (s: { nodes: number; edges: number; fps: number }) => void;

  // actions
  summonObject: (id: string, seed?: number) => void;
  clearObject: () => void;
  // P53: you looked at her creation — she delights (warmth/humor/energy spike)
  noticeCreation: () => void;
  // P54: you came back after being away — she warms to your return
  noticeReturn: () => void;
  setAsciiStyle: (s: "circle" | "persona") => void;
  ingest: (rawName: string, data: Record<string, unknown>, ts?: number) => void;
  setVitals: (v: Vitals) => void;
  setWake: (w: Partial<WakeInfo>) => void;
  setService: (k: keyof ServiceState, up: boolean) => void;
  setOnline: (o: boolean) => void;
  setUiMode: (m: UiMode) => void;
  setShellDensity: (d: HoloState["shellDensity"]) => void;
  setBooted: (b: boolean) => void;
  setHelpOpen: (o: boolean) => void;
  setFps: (f: number, frameMs?: number, info?: { points: number; tris: number; calls: number }) => void;
  setQuality: (q: HoloState["quality"]) => void;
  setLatency: (l: HoloState["latency"]) => void;
  setTimeline: (t: HoloState["timeline"]) => void;
  setMouth: (m: number) => void;
}

let evId = 0;
let toastId = 0;
let lastEmotionSample = 0;
let lastEngineEmotionTs = 0; // P36: when the real engine last delivered emotion
const EVENT_CAP = 50;
const PHASE_WINDOW_S = 600; // 10-min phase lane

// append a phase transition if the phase actually changed (10-min window)
function pushPhase(hist: Array<{ ts: number; phase: Phase }>, phase: Phase, ts: number) {
  const last = hist[hist.length - 1];
  if (last && last.phase === phase) return hist;
  return [...hist, { ts, phase }].filter((p) => ts - p.ts <= PHASE_WINDOW_S);
}

// P2 — LIVING STATE MACHINE derivation. Pure: computes lifeState from the
// live store snapshot. INTERRUPTED is handled as a timed transient in the
// store (interruptedUntil), so derivation reads it here.
function deriveLife(s: {
  booted: boolean; online: boolean; phase: Phase;
  interruptedUntil?: number; faultActive?: boolean;
}): LifeState {
  if (s.faultActive) return "ERROR";
  if (!s.booted) return "BOOTING";
  if (!s.online) return "OFFLINE";
  if ((s.interruptedUntil ?? 0) > Date.now() / 1000) return "INTERRUPTED";
  if (s.phase === "LISTENING") return "LISTENING";
  if (s.phase === "THINKING") return "THINKING";
  if (s.phase === "SPEAKING") return "SPEAKING";
  return "IDLE";
}

const DEFAULT_EMOTION: EmotionEvent = {
  energy: 0.3, warmth: 0.6, humor: 0.2, confidence: 0.5, curiosity: 0.4, seriousness: 0.3,
};

// case-insensitive name → normalized key
const norm = (s: string) => s.toLowerCase().replace(/[^a-z0-9]/g, "");

export const useHolo = create<HoloState>((set, get) => ({
  persona: "moonlight",
  phase: "IDLE",
  lifeState: "BOOTING",
  online: false,
  uiMode: "holo",
  transition: null,
  booted: false,

  zen: false,
  // AUDIT §03: standard = ALWAYS + CONTEXTUAL panels (debug panels hidden)
  shellDensity: "standard",
  // P103: default follows the OS motion preference
  calmMode: typeof window !== "undefined"
    && window.matchMedia("(prefers-reduced-motion: reduce)").matches,
  helpOpen: false,
  sessionStart: Date.now() / 1000,

  partial: "",
  transcript: "",
  llmTokens: "",
  speaking: false,
  mouth: 0,
  blink: false,
  emotion: { ...DEFAULT_EMOTION },

  emotionHist: [],

  pendingResponse: "",
  speakStartTs: 0,

  phaseHist: [],

  events: [],
  vitals: null,
  vitalsReceivedAt: 0,
  vitalsConnected: false,
  serviceObservedAt: {},
  wake: { rms: 0, gain: null, scores: {}, thresholds: { moonlight: 0.3, zero_two: 0.3 }, spike: 0 },
  services: { engine: false, tts: false, fast: false, asr: false, router: false },
  latency: { last: null, p95: { ack: null, first_audio: null, total: null } },
  timeline: [],

  wakeFlash: 0,
  shockwave: 0,
  hexLock: 0,
  momentFlare: 0,
  nameplateTs: 0,

  bioScore: null,
  bioState: "idle",
  bioTs: 0,

  simulate: false,

  wsConnected: false,

  uptimeS: 0,

  liveLevel: 0,
  liveLevelTs: 0,

  turns: [],

  // BLUEPRINT #8 (§34) — live pipeline stage
  pipelineStage: "idle",
  pipelineTs: 0,

  thinkingSince: null,

  toasts: [],
  pushToast: (msg, kind = "info") => {
    if (kind === "alert") SoundFX.error(); // low thud (off by default)
    const id = ++toastId;
    set({ toasts: [...get().toasts, { id, msg, kind }].slice(-4) });
    setTimeout(() => {
      set({ toasts: get().toasts.filter((t) => t.id !== id) });
    }, 3500);
  },

  vramHist: [],
  latHist: [],
  rmsHist: [],

  fps: 60,
  frameMs: 16.7,
  drawPoints: 0,
  drawTris: 0,
  drawCalls: 0,
  autoAscii: false,

  quality: "auto",
  qualityTier: "high",

  projected: null,
  asciiStyle: "circle",

  summonObject: (id, seed) => {
    const now = Date.now();
    // P38: she lights up when she constructs — spike curiosity (novelty) and
    // warmth (sharing) so her face reacts the moment the object appears
    const s = get();
    const emo = s.emotion;
    lastEngineEmotionTs = 0; // let the emotion sim OWN it after the spike settles
    useHolo.setState({
      projected: { id: id.trim().toLowerCase(), ts: now, seed },
      emotion: { ...emo, curiosity: Math.min(1, emo.curiosity + 0.3), warmth: Math.min(1, emo.warmth + 0.15), energy: Math.min(1, emo.energy + 0.15) },
      momentFlare: s.momentFlare + 1, // P63: sharing her creation → rings flare
    });
  },
  clearObject: () => set({ projected: null }),
  noticeCreation: () => {
    // P53: delight spike — decays naturally as the emotion sim eases back
    lastEngineEmotionTs = 0; // let the emotion sim own the settle
    const emo = get().emotion;
    useHolo.setState({
      emotion: {
        ...emo,
        warmth: Math.min(1, emo.warmth + 0.25),
        humor: Math.min(1, emo.humor + 0.2),
        energy: Math.min(1, emo.energy + 0.15),
      },
      momentFlare: get().momentFlare + 1, // P63: delight → rings flare
    });
  },
  noticeReturn: () => {
    // P54: welcome-back warmth — gentler than the creation delight
    lastEngineEmotionTs = 0;
    const emo = get().emotion;
    useHolo.setState({
      emotion: {
        ...emo,
        warmth: Math.min(1, emo.warmth + 0.18),
        energy: Math.min(1, emo.energy + 0.12),
      },
      momentFlare: get().momentFlare + 1, // P63: welcome-back → rings flare
    });
  },
  setAsciiStyle: (s) => set({ asciiStyle: s }),

  // P2 — fault latch; ErrorBoundary + SystemFault events set/clear it.
  setLifeFault: (f) => set({ faultActive: f, lifeState: deriveLife({ ...get(), faultActive: f }) }),

  // P3 — mind-graph view + tier
  graphView: "PERSONA",
  setGraphView: (v) => set({ graphView: v }),
  graphTier: "FULL",
  setGraphTier: (t) => set({ graphTier: t }),
  graphStats: { nodes: 0, edges: 0, fps: 60 },
  setGraphStats: (s) => set({ graphStats: s }),

  ingest: (rawName, data, ts) => {
    const n = norm(rawName);
    const now = ts ?? Date.now() / 1000;
    const s = get();

    // P2 — SystemFault events latch ERROR until the next healthy phase event.
    if (n === "systemfault" || n === "systemerror") {
      set({ faultActive: true, lifeState: "ERROR", events: [{ id: ++evId, name: rawName, raw: rawName, ts: now, data } as HoloEvent, ...s.events].slice(0, EVENT_CAP) });
      return;
    }

    // push to ticker (unknown events still land here — tolerant parser).
    // High-frequency streams (avatar_state @10Hz, audio_level @20Hz) are
    // excluded or they'd flood the 50-event cap.
    const HF = n === "avatarstate" || n === "audiolevel";
    const events = HF
      ? s.events
      : [{ id: ++evId, name: rawName, raw: rawName, ts: now, data } as HoloEvent, ...s.events].slice(0, EVENT_CAP);

    let patch: Partial<HoloState> = HF ? {} : { events };

    // P2 — LIVING STATE MACHINE: every ingest recomputes lifeState. Events
    // that change phase/online/faults flow through the same pure derivation.
    const reLife = (p: Partial<HoloState>, over?: Partial<HoloState>) => {
      const merged = { ...get(), ...p, ...over };
      p.lifeState = deriveLife(merged as typeof merged & Parameters<typeof deriveLife>[0]);
      return p;
    };

    // BLUEPRINT #8 (§34) — advance the live pipeline stage from engine events.
    // "mic" lights when she's actively listening (ambient capture pre-wake).
    const stage = STAGE_BY_EVENT[n];
    if (stage !== undefined && stage !== s.pipelineStage) {
      patch.pipelineStage = stage;
      patch.pipelineTs = now;
    }

    // avatar_state — high-frequency authoritative persona/mode/mouth/emotion
    if (n === "avatarstate") {
      const mode = String(data.mode ?? "").toLowerCase();
      const phase: Phase =
        mode === "listening" ? "LISTENING" :
        mode === "thinking" ? "THINKING" :
        mode === "talking" || mode === "speaking" ? "SPEAKING" : "IDLE";
      // simulate mode: simulator owns persona/phase — don't clobber them
      if (!s.simulate) {
        patch.persona = (data.persona === "zero_two" ? "zero_two" : "moonlight");
        patch.phase = phase;
        if (phase !== s.phase) patch.phaseHist = pushPhase(s.phaseHist, phase, now);
        // BLUEPRINT #8 (§34) — LISTENING = mic is live (ambient capture pre-wake)
        if (phase === "LISTENING" && s.pipelineStage !== "mic") {
          patch.pipelineStage = "mic";
          patch.pipelineTs = now;
        }
      }
      if (typeof data.mouth === "number") { patch.mouth = data.mouth; patch.speaking = data.mouth > 0.02 || phase === "SPEAKING"; }
      if (typeof data.blink === "boolean") patch.blink = data.blink;
      if (data.emotion && typeof data.emotion === "object") {
        const emo = { ...DEFAULT_EMOTION, ...(data.emotion as EmotionEvent) };
        patch.emotion = emo;
        lastEngineEmotionTs = now; // P36: real engine owns emotion while fresh
        // buffer the trajectory at 1Hz (avatar_state arrives ~10Hz) — 120s window
        if (now - lastEmotionSample >= 1) {
          lastEmotionSample = now;
          patch.emotionHist = [...s.emotionHist, { ts: now, ...emo }].slice(-120);
        }
      }
      set(patch);
      // P2 — avatar_state can flip phase (and thus lifeState) at 10Hz; derive.
      const next = { ...get(), ...patch };
      set({ lifeState: deriveLife(next) });
      return;
    }

    // audio_level — REAL playback RMS @20Hz while TTS plays (PipeWire monitor).
    // High-frequency: bypass the ticker to avoid flooding it.
    if (n === "audiolevel") {
      const level = typeof data.level === "number" ? data.level : 0;
      set({ liveLevel: level, liveLevelTs: now, mouth: level, speaking: level > 0.02 });
      return;
    }

    // VoiceLoopComplete — full turn record: transcript + response + latency + stage_ms
    if (n === "voiceloopcomplete") {
      const turn: Turn = {
        ts: now,
        transcript: String(data.transcript ?? ""),
        response: String(data.response ?? ""),
        latency: typeof data.latency === "number" ? data.latency : null,
        stageMs: (data.stage_ms && typeof data.stage_ms === "object" ? data.stage_ms : {}) as Record<string, number>,
        textInput: Boolean(data.text_input),
      };
      set({ turns: [turn, ...s.turns].slice(0, 30), transcript: turn.transcript || s.transcript, partial: "", thinkingSince: null });
      return;
    }

    switch (n) {
      case "wakedetected": {
        const persona = data.persona === "zero_two" ? "zero_two" : "moonlight";
        SoundFX.wake(); // soft chime — she heard you (off by default)
        patch = { ...patch, persona, phase: "LISTENING", wakeFlash: s.wakeFlash + 1, nameplateTs: now, phaseHist: pushPhase(s.phaseHist, "LISTENING", now) };
        break;
      }
      case "speechdetected":
        patch = { ...patch, phase: "LISTENING", phaseHist: pushPhase(s.phaseHist, "LISTENING", now) };
        break;
      case "asrpartial":
        patch = { ...patch, partial: String(data.text ?? data.partial ?? "") };
        break;
      case "asrcompleted":
      case "asrfinished":
        patch = { ...patch, transcript: String(data.transcript ?? data.text ?? ""), partial: "" };
        break;
      case "llmstarted":
        patch = { ...patch, phase: "THINKING", llmTokens: "", thinkingSince: now, phaseHist: pushPhase(s.phaseHist, "THINKING", now) };
        break;
      case "llmtoken":
        patch = { ...patch, llmTokens: s.llmTokens + String(data.token ?? data.text ?? ""), thinkingSince: null };
        break;
      case "llmfinished":
        // capture the full streamed response — this is what she's about to speak
        patch = { ...patch, pendingResponse: s.llmTokens, llmTokens: "" };
        break;
      case "ttsstarted":
        patch = { ...patch, phase: "SPEAKING", speaking: true, thinkingSince: null, speakStartTs: now, phaseHist: pushPhase(s.phaseHist, "SPEAKING", now) };
        break;
      case "ttssentenceplayed":
        // advance envelope — keep speaking true
        patch = { ...patch, speaking: true };
        break;
      case "ttsfinished":
        patch = { ...patch, phase: "IDLE", speaking: false, mouth: 0, pendingResponse: "", phaseHist: pushPhase(s.phaseHist, "IDLE", now) };
        break;
      case "ackplaying":
        patch = { ...patch, speaking: true, phase: "SPEAKING" };
        break;
      case "userinterrupted":
        // P2 — INTERRUPTED is a visible transient: the field contracts sharp,
        // then eases to LISTENING. Hold INTERRUPTED for 600ms.
        patch = { ...patch, phase: "IDLE", speaking: false, mouth: 0, shockwave: s.shockwave + 1, thinkingSince: null, pendingResponse: "", interruptedUntil: now + 0.6, phaseHist: pushPhase(s.phaseHist, "IDLE", now) };
        // schedule the release back to LISTENING so the UI sees it land
        setTimeout(() => useHolo.setState({ lifeState: deriveLife(useHolo.getState()) }), 700);
        break;
      case "speakerrejected":
        patch = { ...patch, hexLock: s.hexLock + 1, bioState: "rejected", bioScore: typeof data.score === "number" ? data.score : null, bioTs: now };
        break;
      case "speakerverified":
        patch = { ...patch, bioState: "verified", bioScore: typeof data.score === "number" ? data.score : null, bioTs: now };
        break;
      case "voiceloopstart":
        patch = { ...patch, phase: "LISTENING" };
        break;
      case "voiceloopcomplete":
        patch = { ...patch, phase: "IDLE" };
        break;
      case "resourcemodechanged":
        // informational only
        break;
      default:
        // unknown → ticker only (already pushed)
        break;
    }
    // P2 — re-derive the living state from whatever this event changed.
    // Healthy wake/talk events clear a latched fault.
    if (n === "wakedetected" && patch.faultActive === undefined && get().faultActive) patch.faultActive = false;
    reLife(patch);
    set(patch);
  },

  setVitals: (v) => set({ vitals: v, vitalsReceivedAt: Date.now(), vitalsConnected: true }),
  setWake: (w) => set({ wake: { ...get().wake, ...w } }),
  setService: (k, up) => set({ services: { ...get().services, [k]: up }, serviceObservedAt: {...get().serviceObservedAt, [k]:Date.now()} }),
  setOnline: (o) => {
    set({ online: o });
    set({ lifeState: deriveLife(get()) });
  },
  setUiMode: (m) => {
    const s = get();
    if (m === s.uiMode) return;
    // BLUEPRINT #6 — reduced motion collapses the transition to a hard cut.
    const reduced = s.calmMode ||
      (typeof window !== "undefined" && window.matchMedia("(prefers-reduced-motion: reduce)").matches);
    if (reduced) { set({ uiMode: m, transition: null }); return; }
    // DISSOLVE the outgoing renderer, then swap + REFORM the incoming one.
    // A rapid re-switch mid-transition just retargets (no queue pile-up).
    if (s.transitionTimer) window.clearTimeout(s.transitionTimer);
    set({ transition: { from: s.uiMode, to: m, phase: "dissolve" } });
    const timer = window.setTimeout(() => {
      set({ uiMode: m, transition: { from: s.uiMode, to: m, phase: "reform" } });
      const t2 = window.setTimeout(() => set({ transition: null, transitionTimer: undefined }), 480);
      set({ transitionTimer: t2 });
    }, 300);
    set({ transitionTimer: timer });
  },
  setShellDensity: (d) => set({ shellDensity: d }),
  setBooted: (b) => {
    set({ booted: b });
    set({ lifeState: deriveLife(get()) });
  },
  setHelpOpen: (o) => set({ helpOpen: o }),
  setFps: (f, frameMs, info) => set({
    fps: f,
    ...(frameMs !== undefined ? { frameMs } : {}),
    ...(info ? { drawPoints: info.points, drawTris: info.tris, drawCalls: info.calls } : {}),
  }),
  // AUDIT §38 — manual pick pins the tier; AUTO resolves from fps in PerfMonitor
  setQuality: (q) => set(q === "auto"
    ? { quality: q }
    : { quality: q, qualityTier: q }),
  setLatency: (l) => set({ latency: l }),
  setTimeline: (t) => set({ timeline: t }),
  setMouth: (m) => set({ mouth: m }),
}));

// ─── State persistence ─────────────────────────────────────────────────────
// uiMode + zen + asciiStyle survive reload. Loaded once at module init, saved on change.
const PREF_KEY = "holodeck.prefs.v1";
try {
  const raw = localStorage.getItem(PREF_KEY);
  if (raw) {
    const p = JSON.parse(raw) as { uiMode?: UiMode; zen?: boolean; asciiStyle?: "circle" | "persona"; calmMode?: boolean; shellDensity?: "focus" | "standard" | "debug" };
    const patch: Partial<HoloState> = {};
    if (p.uiMode === "holo" || p.uiMode === "ascii" || p.uiMode === "wave") patch.uiMode = p.uiMode;
    if (typeof p.zen === "boolean") patch.zen = p.zen;
    if (p.asciiStyle === "circle" || p.asciiStyle === "persona") patch.asciiStyle = p.asciiStyle;
    if (typeof p.calmMode === "boolean") patch.calmMode = p.calmMode;
    if (p.shellDensity === "focus" || p.shellDensity === "standard" || p.shellDensity === "debug") patch.shellDensity = p.shellDensity;
    if (Object.keys(patch).length) useHolo.setState(patch);
  }
} catch { /* ignore corrupt prefs */ }

useHolo.subscribe((s, prev) => {
  if (s.uiMode !== prev.uiMode || s.zen !== prev.zen || s.asciiStyle !== prev.asciiStyle || s.calmMode !== prev.calmMode || s.shellDensity !== prev.shellDensity) {
    try {
      localStorage.setItem(PREF_KEY, JSON.stringify({ uiMode: s.uiMode, zen: s.zen, asciiStyle: s.asciiStyle, calmMode: s.calmMode, shellDensity: s.shellDensity }));
    } catch { /* storage full / private mode */ }
  }
});

// ─── Turn persistence ──────────────────────────────────────────────────────
// The conversation + flight-recorder data survive reload. Turns are capped at
// 30 in the store; we persist the same cap. Loaded at module init (before the
// timeline seed merges), saved whenever the turns array changes.
const TURN_KEY = "holodeck.turns.v1";
try {
  const raw = localStorage.getItem(TURN_KEY);
  if (raw) {
    const arr = JSON.parse(raw) as Turn[];
    if (Array.isArray(arr) && arr.length) {
      // keep only well-formed entries; newest first, cap 30
      const valid = arr
        .filter((t) => t && typeof t.ts === "number" && typeof t.transcript === "string")
        .slice(0, 30);
      if (valid.length) useHolo.setState({ turns: valid });
    }
  }
} catch { /* ignore corrupt turns */ }

useHolo.subscribe((s, prev) => {
  if (s.turns !== prev.turns) {
    try {
      localStorage.setItem(TURN_KEY, JSON.stringify(s.turns));
    } catch { /* storage full / private mode */ }
  }
});

// ─── Mouth envelope simulator (§1) ─────────────────────────────────────────
// Fallback when avatar_state isn't delivering mouth but we know she's talking.
// amplitude = smooth noise × sentence envelope. Runs at ~30Hz.
let simPhase = 0;
let lastAvatarMouth = 0;
export function noteAvatarMouth() { lastAvatarMouth = performance.now(); }

let mouthSimStarted = false; // guard: StrictMode double-mounts effects
export function startMouthSim() {
  if (mouthSimStarted) return;
  mouthSimStarted = true;
  setInterval(() => {
    const s = useHolo.getState();
    const avatarFresh = performance.now() - lastAvatarMouth < 400;
    // REAL audio_level (PipeWire playback RMS) takes priority when fresh —
    // the simulator is only a fallback when neither source is delivering.
    const liveFresh = Date.now() / 1000 - s.liveLevelTs < 0.5;
    if (liveFresh) return; // real audio is driving the mouth
    if (s.speaking && !avatarFresh) {
      simPhase += 0.28;
      // layered sines ≈ speech cadence, gated by a slow sentence envelope
      const env = 0.55 + 0.45 * Math.sin(simPhase * 0.21);
      const noise = 0.5 + 0.5 * Math.sin(simPhase * 1.7) * Math.sin(simPhase * 0.63 + 1.3);
      const amp = Math.max(0, Math.min(1, env * noise));
      s.setMouth(amp);
    } else if (!s.speaking && s.mouth > 0.01 && !avatarFresh) {
      s.setMouth(Math.max(0, s.mouth * 0.8));
    }
  }, 33);
}

// ─── P36: phase-driven living emotion ──────────────────────────────────────
// When the real engine isn't delivering emotion (sim mode, or an engine
// without the emotion channel), her feelings derive from what she's DOING:
//   IDLE → calm · LISTENING → curious · THINKING → focused · SPEAKING → warm
// Flavored by persona (moonlight: gentle peace · zero_two: playful love) and
// breathed with slow organic noise. Eases toward the target (~2s settle), so
// the emotion-reactive face (P34) is always alive and meaningful.
const PHASE_EMOTION: Record<Phase, EmotionEvent> = {
  IDLE:      { energy: 0.30, warmth: 0.60, humor: 0.20, confidence: 0.50, curiosity: 0.35, seriousness: 0.30 },
  LISTENING: { energy: 0.45, warmth: 0.55, humor: 0.15, confidence: 0.50, curiosity: 0.85, seriousness: 0.45 },
  THINKING:  { energy: 0.40, warmth: 0.40, humor: 0.10, confidence: 0.60, curiosity: 0.70, seriousness: 0.75 },
  SPEAKING:  { energy: 0.65, warmth: 0.80, humor: 0.45, confidence: 0.70, curiosity: 0.40, seriousness: 0.20 },
};
const PERSONA_FLAVOR: Record<PersonaId, Partial<EmotionEvent>> = {
  moonlight: { warmth: 0.10, humor: 0.05, seriousness: -0.05 },
  zero_two: { energy: 0.15, humor: 0.15, confidence: 0.10 },
};

let emoSimStarted = false; // guard: StrictMode double-mounts effects
export function startEmotionSim() {
  if (emoSimStarted) return;
  emoSimStarted = true;
  setInterval(() => {
    const s = useHolo.getState();
    const now = Date.now() / 1000;
    // the real engine owns emotion while fresh (delivered within 2s)
    if (now - lastEngineEmotionTs < 2) return;
    const base = PHASE_EMOTION[s.phase];
    const flavor = PERSONA_FLAVOR[s.persona];
    const t = now;
    const clamp01 = (v: number) => Math.max(0, Math.min(1, v));
    // organic noise — slow incommensurate sines so she breathes, never loops visibly
    const target: EmotionEvent = {
      energy:      clamp01(base.energy + (flavor.energy ?? 0) + Math.sin(t * 0.31) * 0.07),
      warmth:      clamp01(base.warmth + (flavor.warmth ?? 0) + Math.sin(t * 0.23 + 1.3) * 0.07),
      humor:       clamp01(base.humor + (flavor.humor ?? 0) + Math.sin(t * 0.27 + 2.1) * 0.06),
      confidence:  clamp01(base.confidence + (flavor.confidence ?? 0) + Math.sin(t * 0.19 + 0.7) * 0.06),
      curiosity:   clamp01(base.curiosity + (flavor.curiosity ?? 0) + Math.sin(t * 0.29 + 3.0) * 0.07),
      seriousness: clamp01(base.seriousness + (flavor.seriousness ?? 0) + Math.sin(t * 0.21 + 4.2) * 0.06),
    };
    const cur = s.emotion;
    const k = 0.12; // ease per tick @2Hz → ~2s settle
    const next: EmotionEvent = {
      energy: cur.energy + (target.energy - cur.energy) * k,
      warmth: cur.warmth + (target.warmth - cur.warmth) * k,
      humor: cur.humor + (target.humor - cur.humor) * k,
      confidence: cur.confidence + (target.confidence - cur.confidence) * k,
      curiosity: cur.curiosity + (target.curiosity - cur.curiosity) * k,
      seriousness: cur.seriousness + (target.seriousness - cur.seriousness) * k,
    };
    const patch: Partial<HoloState> = { emotion: next };
    if (now - lastEmotionSample >= 1) {
      lastEmotionSample = now;
      patch.emotionHist = [...s.emotionHist, { ts: now, ...next }].slice(-120);
    }
    useHolo.setState(patch);
  }, 500);
}
