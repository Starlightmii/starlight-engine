/**
 * HOLO-DECK — central zustand store.
 * Everything the scene + HUD renders derives from this single state tree.
 * Fed by net/engineSocket.ts (WS primary → SSE fallback → REST pollers).
 */
import { create } from "zustand";

// ── Types ────────────────────────────────────────────────────────────────────
export type PersonaId = "moonlight" | "zero_two";
export type AvatarMode = "idle" | "listening" | "thinking" | "talking";
export type UiMode = "HOLO" | "ASCII" | "DEBUG";
export type ConnState = "connecting" | "ws" | "sse" | "disconnected";

export interface EngineEvent {
  event: string;
  ts: number;
  [k: string]: unknown;
}

export interface EmotionState {
  energy: number;
  warmth: number;
  humor: number;
  confidence: number;
  curiosity: number;
  seriousness: number;
}

export interface AvatarState {
  persona: PersonaId;
  mode: AvatarMode;
  emotion: EmotionState;
  mouth: number;
  blink: boolean;
}

export interface GpuInfo {
  util: number | null;
  temp: number | null;
  vram_used_mb: number | null;
  vram_total_mb: number | null;
  vram_budget_mb: number;
}

export interface EngineVram {
  vram_mb: number | null;
  status: string;
}

export interface Resources {
  gpu: GpuInfo;
  engines: Record<string, EngineVram>;
  ts: number;
}

export interface WakeInfo {
  scores: Record<string, number>;
  thresholds: Record<string, number>;
  rms: number;
  fired: string | null; // persona that just fired (for bar flash)
  firedTs: number;
}

export interface ServiceDot {
  name: string;
  port: number;
  up: boolean;
}

export interface LatencyStats {
  last_ms: number | null;
  p95_ms: number | null;
  count: number;
}

/** HOLO-DECK H2 — per-stage latency from the latest VoiceLoopComplete. */
export interface StageMs {
  asr_ms?: number;
  llm_ttft_ms?: number;
  tts_first_sentence_ms?: number;
  first_audio_out_ms?: number;
}

export interface TranscriptState {
  asrPartial: string;
  asrFinal: string;
  llmStream: string;
  persona: PersonaId;
  verifyScore: number | null;
  turnActive: boolean;
}

// ── Persona design tokens (§3) ───────────────────────────────────────────────
export const PERSONA_TOKENS: Record<
  PersonaId,
  {
    name: string;
    wakePhrase: string;
    primary: string;
    secondary: string;
    highlight: string;
    motionScale: number; // ring/speed multiplier personality
    breathHz: number;
  }
> = {
  moonlight: {
    name: "MOONLIGHT",
    wakePhrase: '"moonlight"',
    primary: "#C4B5FD",
    secondary: "#8B5CF6",
    highlight: "#E9D5FF",
    motionScale: 0.7,
    breathHz: 0.2,
  },
  zero_two: {
    name: "ZERO TWO",
    wakePhrase: '"zero two"',
    primary: "#F472B6",
    secondary: "#EC4899",
    highlight: "#FBCFE8",
    motionScale: 1.25,
    breathHz: 0.3,
  },
};

export const STATUS_COLORS = {
  ok: "#34D399",
  warn: "#FBBF24",
  alert: "#EF4444",
};

// ── Store ────────────────────────────────────────────────────────────────────
interface EngineStore {
  // connection
  conn: ConnState;
  setConn: (c: ConnState) => void;

  // persona + avatar
  persona: PersonaId;
  avatar: AvatarState;
  wakeFlash: { persona: PersonaId; ts: number } | null;
  applyAvatar: (a: AvatarState) => void;

  // mode (derived pipeline state for scene)
  mode: AvatarMode;
  setMode: (m: AvatarMode) => void;

  // engine health (from /health 1s)
  engineUp: boolean;
  engineUptimeS: number | null;
  setEngineHealth: (up: boolean, uptimeS: number | null) => void;

  // audio
  audioLevel: number;
  audioHistory: number[]; // 64-sample ring for waveform ring
  pushAudioLevel: (l: number) => void;

  // mic
  micRms: number;
  listening: boolean;
  setMicRms: (r: number) => void;
  setListening: (b: boolean) => void;

