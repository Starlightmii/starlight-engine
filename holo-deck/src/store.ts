/**
 * HOLO-DECK STORE — read-only observation of the engine (:8771).
 *
 * SOURCES (GET + SSE only — never a write):
 *   EventSource /engine/events          primary live stream
 *   GET /engine/health                  5s
 *   GET /engine/resources               1s
 *   GET /engine/debug/wake              200ms
 *   GET /engine/timeline                2s
 *   GET /engine/voice                   on boot
 *   GET /engine/capabilities            on boot
 *
 * DERIVED when the engine omits a signal (client-side truth):
 *   speaking  = window(TTSStarted → TTSFinished)
 *   mouth     = synthetic envelope from sentence length while speaking
 *   listening = window(SpeechDetected → ASRCompleted)
 *
 * SSE→render is throttled: high-frequency fields (mouth, wake rms) update at
 * 30Hz max; low-frequency (events, panels) update per-event. This keeps the
 * render loop cheap without losing live feel.
 */
import { create } from "zustand";

export type Persona = "moonlight" | "zero_two";

export interface EngineEvent {
  id: number;
  name: string;
  ts: number; // epoch seconds
  data: Record<string, unknown>;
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
  ts: number;
}

export interface TurnRecord {
  ts: number;
  transcript: string;
  response: string;
  totalMs: number | null;
  ackMs: number | null;
}

interface HoloState {
  // connection
  sseOpen: boolean;
  online: boolean;
  mock: boolean; // ?mock=1 — hermetic client-side event generator

  // identity
  persona: Persona;
  personaColor: string; // css color, crossfaded on persona switch

  // derived pipeline state
  speaking: boolean;
  listening: boolean;
  mouth: number; // 0..1 envelope (drives waveform + ascii mouth)
  micRms: number; // 0..1 from /debug/wake (drives ripples)

  // wake flash / interrupt shockwave (monotonic counters — views watch them)
  wakeFlash: number;
  shockwave: number;

  // data
  events: EngineEvent[]; // cap 60
  vitals: Vitals;
  wake: WakeInfo;
  turns: TurnRecord[]; // cap 20
  latency: { last: number | null; p95: number | null };

  // transcript
  partial: string;
  transcript: string;
  response: string; // streamed LLM tokens
  lastResponse: string;

  // render mode (P4): holo | ascii; auto-switch can flip to ascii under load
  view: "holo" | "ascii";
  autoAscii: boolean; // true when the LAST switch was automatic (shows a toast)
  fps: number;

  // actions
  ingestEvent: (name: string, data: Record<string, unknown>, ts?: number) => void;
  setVitals: (v: Partial<Vitals>) => void;
  setWake: (w: Partial<WakeInfo>) => void;
  setSseOpen: (o: boolean) => void;
  setOnline: (o: boolean) => void;
  setView: (v: "holo" | "ascii", automatic?: boolean) => void;
  setFps: (f: number) => void;
}

let evId = 0;
const EVENT_CAP = 60;

const PERSONA_COLORS: Record<Persona, string> = {
  moonlight: "#C4B5FD",
  zero_two: "#F472B6",
};

// ── synthetic mouth envelope ────────────────────────────────────────────────
// While TTS plays we may not have real audio_level — derive a believable
// envelope from the sentence length: overlapping sine bursts whose rate
// scales with word count. Evaluated at 30Hz by the store tick (see below).
let envT = 0;
let envWords = 8;
function mouthEnvelope(speaking: boolean): number {
  if (!speaking) { envT = 0; return 0; }
  envT += 1 / 30;
  const rate = 0.8 + Math.min(1.6, envWords / 12); // Hz-ish
  const a = Math.sin(envT * rate * Math.PI * 2 * 2.1);
  const b = Math.sin(envT * rate * Math.PI * 2 * 3.7 + 1.3);
  const v = 0.5 + 0.28 * a + 0.22 * b;
  return Math.max(0.05, Math.min(1, v));
}

