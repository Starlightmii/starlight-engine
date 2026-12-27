/**
 * HOLO-DECK STORE — read-only observation of the engine (:8771).
 *
 * SOURCES (GET + SSE only — never a write):
 *   EventSource /engine/events          primary live stream
 *   GET /engine/health                  5s      (engine 8771)
 *   GET /engine/resources               1s
 *   GET /engine/debug/wake              200ms
 *   GET /engine/timeline                2s
 *   GET /engine/voice, /capabilities    boot
 *   service probes: /asr/health /tts/admin/state /fast/health /router/healthz  5s
 *
 * P7b — LIFE STATE MACHINE (ported from moonlight-os P2):
 *   OFFLINE BOOTING IDLE LISTENING THINKING SPEAKING INTERRUPTED ERROR
 *   derived purely from engine events (tolerant parser; mock simulates).
 *
 * P7e — ALIVE OBSERVER MODE: engine down ≠ dead UI. The store keeps a demo
 * heartbeat, reconnect countdown, and never collapses to empty dashes.
 */
import { create } from "zustand";

export type Persona = "moonlight" | "zero_two";
export type LifeState =
  | "OFFLINE"
  | "BOOTING"
  | "IDLE"
  | "LISTENING"
  | "THINKING"
  | "SPEAKING"
  | "INTERRUPTED"
  | "SLEEPING"
  | "ERROR";
export type ViewMode = "sphere" | "ascii" | "both";

export interface EngineEvent {
  id: number;
  name: string;
  ts: number;
  data: Record<string, unknown>;
  demo?: boolean; // P7e: simulated heartbeat events are labeled
}

export interface Vitals {
  gpuUtil: number | null;
  gpuTemp: number | null;
  vramUsedMb: number | null;
  vramTotalMb: number | null;
  ts: number;
}

export interface WakeInfo {
  rms: number;
  captureGain: number | null;
  scores: { moonlight: number | null; zero_two: number | null };
  thresholds: { moonlight: number | null; zero_two: number | null };
  spike: number; // ts of last spike flash
  ts: number;
}

export interface Services {
  engine: boolean;
  asr: boolean;
  ttsQ: boolean;
  ttsFast: boolean;
  router: boolean;
}

export interface TurnRecord {
  ts: number;
  transcript: string;
  response: string;
  totalMs: number | null;
  ackMs: number | null;
}

export interface Emotion {
  energy: number;
  warmth: number;
  humor: number;
  confidence: number;
  curiosity: number;
  seriousness: number;
}

export interface ActivityLine {
  id: number;
  kind: "you" | "moonlight" | "recall" | "system" | "memory";
  text: string;
  ts: number;
  demo?: boolean;
}

const DEFAULT_EMOTION: Emotion = {
  energy: 0.3,
  warmth: 0.6,
  humor: 0.2,
  confidence: 0.5,
  curiosity: 0.4,
  seriousness: 0.3,
};

// state-driven motion table (P7b: breath/flow/turbulence/dissolve per state)
export interface SphereUniforms {
  breathRate: number; // breathing speed multiplier
  flowIn: number; // inward pull
  flowOut: number; // outward push
  turbulence: number; // chaotic scatter
  dissolve: number; // graph-ness (G warp adds more)
  contract: number; // sharp contraction (INTERRUPTED)
  dim: number; // 0..1 dimming (OFFLINE sleeps)
}
export const STATE_UNIFORMS: Record<LifeState, SphereUniforms> = {
  OFFLINE: {
    breathRate: 0.35,
    flowIn: 0,
    flowOut: 0,
    turbulence: 0,
    dissolve: 0,
    contract: 0,
    dim: 0.55,
  },
  BOOTING: {
    breathRate: 1.6,
    flowIn: 0.2,
    flowOut: 0,
    turbulence: 0.05,
    dissolve: 0.1,
    contract: 0,
    dim: 0.15,
  },
  IDLE: {
    breathRate: 1.0,
    flowIn: 0,
    flowOut: 0,
    turbulence: 0,
    dissolve: 0,
    contract: 0,
    dim: 0,
  },
  LISTENING: {
    breathRate: 1.3,
    flowIn: 0.85,
    flowOut: 0,
    turbulence: 0.04,
    dissolve: 0.06,
    contract: 0,
    dim: 0,
  },
  THINKING: {
    breathRate: 0.8,
    flowIn: 0.1,
    flowOut: 0,
    turbulence: 0.16,
    dissolve: 0.25,
    contract: 0,
    dim: 0,
  },
  SPEAKING: {
    breathRate: 1.5,
    flowIn: 0,
    flowOut: 0.9,
    turbulence: 0.06,
    dissolve: 0.04,
    contract: 0,
    dim: 0,
  },
  INTERRUPTED: {
    breathRate: 2.6,
    flowIn: 0.6,
    flowOut: 0,
    turbulence: 0.25,
    dissolve: 0,
    contract: 1,
    dim: 0.1,
  },
  ERROR: {
    breathRate: 0.5,
    flowIn: 0,
    flowOut: 0,
    turbulence: 0.3,
    dissolve: 0.2,
    contract: 0.35,
    dim: 0.45,
  },
  SLEEPING: {
    breathRate: 0.45,
    flowIn: 0,
    flowOut: 0,
    turbulence: 0,
    dissolve: 0.1,
    contract: 0,
    dim: 0.3,
  },
};