  // HOLO-DECK H3 — MIC TEST: live RMS ring overlay for 3s
  micTestUntil: number;
  startMicTest: () => void;

  // wake meter
  wake: WakeInfo;
  setWakeScores: (scores: Record<string, number>, thresholds: Record<string, number>, rms: number) => void;

  // transcript
  transcript: TranscriptState;
  setAsrPartial: (t: string) => void;
  finalizeAsr: (t: string) => void;
  appendLlmToken: (t: string) => void;
  clearLlmStream: () => void;
  setVerifyScore: (s: number) => void;

  // events
  events: EngineEvent[]; // last 20 for ticker
  pushEvent: (e: EngineEvent) => void;

  // vitals
  resources: Resources | null;
  setResources: (r: Resources) => void;
  serviceDots: ServiceDot[];
  setServiceDots: (d: ServiceDot[]) => void;

  // latency
  latency: LatencyStats;
  setLatency: (l: LatencyStats) => void;

  // HOLO-DECK H2 — per-stage latency (first_audio_out_ms = FIRST AUDIO readout)
  stageMs: StageMs;
  setStageMs: (s: StageMs) => void;

  // interrupt / reject one-shots (scene reads + clears via ts)
  interruptTs: number;
  rejectTs: number;
  ackTs: number;
  triggerInterrupt: () => void;
  triggerReject: () => void;
  triggerAck: () => void;

  // resource mode (gaming → ASCII)
  resourceMode: string | null;
  setResourceMode: (m: string | null) => void;

  // UI mode
  uiMode: UiMode;
  setUiMode: (m: UiMode) => void;

  // toggles (P6 drawer)
  toggles: Record<string, unknown>;
  setToggles: (t: Record<string, unknown>) => void;

  // boot
  booted: boolean;
  setBooted: (b: boolean) => void;

  // master event dispatcher — single entry point from socket layer
  handleEvent: (e: EngineEvent) => void;
}

const now = () => Date.now() / 1000;