export const useHolo = create<HoloState>((set, get) => ({
  sseOpen: false,
  online: false,
  mock: false,

  persona: "moonlight",
  personaColor: PERSONA_COLORS.moonlight,

  speaking: false,
  listening: false,
  mouth: 0,
  micRms: 0,

  wakeFlash: 0,
  shockwave: 0,

  events: [],
  vitals: { gpuUtil: null, gpuTemp: null, vramUsedMb: null, vramTotalMb: null, ts: 0 },
  wake: { rms: 0, captureGain: null, ts: 0 },
  turns: [],
  latency: { last: null, p95: null },

  partial: "",
  transcript: "",
  response: "",
  lastResponse: "",

  view: "holo",
  autoAscii: false,
  fps: 60,

  ingestEvent: (name, data, ts) => {
    const now = ts ?? Date.now() / 1000;
    const n = name.toLowerCase();
    const s = get();

    const events = [{ id: ++evId, name, ts: now, data }, ...s.events].slice(0, EVENT_CAP);

    let patch: Partial<HoloState> = { events };

    switch (n) {
      case "wakedetected": {
        const persona = data?.persona === "zero_two" ? "zero_two" : "moonlight";
        patch.persona = persona;
        patch.personaColor = PERSONA_COLORS[persona];
        patch.wakeFlash = s.wakeFlash + 1;
        patch.listening = true;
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
        break;
      case "llmstarted":
        patch.response = "";
        break;
      case "llmtoken":
        patch.response = s.response + String(data?.token ?? data?.text ?? "");
        break;
      case "llmfinished":
        patch.lastResponse = patch.response ?? s.response;
        break;
      case "ttsstarted":
        patch.speaking = true;
        envWords = (s.lastResponse || s.response || "hello").split(/\s+/).length;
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
        break;
      default:
        break;
    }
    set(patch);

    // VoiceLoopComplete — full turn record + latency
    if (n === "voiceloopcomplete") {
      const totalMs = typeof data?.latency === "number" ? data.latency : null;
      const stageMs = (data?.stage_ms ?? {}) as Record<string, number>;
      const turn: TurnRecord = {
        ts: now,
        transcript: String(data?.transcript ?? ""),
        response: String(data?.response ?? ""),
        totalMs,
        ackMs: typeof stageMs.ack_ms === "number" ? stageMs.ack_ms : null,
      };
      const turns = [turn, ...get().turns].slice(0, 20);
      const totals = turns.map((t) => t.totalMs).filter((x): x is number => x !== null);
      const sorted = [...totals].sort((a, b) => a - b);
      set({
        turns,
        latency: {
          last: totalMs,
          p95: sorted.length ? sorted[Math.min(sorted.length - 1, Math.floor(0.95 * sorted.length))] : null,
        },
      });
    }
  },

  setVitals: (v) => set({ vitals: { ...get().vitals, ...v, ts: Date.now() / 1000 } }),
  setWake: (w) => set({ wake: { ...get().wake, ...w, ts: Date.now() / 1000 } }),
  setSseOpen: (o) => { set({ sseOpen: o }); if (o) set({ online: true }); },
  setOnline: (o) => set({ online: o }),
  setView: (v, automatic = false) => set({ view: v, autoAscii: automatic && v === "ascii" }),
  setFps: (f) => set({ fps: f }),
}));

// ── 30Hz mouth tick (drives the speaking envelope; cheap; skipped when idle) ─
let mouthTimer: number | null = null;
export function startMouthTicker() {
  if (mouthTimer !== null) return;
  mouthTimer = window.setInterval(() => {
    const s = useHolo.getState();
    if (s.speaking) useHolo.setState({ mouth: mouthEnvelope(true) });
    else if (s.mouth !== 0) useHolo.setState({ mouth: 0 });
  }, 33);
}
export function stopMouthTicker() {
  if (mouthTimer !== null) { window.clearInterval(mouthTimer); mouthTimer = null; }
}

// ── mock generator (?mock=1) — hermetic frontend testing without the engine ─
// Extra knobs (deterministic testing / demo):
//   ?gpu=NN   pins GPU util at NN (e.g. ?gpu=92 → auto-switch trips)
//   ?fpsHot=1 makes the mock report a collapsing fps (not needed — CPU
//             throttling covers that path)
let mockStarted = false;
export function startMock() {
  if (mockStarted) return;
  mockStarted = true;
  const params = new URLSearchParams(window.location.search);
  const pinGpu = params.get("gpu");
  useHolo.setState({ mock: true, online: true, sseOpen: true });
  const push = (name: string, data: Record<string, unknown> = {}) =>
    useHolo.getState().ingestEvent(name, data);

  // rolling fake vitals (pinned when ?gpu=NN)
  window.setInterval(() => {
    useHolo.getState().setVitals({
      gpuUtil: pinGpu !== null ? Number(pinGpu) : 35 + Math.random() * 30,
      gpuTemp: 52 + Math.random() * 8,
      vramUsedMb: 2100 + Math.random() * 500,
      vramTotalMb: 6144,
    });
  }, 1000);
  window.setInterval(() => {
    useHolo.getState().setWake({ rms: Math.random() * 0.2, captureGain: 1.0 });
  }, 200);

  // scripted conversation loop
  const cycle = () => {
    push("WakeDetected", { persona: Math.random() < 0.75 ? "moonlight" : "zero_two" });
    setTimeout(() => push("SpeechDetected", {}), 400);
    setTimeout(() => push("ASRPartial", { text: "moonlight, what" }), 900);
    setTimeout(() => push("ASRPartial", { text: "moonlight, what time is it" }), 1400);
    setTimeout(() => push("ASRCompleted", { transcript: "moonlight, what time is it" }), 1900);
    setTimeout(() => push("LLMStarted", {}), 2200);
    const reply = "It is late, Starlight. Time to rest.";
    reply.split(" ").forEach((w, i) => {
      setTimeout(() => push("LLMToken", { token: (i ? " " : "") + w }), 2500 + i * 130);
    });
    setTimeout(() => {
      push("LLMFinished", {});
      push("TTSStarted", { voice: "qiqi" });
    }, 2500 + reply.split(" ").length * 130 + 200);
    setTimeout(() => push("TTSFinished", {}), 6200);
    setTimeout(() => push("VoiceLoopComplete", {
      transcript: "moonlight, what time is it",
      response: reply,
      latency: 3800 + Math.random() * 900,
    }), 6400);
    if (Math.random() < 0.2) setTimeout(() => push("UserInterrupted", {}), 7500);
  };
  setTimeout(cycle, 800);
  window.setInterval(cycle, 16000);
}
