// §0 CONNECTION LAYER — SSE primary, REST polls, auto-reconnect w/ backoff.
// All paths go through the Vite dev proxy. Engine is read-only: we only GET
// (plus the two pre-existing experimental endpoints, gated in Controls).
import { useHolo, noteAvatarMouth, type Vitals, type ServiceState, type Turn } from "../store/holo";

const SSE_URL = "/engine/events";
const BACKOFF_MAX = 30_000;

let es: EventSource | null = null;
let backoff = 1000;
let reconnectTimer: number | null = null;
let lastEventAt = 0;

function connectSSE() {
  if (es) { es.close(); es = null; }
  es = new EventSource(SSE_URL);

  es.onopen = () => {
    backoff = 1000;
    useHolo.getState().setOnline(true);
    useHolo.getState().setService("engine", true);
  };

  es.onmessage = (msg) => {
    lastEventAt = Date.now();
    try {
      const d = JSON.parse(msg.data);
      const name = d.event ?? d.type ?? d.name ?? "unknown";
      const ts = typeof d.ts === "number" ? d.ts : Date.now() / 1000;
      if (name === "avatar_state") noteAvatarMouth();
      useHolo.getState().ingest(name, d, ts);
    } catch {
      // tolerant: unparseable frame → ignore
    }
  };

  es.onerror = () => {
    es?.close();
    es = null;
    scheduleReconnect();
  };
}

function scheduleReconnect() {
  if (reconnectTimer) return;
  reconnectTimer = window.setTimeout(() => {
    reconnectTimer = null;
    connectSSE();
  }, backoff);
  backoff = Math.min(backoff * 2, BACKOFF_MAX);
}

// ─── REST pollers ───────────────────────────────────────────────────────────
async function getJSON(url: string, timeoutMs = 4000): Promise<unknown | null> {
  const ctrl = new AbortController();
  const t = setTimeout(() => ctrl.abort(), timeoutMs);
  try {
    const r = await fetch(url, { signal: ctrl.signal, cache: "no-store", credentials: "same-origin", redirect: "error" });
    if (!r.ok) return null;
    const ct = r.headers.get("content-type") ?? "";
    if (!ct.includes("json")) return null; // router returns HTML → treat as down
    return await r.json();
  } catch {
    return null;
  } finally {
    clearTimeout(t);
  }
}

function poll(url: string, intervalMs: number, handler: (d: unknown) => void, service?: keyof ServiceState, failed?: () => void) {
  let running = false;
  const tick = async () => {
    if (running || document.hidden) return;
    running = true;
    try {
      const d = await getJSON(url);
      if (service) useHolo.getState().setService(service, d !== null);
      if (d !== null) handler(d); else failed?.();
    } finally { running = false; }
  };
  tick();
  return window.setInterval(tick, intervalMs);
}

// reachability probe — some services answer with HTML (the router), so a
// JSON-only check would mark them down even when they're up. Any HTTP
// response (even 404) means the service is reachable; only network failure
// or timeout means down.
async function getReachable(url: string, timeoutMs = 4000): Promise<boolean> {
  const ctrl = new AbortController();
  const t = setTimeout(() => ctrl.abort(), timeoutMs);
  try {
    await fetch(url, { signal: ctrl.signal, cache: "no-store", credentials: "same-origin", redirect: "error" });
    return true;
  } catch {
    return false;
  } finally {
    clearTimeout(t);
  }
}

function pollReachable(url: string, intervalMs: number, service: keyof ServiceState) {
  let running = false;
  const tick = async () => {
    if (running || document.hidden) return;
    running = true;
    try { useHolo.getState().setService(service, await getReachable(url)); }
    finally { running = false; }
  };
  tick();
  return window.setInterval(tick, intervalMs);
}

// p95 over a rolling window of turn latencies
const latWindow: Array<{ ack: number | null; first_audio: number | null; total: number | null }> = [];
function p95(vals: number[]): number | null {
  if (!vals.length) return null;
  const s = [...vals].sort((a, b) => a - b);
  return s[Math.min(s.length - 1, Math.floor(0.95 * s.length))];
}

function deriveLatency(timeline: Array<{ event: string; timestamp: number; data: Record<string, unknown> }>) {
  // find last turn: SpeechDetected/CommandReady → AckPlaying/TTSStarted → TTSFinished
  const st = useHolo.getState();
  let last: { ack: number | null; first_audio: number | null; total: number | null; ts: number } | null = null;

  let turnStart: number | null = null;
  let ack: number | null = null;
  let firstAudio: number | null = null;
  for (const e of timeline) {
    const n = e.event.toLowerCase();
    if (n === "speechdetected" || n === "commandready") { turnStart = e.timestamp; ack = null; firstAudio = null; }
    if (turnStart === null) continue;
    if ((n === "ackplaying" || n === "ttsstarted") && ack === null) ack = (e.timestamp - turnStart) * 1000;
    if (n === "ttssentenceplayed" && firstAudio === null) firstAudio = (e.timestamp - turnStart) * 1000;
    if (n === "ttsfinished" && turnStart !== null) {
      last = { ack, first_audio: firstAudio, total: (e.timestamp - turnStart) * 1000, ts: e.timestamp };
      turnStart = null;
    }
  }
  if (last) {
    latWindow.push({ ack: last.ack, first_audio: last.first_audio, total: last.total });
    if (latWindow.length > 40) latWindow.shift();
    st.setLatency({
      last,
      p95: {
        ack: p95(latWindow.map((x) => x.ack).filter((x): x is number => x !== null)),
        first_audio: p95(latWindow.map((x) => x.first_audio).filter((x): x is number => x !== null)),
        total: p95(latWindow.map((x) => x.total).filter((x): x is number => x !== null)),
      },
    });
    // buffer total latency for the sparkline trend
    if (last.total !== null) {
      const h = useHolo.getState().latHist;
      useHolo.setState({ latHist: [...h, last.total].slice(-40) });
    }
  }
}