// captions under the sphere (the iconic build's voice)
export const STATE_CAPTION: Record<LifeState, string> = {
  OFFLINE: "OFFLINE · DEMO — observer mode",
  BOOTING: "WAKING / SYSTEMS ONLINE",
  IDLE: "STANDBY / CORE STABLE · AWAITING VOICE",
  LISTENING: "LISTENING / VOICE INPUT LIVE · CAPTURING",
  THINKING: "THINKING / COGNITION ACTIVE · ROUTING",
  SPEAKING: "RESPONDING / VOICE SYNTHESIS LIVE",
  INTERRUPTED: "INTERRUPTED / YIELDING TO VOICE",
  ERROR: "FAULT / SEE DEBUG (E)",
  SLEEPING: "SLEEPING / A SKY AT REST",
};

// ── P7b+ emotion helpers: dominant axis → word + color engine ─────────────
export const EMOTION_WORDS: Record<keyof Emotion, string> = {
  energy: "ALERT",
  warmth: "WARM",
  humor: "PLAYFUL",
  confidence: "ASSURED",
  curiosity: "CURIOUS",
  seriousness: "FOCUSED",
};
export function dominantEmotion(e: Emotion): string {
  let best: keyof Emotion = "energy";
  let max = -1;
  for (const k of Object.keys(EMOTION_WORDS) as Array<keyof Emotion>) {
    if (e[k] > max) {
      max = e[k];
      best = k;
    }
  }
  return EMOTION_WORDS[best];
}

interface HoloState {
  // connection
  sseOpen: boolean;
  online: boolean;
  mock: boolean;
  booted: boolean;
  reconnectIn: number; // P7e: seconds to next reconnect attempt
  demoMode: boolean; // P7e: observer heartbeat active

  // identity
  persona: Persona;
  personaColor: string;
  wakePhrase: string;
  // Phase 5 live voice status (read-only mirror of :8760/stats)
  powerMode: string | null;
  wakeLocked: boolean | null;
  activePersona: string | null;
  canvas: { visible: boolean; mode: string | null; dock: string | null; hasDocument: boolean } | null;
  autopilotEnabled: boolean | null;

  // life state machine (P7b)
  lifeState: LifeState;
  thinking: boolean;
  sleeping: boolean;
  interruptedUntil: number;
  fault: boolean;
  speakStartTs: number; // for "RESPONDING ~Ns"

  // derived pipeline signals
  speaking: boolean;
  listening: boolean;
  mouth: number;
  micRms: number;
  vadState: "silence" | "voice" | "speech";

  // emotion (P7b)
  emotion: Emotion;

  // fx counters
  wakeFlash: number;
  shockwave: number;
  verifyPulse: number; // SpeakerVerified → green pulse
  rejectLock: number; // SpeakerRejected → red lock
  clickRipple: number; // sphere click (interaction)

  // data
  events: EngineEvent[];
  vitals: Vitals;
  gpuHist: number[];
  wake: WakeInfo;
  services: Services;
  turns: TurnRecord[];
  latency: { last: number | null; p95: number | null; avg: number | null };
  spectrum: number[]; // 16 bands, derived from rms/mouth

  // transcript + activity (P7d)
  partial: string;
  transcript: string;
  response: string;
  lastResponse: string;
  activity: ActivityLine[];

  // P9b: RVC voice registry (read-only, from moonlight :9880/voices)
  voiceRegistry: {
    personas: Array<{
      id: string;
      display: string;
      loaded: boolean;
      engine: "ggml_cuda" | "gpt_sovits" | "pocket";
      weights: string;
      style: string;
    }>;
    workers: Array<{
      id: string;
      pocketVoice: string;
      supervisor: string;
      role: string;
    }>;
    ts: number;
  } | null;
  /** P9b: R toggles the read-only voice-registry panel */
  voicePanelOpen: boolean;
  setVoicePanelOpen: (v: boolean) => void;

  // view (P7a: sphere default; B = both side by side; ascii = fallback/A)
  view: ViewMode;
  autoAscii: boolean;
  fps: number;