export const useEngine = create<EngineStore>((set, get) => ({
  conn: "connecting",
  setConn: (c) => set({ conn: c }),

  persona: "moonlight",
  avatar: {
    persona: "moonlight",
    mode: "idle",
    emotion: { energy: 0.3, warmth: 0.6, humor: 0.2, confidence: 0.5, curiosity: 0.4, seriousness: 0.3 },
    mouth: 0,
    blink: false,
  },
  wakeFlash: null,
  applyAvatar: (a) =>
    set((s) => ({
      avatar: a,
      persona: a.persona,
      mode: a.mode,
      // persona swap from engine is authoritative
      ...(a.persona !== s.persona ? { wakeFlash: { persona: a.persona, ts: now() } } : {}),
    })),

  mode: "idle",
  setMode: (m) => set({ mode: m }),

  engineUp: true,
  engineUptimeS: null,
  setEngineHealth: (up, uptimeS) => set({ engineUp: up, engineUptimeS: uptimeS }),

  audioLevel: 0,
  audioHistory: new Array(64).fill(0),
  pushAudioLevel: (l) =>
    set((s) => {
      const h = s.audioHistory.slice(1);
      h.push(l);
      return { audioLevel: l, audioHistory: h };
    }),

  micRms: 0,
  listening: false,
  setMicRms: (r) => set({ micRms: r }),
  setListening: (b) => set({ listening: b }),

  micTestUntil: 0,
  startMicTest: () => set({ micTestUntil: Date.now() + 3000 }),

  wake: {
    scores: { moonlight: 0, zero_two: 0 },
    thresholds: { moonlight: 0.3, zero_two: 0.15 },
    rms: 0,
    fired: null,
    firedTs: 0,
  },
  setWakeScores: (scores, thresholds, rms) =>
    set((s) => ({ wake: { ...s.wake, scores, thresholds, rms } })),

  transcript: {
    asrPartial: "",
    asrFinal: "",
    llmStream: "",
    persona: "moonlight",
    verifyScore: null,
    turnActive: false,
  },
  setAsrPartial: (t) =>
    set((s) => ({ transcript: { ...s.transcript, asrPartial: t, turnActive: true } })),
  finalizeAsr: (t) =>
    set((s) => ({ transcript: { ...s.transcript, asrFinal: t, asrPartial: "", turnActive: true } })),
  appendLlmToken: (t) =>
    set((s) => ({ transcript: { ...s.transcript, llmStream: s.transcript.llmStream + t } })),
  clearLlmStream: () =>
    set((s) => ({ transcript: { ...s.transcript, llmStream: "" } })),
  setVerifyScore: (sc) =>
    set((s) => ({ transcript: { ...s.transcript, verifyScore: sc } })),

  events: [],
  pushEvent: (e) =>
    set((s) => {
      // keep high-frequency streams out of the 20-slot ticker ring —
      // they have dedicated store fields (audioLevel, avatar) already
      if (e.event === "audio_level" || e.event === "avatar_state" || e.event === "_keepalive") {
        return s;
      }
      return { events: [...s.events.slice(-19), e] };
    }),

  resources: null,
  setResources: (r) => set({ resources: r }),
  serviceDots: [],
  setServiceDots: (d) => set({ serviceDots: d }),

  latency: { last_ms: null, p95_ms: null, count: 0 },
  setLatency: (l) => set({ latency: l }),

  stageMs: {},
  setStageMs: (s) => set({ stageMs: s }),

  interruptTs: 0,
  rejectTs: 0,
  ackTs: 0,
  triggerInterrupt: () => set({ interruptTs: now() }),
  triggerReject: () => set({ rejectTs: now() }),
  triggerAck: () => set({ ackTs: now() }),

  resourceMode: null,
  setResourceMode: (m) => set({ resourceMode: m }),

  uiMode: "HOLO",
  setUiMode: (m) => set({ uiMode: m }),

  toggles: {},
  setToggles: (t) => set({ toggles: t }),

  booted: false,
  setBooted: (b) => set({ booted: b }),

  // ── Master dispatcher: engine event → store mutations (§2.2 map) ─────────
  handleEvent: (e) => {
    const s = get();
    s.pushEvent(e);
    const name = e.event;
    switch (name) {
      case "WakeDetected": {
        const persona = (e.persona as PersonaId) || "moonlight";
        set({
          persona,
          wakeFlash: { persona, ts: now() },
          wake: { ...s.wake, fired: persona, firedTs: now() },
          transcript: { ...s.transcript, persona, asrPartial: "", asrFinal: "", llmStream: "", verifyScore: null, turnActive: true },
        });
        s.setMode("listening");
        break;
      }
      case "SpeechDetected":
        s.setListening(true);
        s.setMode("listening");
        break;
      case "CommandReady":
        s.setListening(false);
        break;
      case "ASRPartial":
        s.setAsrPartial(String(e.text ?? e.partial ?? ""));
        break;
      case "ASRCompleted":
        s.finalizeAsr(String(e.transcript ?? ""));
        break;
      case "SpeakerVerified":
        s.setVerifyScore(Number(e.score ?? 0));
        break;
      case "SpeakerRejected":
        s.triggerReject();
        break;
      case "LLMStarted":
        s.clearLlmStream();
        s.setMode("thinking");
        break;
      case "LLMToken":
        s.appendLlmToken(String(e.content ?? ""));
        break;
      case "LLMFinished":
        s.setMode("talking");
        break;
      case "AckPlaying":
        s.triggerAck();
        break;
      case "TTSStarted":
      case "TTSSentencePlayed":
        s.setMode("talking");
        break;
      case "TTSFinished":
        s.setMode("idle");
        break;
      case "UserInterrupted":
        s.triggerInterrupt();
        s.setMode("listening");
        break;
      case "ResourceModeChanged":
        s.setResourceMode(String(e.mode ?? ""));
        break;
      case "audio_level":
        s.pushAudioLevel(Number(e.level ?? 0));
        break;
      case "avatar_state":
        s.applyAvatar({
          persona: (e.persona as PersonaId) || s.persona,
          mode: (e.mode as AvatarMode) || "idle",
          emotion: (e.emotion as EmotionState) || s.avatar.emotion,
          mouth: Number(e.mouth ?? 0),
          blink: Boolean(e.blink),
        });
        break;
      case "VoiceLoopComplete":
        s.setMode("idle");
        break;
      default:
        break;
    }
  },
}));
