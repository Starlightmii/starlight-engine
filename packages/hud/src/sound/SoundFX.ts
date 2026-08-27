/**
 * SoundFX — subtle synthesized audio feedback (Web Audio, no assets, no
 * endpoints). OFF by default; enable in Settings. Never interferes with her
 * TTS — these are short, quiet, high-frequency cues only.
 *
 * Cues:
 *   - wake:   soft two-note chime on WakeDetected
 *   - send:   tiny blip when the user sends a text message
 *   - error:  low thud on toast kind="error"
 */
let ctx: AudioContext | null = null;
let enabled = false;

const PREF_KEY = "holodeck.sound.v1";
try { enabled = localStorage.getItem(PREF_KEY) === "1"; } catch { /* private mode */ }

function ac(): AudioContext | null {
  if (typeof window === "undefined") return null;
  if (!ctx) {
    const AC = window.AudioContext || (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
    if (!AC) return null;
    ctx = new AC();
  }
  if (ctx.state === "suspended") void ctx.resume();
  return ctx;
}

function tone(freq: number, dur: number, gain: number, type: OscillatorType = "sine", delay = 0) {
  const a = ac();
  if (!a || !enabled) return;
  const t0 = a.currentTime + delay;
  const osc = a.createOscillator();
  const g = a.createGain();
  osc.type = type;
  osc.frequency.setValueAtTime(freq, t0);
  g.gain.setValueAtTime(0, t0);
  g.gain.linearRampToValueAtTime(gain, t0 + 0.012);
  g.gain.exponentialRampToValueAtTime(0.0001, t0 + dur);
  osc.connect(g).connect(a.destination);
  osc.start(t0);
  osc.stop(t0 + dur + 0.02);
}

export const SoundFX = {
  isEnabled: () => enabled,
  setEnabled(v: boolean) {
    enabled = v;
    try { localStorage.setItem(PREF_KEY, v ? "1" : "0"); } catch { /* ignore */ }
    if (v) SoundFX.send(); // audible confirmation of enabling
  },
  /** soft two-note chime — she heard you */
  wake() {
    tone(880, 0.16, 0.05, "sine", 0);
    tone(1318.5, 0.22, 0.045, "sine", 0.09);
  },
  /** tiny blip — your message was sent */
  send() {
    tone(1567.98, 0.07, 0.035, "sine", 0);
  },
  /** low thud — something went wrong */
  error() {
    tone(196, 0.22, 0.05, "sine", 0);
  },
};