  // P8 — deck options (key O) + UI hide (key H)
  uiVisible: boolean;
  optionsOpen: boolean;
  shapeLock: number | null; // null = auto-cycle; 0-5 = locked shape
  connDensity: number; // 0..1 — dot-connection line density
  colorIntensity: number; // 0..1 — emotion→color engine strength
  calmMode: boolean; // reduced motion
  showRings: boolean;
  /** P13: legacy look = the ORIGINAL P1 palette + soft cores (blue/red);
   *  off = film v3 wash (white-hot cores, violet/pink). Default ON. */
  legacyLook: boolean;
  setLegacyLook: (v: boolean) => void;
  showWave: boolean;
  showCaption: boolean;
  /** P8a: mind-graph view (shared — the sphere scene fades when GLOBAL) */
  graphView: "PERSONA" | "WARP" | "GLOBAL";
  setGraphView: (v: "PERSONA" | "WARP" | "GLOBAL") => void;
  /** P14-T7: active warp caption ("ENTERING GLOBAL" / "RETURNING TO CORE" /
   * "ENTERING MOONLIGHT" / "ENTERING ZERO TWO"); "" when not warping. */
  warpCaption: string;
  /** P8f: quality tier (F cycles; auto-degrades on low fps) */
  tier: "FULL" | "MED" | "LOW" | "TEXT";
  setTier: (t: "FULL" | "MED" | "LOW" | "TEXT") => void;
  /** P8e: SPACE pause */
  paused: boolean;
  setPaused: (v: boolean) => void;
  /** P8e: ? help overlay */
  helpOpen: boolean;
  setHelpOpen: (v: boolean) => void;
  /** P11a: THE DREAM SLEEP/WAKE — engine never publishes CoreSleep/CoreWake
   *  (dead vocabulary), so the client derives them: no real activity for
   *  sleepAfterMin minutes → sleeping=true (scene dissolves to a resting
   *  constellation); any real event/keystroke → wake flash + gather.
   *  (`sleeping` + `wakeFlash` reuse the existing coresleep/corewake paths.) */
  sleepAfterMin: number; // 0 = never sleep
  lastActivityTs: number; // epoch ms of last REAL activity
  setSleepAfterMin: (m: number) => void;
  markActivity: (demo?: boolean) => void;
  tickSleep: () => void; // call on an interval (1s)

  // actions
  ingestEvent: (
    name: string,
    data: Record<string, unknown>,
    ts?: number,
    demo?: boolean,
  ) => void;
  setVitals: (v: Partial<Vitals>) => void;
  setWake: (w: Partial<WakeInfo>) => void;
  setServices: (s: Partial<Services>) => void;
  setLiveStatus: (s: {
    powerMode?: string | null;
    wakeLocked?: boolean | null;
    activePersona?: string | null;
    canvas?: HoloState["canvas"];
    autopilotEnabled?: boolean | null;
  }) => void;
  setSseOpen: (o: boolean) => void;
  setOnline: (o: boolean) => void;
  setBooted: (b: boolean) => void;
  setView: (v: ViewMode, automatic?: boolean) => void;
  setFps: (f: number) => void;
  setReconnect: (sec: number) => void;
  pushActivity: (
    kind: ActivityLine["kind"],
    text: string,
    demo?: boolean,
  ) => void;
  togglePersona: () => void;
  // P8 options
  setUiVisible: (v: boolean) => void;
  setOptionsOpen: (v: boolean) => void;
  setShapeLock: (i: number | null) => void;
  setConnDensity: (v: number) => void;
  setColorIntensity: (v: number) => void;
  setCalmMode: (v: boolean) => void;
  setShowRings: (v: boolean) => void;
  setShowWave: (v: boolean) => void;
  setShowCaption: (v: boolean) => void;
  setVoiceRegistry: (r: HoloState["voiceRegistry"]) => void;
}

let evId = 0;
let actId = 0;
const EVENT_CAP = 80;
const ACTIVITY_CAP = 24;

const PERSONA_COLORS: Record<Persona, string> = {
  moonlight: "#C4B5FD",
  zero_two: "#F472B6",
};
const PERSONA_WAKE: Record<Persona, string> = {
  moonlight: "hey moonlight",
  zero_two: "hey zero two",
};

// ── P7b: pure life-state derivation ────────────────────────────────────────
function deriveLife(s: {
  booted: boolean;
  online: boolean;
  sseOpen: boolean;
  fault: boolean;
  interruptedUntil: number;
  thinking: boolean;
  sleeping: boolean;
  speaking: boolean;
  listening: boolean;
}): LifeState {
  if (s.fault) return "ERROR";
  if (!s.booted) return "BOOTING";
  if (!s.online && !s.sseOpen) return "OFFLINE";
  if (Date.now() / 1000 < s.interruptedUntil) return "INTERRUPTED";
  if (s.sleeping) return "SLEEPING";
  if (s.speaking) return "SPEAKING";
  if (s.thinking) return "THINKING";
  if (s.listening) return "LISTENING";
  return "IDLE";
}

// ── synthetic mouth envelope (derived speaking signal) ─────────────────────
let envT = 0;
let envWords = 8;
function mouthEnvelope(speaking: boolean): number {
  if (!speaking) {
    envT = 0;
    return 0;
  }
  envT += 1 / 30;
  const rate = 0.8 + Math.min(1.6, envWords / 12);
  const a = Math.sin(envT * rate * Math.PI * 2 * 2.1);
  const b = Math.sin(envT * rate * Math.PI * 2 * 3.7 + 1.3);
  const v = 0.5 + 0.28 * a + 0.22 * b;
  return Math.max(0.05, Math.min(1, v));
}