// Seed turn history from /timeline VoiceLoopComplete records (deduped by ts).
// SSE-ingested turns and timeline-seeded turns merge without duplicates.
function seedTurnsFromTimeline(timeline: Array<{ event: string; timestamp: number; data: Record<string, unknown> }>) {
  const st = useHolo.getState();
  const existing = new Set(st.turns.map((t) => Math.round(t.ts * 1000)));
  const seeded: Turn[] = [];
  for (const e of timeline) {
    if (e.event.toLowerCase() !== "voiceloopcomplete") continue;
    const key = Math.round(e.timestamp * 1000);
    if (existing.has(key)) continue;
    const d = e.data ?? {};
    seeded.push({
      ts: e.timestamp,
      transcript: String(d.transcript ?? ""),
      response: String(d.response ?? ""),
      latency: typeof d.latency === "number" ? d.latency : null,
      stageMs: (d.stage_ms && typeof d.stage_ms === "object" ? d.stage_ms : {}) as Record<string, number>,
      textInput: Boolean(d.text_input),
    });
  }
  if (seeded.length) {
    const merged = [...st.turns, ...seeded].sort((a, b) => b.ts - a.ts).slice(0, 30);
    useHolo.setState({ turns: merged });
  }
}

let connectionsStarted = false; // guard: StrictMode double-mounts effects
export function startConnections() {
  if (connectionsStarted) return;
  connectionsStarted = true;
  connectSSE();

  // /engine/resources 1Hz — also buffer VRAM history for the sparkline
  poll("/engine/resources", 1000, (d) => {
    if (!d || typeof d !== "object" || !("gpu" in d) || !(d as Vitals).gpu) {
      useHolo.setState({vitalsConnected:false}); return;
    }
    useHolo.getState().setVitals(d as Vitals);
    const used = (d as Vitals)?.gpu?.vram_used_mb;
    if (typeof used === "number") {
      const h = useHolo.getState().vramHist;
      useHolo.setState({ vramHist: [...h, used].slice(-90) }); // 90s window
    }
  }, undefined, () => useHolo.setState({vitalsConnected:false}));

  // /engine/debug/wake 5Hz — shape may vary; tolerant
  let rmsTick = 0;
  poll("/engine/debug/wake", 200, (d) => {
    const o = d as Record<string, unknown>;
    const w = useHolo.getState().wake;
    const rms = typeof o.last_chunk_rms === "number" ? o.last_chunk_rms
      : typeof o.rms === "number" ? (o.rms as number) : w.rms;
    const scores = (o.scores && typeof o.scores === "object") ? (o.scores as Record<string, number>) : w.scores;
    const thresholds = (o.thresholds && typeof o.thresholds === "object") ? (o.thresholds as Record<string, number>) : w.thresholds;
    const spike = rms > 0.15 && w.rms <= 0.15 ? Date.now() : w.spike;
    useHolo.getState().setWake({
      rms,
      gain: typeof o.capture_gain === "number" ? (o.capture_gain as number) : w.gain,
      scores, thresholds, spike,
    });
    // buffer RMS for sparkline — downsample 5Hz→1Hz, 90s window
    if (++rmsTick % 5 === 0) {
      const h = useHolo.getState().rmsHist;
      useHolo.setState({ rmsHist: [...h, rms].slice(-90) });
    }
  });

  // /engine/timeline 2s
  poll("/engine/timeline", 2000, (d) => {
    const o = d as { timeline?: Array<{ event: string; timestamp: number; data: Record<string, unknown> }> };
    const tl = Array.isArray(o.timeline) ? o.timeline : [];
    useHolo.getState().setTimeline(tl);
    deriveLatency(tl);
    seedTurnsFromTimeline(tl);
  });

  // /engine/health 5s — also capture uptime
  poll("/engine/health", 5000, (d) => {
    const up = (d as { uptime_s?: number })?.uptime_s;
    if (typeof up === "number") useHolo.setState({ uptimeS: up });
  }, "engine");

  // /tts/admin/state 5s
  poll("/tts/admin/state", 5000, () => {}, "tts");

  // /fast/health 5s
  poll("/fast/health", 5000, () => {}, "fast");

  // ASR: :8765 is WebSocket-only (GET fails). Probe the HTTP health twin on
  // :8766 via the same proxy target family is NOT available through /asr,
  // so we mark asr by SSE liveness of the engine instead (graceful degrade).
  // We still attempt the proxy GET so a future HTTP health endpoint lights it.
  poll("/asr/health", 5000, () => {}, "asr");

  // /router/healthz 5s — OmniRouter (Next.js) serves /healthz + /status (200);
  // /health is a 404. Reachability probe tolerates the HTML body.
  pollReachable("/router/healthz", 5000, "router");

  // total-loss watchdog: no SSE events for 8s → offline overlay (keep last state).
  // P135: the engine emits SSE *comments* (": keepalive") while idle, which never
  // fire onmessage — so an OPEN stream with no data events is still alive.
  // Only declare offline when the stream itself is not open.
  setInterval(() => {
    const st = useHolo.getState();
    const streamOpen = es !== null && es.readyState === EventSource.OPEN;
    const silent = Date.now() - lastEventAt > 8000;
    if (silent && !streamOpen && st.online) st.setOnline(false);
    if (streamOpen && !st.online) st.setOnline(true);
  }, 2000);
}