export const useHolo = create<HoloState>((set, get) => ({
  sseOpen: false,
  online: false,
  mock: false,
  booted: false,
  reconnectIn: 0,
  demoMode: false,

  persona: "moonlight",
  personaColor: PERSONA_COLORS.moonlight,
  wakePhrase: PERSONA_WAKE.moonlight,
  powerMode: null,
  wakeLocked: null,
  activePersona: null,
  canvas: null,
  autopilotEnabled: null,

  lifeState: "BOOTING",
  thinking: false,
  sleeping: false,
  interruptedUntil: 0,
  fault: false,
  speakStartTs: 0,

  // P11a: derived sleep (THE DREAM) — default 8 min, 0 disables
  sleepAfterMin: 8,
  lastActivityTs: Date.now(),

  speaking: false,
  listening: false,
  mouth: 0,
  micRms: 0,
  vadState: "silence",

  emotion: { ...DEFAULT_EMOTION },

  wakeFlash: 0,
  shockwave: 0,
  verifyPulse: 0,
  rejectLock: 0,
  clickRipple: 0,

  events: [],
  vitals: {
    gpuUtil: null,
    gpuTemp: null,
    vramUsedMb: null,
    vramTotalMb: null,
    ts: 0,
  },
  gpuHist: [],
  wake: {
    rms: 0,
    captureGain: null,
    scores: { moonlight: null, zero_two: null },
    thresholds: { moonlight: 0.3, zero_two: 0.3 },
    spike: 0,
    ts: 0,
  },
  services: {
    engine: false,
    asr: false,
    ttsQ: false,
    ttsFast: false,
    router: false,
  },
  turns: [],
  latency: { last: null, p95: null, avg: null },
  spectrum: new Array(16).fill(0),

  partial: "",
  transcript: "",
  response: "",
  lastResponse: "",
  activity: [],

  // P9b: voice registry (read-only mirror of moonlight :9880/voices)
  voiceRegistry: null,
  voicePanelOpen: false,

  view: "sphere", // P7a: sphere default; B = both side by side; ascii = fallback/A
  autoAscii: false,
  fps: 60,

  // P8 options defaults
  uiVisible: true,
  optionsOpen: false,
  shapeLock: null,
  connDensity: 0.5,
  colorIntensity: 0.6,
  calmMode: false,
  showRings: true,
  legacyLook: true,
  setLegacyLook: (v) => set({ legacyLook: v }),
  showWave: true,
  showCaption: true,
  graphView: "PERSONA",
  warpCaption: "",

  ingestEvent: (name, data, ts, demo) => {
    const now = ts ?? Date.now() / 1000;
    const n = name.toLowerCase();
    // P9a gauntlet fix: the real engine sends snake_case names (avatar_state,
    // audio_level, system_fault, core_wake …). Normalizing underscores out
    // here means every existing case keeps working for both mock and live.
    const nn = n.replace(/_/g, "");
    const s = get();

    const events = [
      { id: ++evId, name, ts: now, data, demo },
      ...s.events,
    ].slice(0, EVENT_CAP);
    const patch: Partial<HoloState> = { events };

    // P11a: real activity keeps her awake — EXCEPT the 10Hz idle heartbeat
    // stream (avatar_state) and 20Hz audio_level: those are her breathing,
    // not interaction. Demo frames never count.
    if (!demo && nn !== "avatarstate" && nn !== "audiolevel") {
      if (s.sleeping) {
        // WAKE — the constellation gathers itself back into a being
        patch.sleeping = false;
        patch.wakeFlash = s.wakeFlash + 1;
      }
      patch.lastActivityTs = Date.now();
    }

    switch (nn) {
      case "wakedetected": {
        const persona = data?.persona === "zero_two" ? "zero_two" : "moonlight";
        patch.persona = persona;
        patch.personaColor = PERSONA_COLORS[persona];
        patch.wakePhrase = PERSONA_WAKE[persona];
        patch.wakeFlash = s.wakeFlash + 1;
        patch.listening = true;
        if (!demo) patch.fault = false; // healthy wake clears a latch
        break;
      }
      case "speechdetected":
        patch.listening = true;
        break;
      case "asrpartial":
        patch.partial = String(data?.text ?? data?.partial ?? "");
        patch.listening = true;
        break;
      case "asrcompleted":
        patch.partial = "";
        patch.transcript = String(data?.transcript ?? data?.text ?? "");
        patch.listening = false;
        if (!demo)
          get().pushActivity(
            "you",
            get().transcript || String(data?.text ?? ""),
            demo,
          );
        break;
      case "llmstarted":
        patch.thinking = true;
        patch.response = "";
        break;
      case "llmtoken":
        patch.response = s.response + String(data?.token ?? data?.text ?? "");
        break;
      case "llmfinished":
        patch.lastResponse = s.response;
        patch.thinking = false;
        break;
      case "ttsstarted":
        patch.speaking = true;
        patch.thinking = false;
        patch.speakStartTs = now;
        envWords = (s.lastResponse || s.response || "hello").split(
          /\s+/,
        ).length;
        if (s.lastResponse || s.response) {
          get().pushActivity(
            "moonlight",
            (s.lastResponse || s.response).slice(0, 72),
            demo,
          );
        }
        break;
      case "ttssentenceplayed":
        patch.speaking = true;
        break;
      case "ttsfinished":
        patch.speaking = false;
        patch.mouth = 0;
        break;
      case "userinterrupted":
        patch.speaking = false;
        patch.shockwave = s.shockwave + 1;
        patch.mouth = 0;
        patch.interruptedUntil = Date.now() / 1000 + 0.6;
        break;
      // THE DREAM — sleep/wake: dissolve into a resting sky, gather back
      case "coresleep":
        patch.sleeping = true;
        patch.listening = false;
        patch.thinking = false;
        patch.speaking = false;
        patch.mouth = 0;
        break;
      case "corewake":
        patch.sleeping = false;
        patch.wakeFlash = s.wakeFlash + 1; // the wake moment: flash + spin-up
        break;
      case "speakerverified":
        patch.verifyPulse = s.verifyPulse + 1;
        break;
      case "speakerrejected":
        patch.rejectLock = s.rejectLock + 1;
        break;
      case "systemfault":
      case "systemerror":
        patch.fault = true;
        if (!demo)
          get().pushActivity(
            "system",
            String(data?.error ?? "engine fault"),
            demo,
          );
        break;
      case "audiolevel": {
        // REAL playback RMS @20Hz — overrides the synthetic envelope
        const level = typeof data?.level === "number" ? data.level : 0;
        set({ mouth: level, speaking: level > 0.02 });
        return;
      }
      // ── P10: turn-scoped events (voice-loop bridge + engine bus) ──────
      case "commandready": {
        // silence detected → command batched; the gap between speech-end
        // and ASR result should read as THINKING, not idle
        const dur = typeof data?.duration === "number" ? data.duration : null;
        patch.listening = false;
        patch.thinking = true;
        if (!demo) {
          get().pushActivity(
            "system",
            dur === null
              ? "command batched"
              : `command batched · ${dur.toFixed(1)}s audio`,
            demo,
          );
        }
        break;
      }
      case "asrtimeout": {
        // ASR partial stall — engine restarts ASR + batch-retries
        const speechS =
          typeof data?.speech_s === "number" ? data.speech_s : null;
        if (!demo) {
          get().pushActivity(
            "system",
            speechS === null
              ? "asr stall — restarting"
              : `asr stall ${speechS.toFixed(1)}s — restarting`,
            demo,
          );
        }
        break;
      }
      case "turncomplete": {
        // every turn ends — resilience fallback: close the speaking/
        // thinking window even if TTSFinished/VoiceLoopComplete was missed
        patch.speaking = false;
        patch.thinking = false;
        patch.listening = false;
        patch.mouth = 0;
        break;
      }
      case "togglechanged": {
        const key = String(data?.key ?? "?");
        const val = data?.value;
        if (!demo) {
          get().pushActivity(
            "system",
            `toggle ${key} = ${typeof val === "boolean" ? (val ? "on" : "off") : String(val)}`,
            demo,
          );
        }
        break;
      }
      case "asrhealthmiss": {
        // voice-loop watchdog blip (timeline-visible, undeclared)
        if (!demo)
          get().pushActivity("system", "asr health miss — watchdog", demo);
        break;
      }
      default:
        break;
    }

    // emotion (P7b) — engine avatar_state carries a 6-axis vector; tolerant.
    // P9a gauntlet fix: the REAL engine (engines/core/engine.py) sends
    // snake_case "avatar_state" via SSE message frames; `nn` above strips
    // underscores so one case handles both mock ("avatarstate") and live.
    if (
      nn === "avatarstate" &&
      data?.emotion &&
      typeof data.emotion === "object"
    ) {
      const e = data.emotion as Record<string, unknown>;
      patch.emotion = {
        energy: num(e.energy, get().emotion.energy),
        warmth: num(e.warmth, get().emotion.warmth),
        humor: num(e.humor, get().emotion.humor),
        confidence: num(e.confidence, get().emotion.confidence),
        curiosity: num(e.curiosity, get().emotion.curiosity),
        seriousness: num(e.seriousness, get().emotion.seriousness),
      };
      // P9a: avatar_state also carries live mouth + speaking mode —
      // 10Hz ground truth. Only applied when not overridden by the 20Hz
      // audio_level tick (that case returns early above).
      if (typeof data?.mouth === "number") patch.mouth = data.mouth;
      if (data?.mode === "talking" && data.mouth === 0 && !get().speaking) {
        // engine says talking but level is 0 — keep SPEAKING state, mouth 0
        patch.speaking = true;
      }
    }

    set(patch);
    useHolo.setState((st) => ({ lifeState: deriveLife(st) }));

    // VoiceLoopComplete — turn record + latency + activity.
    // P9a gauntlet fix: the real engine (engines/voice/main.py:657) sends
    // `latency` in SECONDS (total_latency float). Mock sends ms. Values < 10
    // are seconds → scale to ms; >= 10 treated as ms already.
    if (nn === "voiceloopcomplete") {
      const rawLat = typeof data?.latency === "number" ? data.latency : null;
      const totalMs =
        rawLat === null
          ? null
          : rawLat < 10
            ? Math.round(rawLat * 1000)
            : Math.round(rawLat);
      const stageMs = (data?.stage_ms ?? {}) as Record<string, number>;
      const turn: TurnRecord = {
        ts: now,
        transcript: String(data?.transcript ?? ""),
        response: String(data?.response ?? ""),
        totalMs,
        ackMs: typeof stageMs.ack_ms === "number" ? stageMs.ack_ms : null,
      };
      const turns = [turn, ...get().turns].slice(0, 20);
      const totals = turns
        .map((t) => t.totalMs)
        .filter((x): x is number => x !== null);
      const sorted = [...totals].sort((a, b) => a - b);
      set({
        turns,
        latency: {
          last: totalMs,
          p95: sorted.length
            ? sorted[
                Math.min(sorted.length - 1, Math.floor(0.95 * sorted.length))
              ]
            : null,
          avg: totals.length
            ? Math.round(totals.reduce((a, b) => a + b, 0) / totals.length)
            : null,
        },
      });
    }
  },

  setVitals: (v) => {
    const vit = { ...get().vitals, ...v, ts: Date.now() / 1000 };
    const gpuHist =
      v.gpuUtil !== undefined && v.gpuUtil !== null
        ? [...get().gpuHist, v.gpuUtil].slice(-60)
        : get().gpuHist;
    set({ vitals: vit, gpuHist });
  },
  setWake: (w) => {
    const prev = get().wake;
    const rms = w.rms === undefined ? prev.rms : w.rms;
    const spike = rms > 0.14 && prev.rms <= 0.14 ? Date.now() : prev.spike;
    const vad = rms > 0.08 ? (rms > 0.16 ? "speech" : "voice") : "silence";
    set({
      wake: { ...prev, ...w, rms, spike, ts: Date.now() / 1000 },
      micRms: rms,
      vadState: vad,
    });
  },
  setServices: (sv) => set({ services: { ...get().services, ...sv } }),
  setLiveStatus: (live) => {
    const patch: Partial<HoloState> = {};
    if (live.powerMode !== undefined) patch.powerMode = live.powerMode;
    if (live.wakeLocked !== undefined) patch.wakeLocked = live.wakeLocked;
    if (live.activePersona !== undefined) patch.activePersona = live.activePersona;
    if (live.canvas !== undefined) patch.canvas = live.canvas;
    if (live.autopilotEnabled !== undefined) patch.autopilotEnabled = live.autopilotEnabled;
    if (Object.keys(patch).length) set(patch);
  },
  setSseOpen: (o) => {
    set({ sseOpen: o });
    if (o) {
      set({ online: true, demoMode: false, reconnectIn: 0 });
    }
    useHolo.setState((st) => ({ lifeState: deriveLife(st) }));
  },
  setOnline: (o) => {
    set({ online: o });
    useHolo.setState((st) => ({ lifeState: deriveLife(st) }));
  },
  setBooted: (b) => {
    set({ booted: b });
    useHolo.setState((st) => ({ lifeState: deriveLife(st) }));
  },
  setView: (v, automatic = false) =>
    set({ view: v, autoAscii: automatic && v === "ascii" }),
  setFps: (f) => set({ fps: f }),
  setReconnect: (sec) =>
    set({ reconnectIn: sec, demoMode: sec > 0 && !get().mock }),
  pushActivity: (kind, text, demo) => {
    const line: ActivityLine = {
      id: ++actId,
      kind,
      text: text.slice(0, 90),
      ts: Date.now() / 1000,
      demo,
    };
    set({ activity: [line, ...get().activity].slice(0, ACTIVITY_CAP) });
  },
  togglePersona: () => {
    const p = get().persona === "moonlight" ? "zero_two" : "moonlight";
    set({
      persona: p,
      personaColor: PERSONA_COLORS[p],
      wakePhrase: PERSONA_WAKE[p],
    });
  },
  setUiVisible: (v) => set({ uiVisible: v }),
  setOptionsOpen: (v) => set({ optionsOpen: v }),
  setShapeLock: (i) => set({ shapeLock: i }),
  setConnDensity: (v) => set({ connDensity: Math.max(0, Math.min(1, v)) }),
  setColorIntensity: (v) =>
    set({ colorIntensity: Math.max(0, Math.min(1, v)) }),
  setCalmMode: (v) => set({ calmMode: v }),
  setShowRings: (v) => set({ showRings: v }),
  setShowWave: (v) => set({ showWave: v }),
  setShowCaption: (v) => set({ showCaption: v }),

  // P9b: read-only voice registry from moonlight TTS :9880/voices
  setVoiceRegistry: (r) => set({ voiceRegistry: r }),
  setVoicePanelOpen: (v) => set({ voicePanelOpen: v }),
  setGraphView: (v) => set({ graphView: v }),
  tier: "FULL",
  setTier: (t) => set({ tier: t }),
  paused: false,
  setPaused: (v) => set({ paused: v }),

  // ── P11a: derived SLEEP/WAKE (THE DREAM — engine never publishes it) ──
  setSleepAfterMin: (m) => set({ sleepAfterMin: Math.max(0, Math.round(m)) }),
  markActivity: (demo) => {
    // demo heartbeats / synthetic pulses are NOT real activity
    if (demo) return;
    const s = get();
    if (s.sleeping) {
      // WAKE — the constellation gathers itself back into a being
      set({
        sleeping: false,
        wakeFlash: s.wakeFlash + 1,
        lastActivityTs: Date.now(),
      });
      useHolo.setState((st) => ({ lifeState: deriveLife(st) })); // P11a-fix: WAKE must re-derive
    } else {
      set({ lastActivityTs: Date.now() });
    }
  },
  tickSleep: () => {
    const s = get();
    if (s.sleeping || s.sleepAfterMin <= 0 || !s.online) return; // offline ≠ resting
    if (s.lifeState === "BOOTING") return;
    const idleMs = Date.now() - s.lastActivityTs;
    if (idleMs > s.sleepAfterMin * 60_000) {
      set({
        sleeping: true,
        listening: false,
        thinking: false,
        speaking: false,
        mouth: 0,
      });
      useHolo.setState((st) => ({ lifeState: deriveLife(st) })); // P11a-fix: SLEEP must re-derive
    }
  },
  helpOpen: false,
  setHelpOpen: (v) => set({ helpOpen: v }),
}));

function num(v: unknown, fallback: number): number {
  return typeof v === "number" && isFinite(v) ? v : fallback;
}

// ── 15Hz derived tick: mouth envelope + spectrum (cheap; idle-skipped) ──────
// Spec: SSE→render throttled. Every setState re-renders ALL subscribers — at
// 30Hz this was the biggest CPU cost. Now 15Hz + change-gated (no write when
// the visual values didn't move) — mouth reads stay live via a non-reactive
// mutable channel (ref-style) so smoothness is unaffected.
export const mouthLive = { v: 0 }; // scene reads this directly — no React churn
let mouthTimer: number | null = null;
let lastSpec = 0;
export function startMouthTicker() {
  if (mouthTimer !== null) return;
  mouthTimer = window.setInterval(() => {
    const s = useHolo.getState();
    const speaking = s.speaking;
    const mouth = speaking ? mouthEnvelope(true) : 0;
    mouthLive.v = mouth; // non-reactive — the scene reads this
    // spectrum: 16 bands derived from rms + mouth (engine has no spectrum feed).
    // Only push to the store when it meaningfully changed (gate React renders).
    const nowMs = Date.now();
    const spec =
      speaking || s.micRms > 0.02
        ? s.spectrum.map((_, i) => {
            const base = speaking ? mouth : Math.min(1, s.micRms * 5);
            const w = Math.sin(
              (i / 16) * Math.PI * (2 + base * 3) + nowMs / 240 + i * 0.7,
            );
            return Math.max(
              0.02,
              Math.min(1, base * (0.35 + 0.65 * Math.abs(w))),
            );
          })
        : s.spectrum.map((v) => v * 0.82);
    const specDelta = s.spectrum.reduce(
      (acc, v, i) => acc + Math.abs(v - spec[i]),
      0,
    );
    const mouthDelta = Math.abs(mouth - s.mouth);
    if (mouthDelta > 0.01 || specDelta > 0.04 || nowMs - lastSpec > 900) {
      lastSpec = nowMs;
      useHolo.setState({ mouth, spectrum: spec });
    }
    // else: no write — the scene reads mouthLive (non-reactive), the HUD
    // re-reads the store only when the gate fires. Zero churn, still live.
  }, 66);
}
export function stopMouthTicker() {
  if (mouthTimer !== null) {
    window.clearInterval(mouthTimer);
    mouthTimer = null;
  }
}

// ── P7e: observer heartbeat — engine down ≠ dead UI ─────────────────────────
let observerTimer: number | null = null;
export function startObserverHeartbeat() {
  if (observerTimer !== null) return;
  let beat = 0;
  observerTimer = window.setInterval(() => {
    const s = useHolo.getState();
    if (s.sseOpen || s.mock) return; // live or hermetic — heartbeat stays off
    beat++;
    // gentle demo life: alternating activity + rms flutter, all labeled DEMO
    const st = useHolo.getState();
    st.setWake({ rms: 0.03 + Math.abs(Math.sin(beat / 3)) * 0.06 });
    if (beat % 4 === 0) {
      st.pushActivity("system", "observer heartbeat · demo pulse", true);
    }
  }, 2500);
}
export function stopObserverHeartbeat() {
  if (observerTimer !== null) {
    window.clearInterval(observerTimer);
    observerTimer = null;
  }
}

// ── mock generator (?mock=1) — hermetic, contract-identical engine sim ─────
let mockStarted = false;
export function startMock() {
  if (mockStarted) return;
  mockStarted = true;
  const params = new URLSearchParams(window.location.search);
  const pinGpu = params.get("gpu");
  useHolo.setState({ mock: true, online: true, sseOpen: true });
  // P13: test gate — verify scripts can pause the scripted cycle. Pausing
  // blocks both NEW cycles and the in-flight setTimeout script (push itself
  // gates), so sleep/wake drives are fully deterministic.
  // window.__holoMockPaused = true;
  (window as unknown as Record<string, unknown>).__holoMockPaused = false;
  const live = () => !(window as unknown as Record<string, unknown>).__holoMockPaused;
  const push = (name: string, data: Record<string, unknown> = {}) => {
    if (!live()) return;
    useHolo.getState().ingestEvent(name, data);
  };

  // vitals + wake + services
  // P14: mock-pause now freezes ALL mock writers (setVitals/setWake/setServices
  // ran outside the push gate and overwrote scripted drives mid-verify).
  window.setInterval(() => {
    if (!live()) return;
    useHolo.getState().setVitals({
      gpuUtil: pinGpu === null ? 35 + Math.random() * 30 : Number(pinGpu),
      gpuTemp: 52 + Math.random() * 8,
      vramUsedMb: 2100 + Math.random() * 500,
      vramTotalMb: 6144,
    });
  }, 1000);
  window.setInterval(() => {
    if (!live()) return; // P14: freeze under mock-pause (see vitals note)
    const base = Math.random();
    useHolo.getState().setWake({
      rms: Math.random() * 0.2,
      captureGain: 1.0,
      scores: {
        moonlight: +(base * 0.5).toFixed(2),
        zero_two: +(base * 0.32).toFixed(2),
      },
      thresholds: { moonlight: 0.3, zero_two: 0.32 },
    });
  }, 200);
  window.setInterval(() => {
    if (!live()) return; // P14: freeze under mock-pause (see vitals note)
    useHolo
      .getState()
      .setServices({
        engine: true,
        asr: true,
        ttsQ: true,
        ttsFast: Math.random() < 0.85,
        router: true,
      });
  }, 2000);

  // scripted conversation loop with full state coverage
  let demoTurn = 0;
  const lines = [
    "moonlight, what time is it",
    "hey moonlight, tell me about the mic fix",
    "zero two, status report",
  ];
  const cycle = () => {
    if (!live()) return; // P13: paused for deterministic verify drives
    demoTurn++;
    const persona = demoTurn % 3 === 0 ? "zero_two" : "moonlight";
    const text = lines[demoTurn % lines.length];
    push("WakeDetected", { persona, confidence: 0.9 });
    setTimeout(() => push("SpeakerVerified", { score: 0.87 }), 250);
    setTimeout(() => push("SpeechDetected", {}), 400);
    setTimeout(() => push("ASRPartial", { text: text.slice(0, 8) }), 900);
    setTimeout(() => push("ASRPartial", { text }), 1400);
    setTimeout(() => push("ASRCompleted", { transcript: text }), 1900);
    setTimeout(() => push("LLMStarted", {}), 2200);
    const reply =
      demoTurn % 3 === 0
        ? "All systems nominal, Starlight. The field is calm."
        : "It is late, Starlight. Time to rest.";
    reply.split(" ").forEach((w, i) => {
      setTimeout(
        () => push("LLMToken", { token: (i ? " " : "") + w }),
        2500 + i * 130,
      );
    });
    setTimeout(
      () => {
        push("LLMFinished", {});
        push("TTSStarted", { voice: persona === "zero_two" ? "mi" : "qiqi" });
      },
      2500 + reply.split(" ").length * 130 + 200,
    );
    setTimeout(() => push("TTSFinished", {}), 6300);
    setTimeout(
      () =>
        push("VoiceLoopComplete", {
          transcript: text,
          response: reply,
          latency: 3600 + Math.random() * 900,
          stage_ms: { ack_ms: 520 },
        }),
      6500,
    );
    // THE DREAM: she sleeps — the sphere dissolves into a resting
    // constellation — then gathers herself back on wake
    if (demoTurn % 2 === 1) {
      setTimeout(() => push("CoreSleep", {}), 8600);
      setTimeout(() => push("CoreWake", {}), 13800);
    }
    if (demoTurn % 5 === 4) setTimeout(() => push("UserInterrupted", {}), 7400);
    if (demoTurn % 7 === 6)
      setTimeout(() => push("SpeakerRejected", { score: 0.21 }), 800);
  };
  setTimeout(cycle, 900);
  window.setInterval(cycle, 16000);
}
