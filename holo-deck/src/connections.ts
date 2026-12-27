/**
 * CONNECTIONS — SSE + GET polls + service probes. READ-ONLY by
 * construction: no POST/PUT/DELETE anywhere in this module.
 *
 * P7e — reconnect countdown: when SSE drops, a 1s ticker counts down to the
 * next attempt; the store exposes reconnectIn for the UI badge.
 */
import { useHolo } from "./store";

let started = false;
let sse: EventSource | null = null;
let backoff = 1000;
let reconnectTimer: number | null = null;
let countdownTimer: number | null = null;

function startCountdown(seconds: number) {
  if (countdownTimer !== null) window.clearInterval(countdownTimer);
  let left = seconds;
  useHolo.getState().setReconnect(left);
  countdownTimer = window.setInterval(() => {
    left -= 1;
    useHolo.getState().setReconnect(Math.max(0, left));
    if (left <= 0 && countdownTimer !== null) {
      window.clearInterval(countdownTimer);
      countdownTimer = null;
    }
  }, 1000);
}

function connectSSE() {
  if (sse) { sse.close(); sse = null; }
  sse = new EventSource("/engine/events");
  sse.onopen = () => {
    backoff = 1000;
    useHolo.getState().setSseOpen(true);
  };
  sse.onmessage = (msg) => {
    try {
      const d = JSON.parse(msg.data);
      const name = String(d?.event ?? d?.type ?? d?.name ?? "");
      if (!name) return;
      const ts = typeof d?.ts === "number" ? d.ts : typeof d?.timestamp === "number" ? d.timestamp : undefined;
      useHolo.getState().ingestEvent(name, d, ts);
    } catch {
      /* tolerant: ignore malformed frames */
    }
  };
  sse.onerror = () => {
    useHolo.getState().setSseOpen(false);
    useHolo.getState().setOnline(false);
    sse?.close();
    sse = null;
    // P7e: show the countdown, then retry with backoff
    startCountdown(Math.round(backoff / 1000));
    scheduleReconnect();
  };
}

function scheduleReconnect() {
  if (reconnectTimer !== null) return;
  reconnectTimer = window.setTimeout(() => {
    reconnectTimer = null;
    connectSSE();
  }, backoff);
  backoff = Math.min(backoff * 2, 15000);
}

async function getJSON(url: string, timeoutMs = 4000): Promise<unknown | null> {
  const ctrl = new AbortController();
  const t = setTimeout(() => ctrl.abort(), timeoutMs);
  try {
    const r = await fetch(url, { signal: ctrl.signal });
    if (!r.ok) return null;
    const ct = r.headers.get("content-type") ?? "";
    if (!ct.includes("json")) return null;
    return await r.json();
  } catch {
    return null;
  } finally {
    clearTimeout(t);
  }
}

// reachability probe — some services answer HTML; any HTTP = up
async function getReachable(url: string, timeoutMs = 3000): Promise<boolean> {
  const ctrl = new AbortController();
  const t = setTimeout(() => ctrl.abort(), timeoutMs);
  try {
    await fetch(url, { signal: ctrl.signal });
    return true;
  } catch {
    return false;
  } finally {
    clearTimeout(t);
  }
}

const seenTurns = new Set<number>();

export function startConnections() {
  if (started) return;
  started = true;
  connectSSE();

  // P11a: derived SLEEP/WAKE ticker — 1s check on the idle timer
  window.setInterval(() => useHolo.getState().tickSleep(), 1000);

  // /resources 1s → vitals + gpu trend
  window.setInterval(async () => {
    const d = (await getJSON("/engine/resources")) as
      | { gpu?: { util?: number | null; temp?: number | null; vram_used_mb?: number | null; vram_total_mb?: number | null } }
      | null;
    if (!d?.gpu) return;
    useHolo.getState().setVitals({
      gpuUtil: typeof d.gpu.util === "number" ? d.gpu.util : null,
      gpuTemp: typeof d.gpu.temp === "number" ? d.gpu.temp : null,
      vramUsedMb: typeof d.gpu.vram_used_mb === "number" ? d.gpu.vram_used_mb : null,
      vramTotalMb: typeof d.gpu.vram_total_mb === "number" ? d.gpu.vram_total_mb : null,
    });
  }, 1000);

  // /debug/wake 200ms → mic rms + wake scores
  window.setInterval(async () => {
    const d = (await getJSON("/engine/debug/wake", 1500)) as
      | { last_chunk_rms?: number; rms?: number; capture_gain?: number;
          scores?: Record<string, number>; thresholds?: Record<string, number> }
      | null;
    if (!d) return;
    const rms = typeof d.last_chunk_rms === "number" ? d.last_chunk_rms : typeof d.rms === "number" ? d.rms : null;
    if (rms !== null) {
      const sc = d.scores ?? {};
      const th = d.thresholds ?? {};
      useHolo.getState().setWake({
        rms,
        captureGain: typeof d.capture_gain === "number" ? d.capture_gain : undefined,
        scores: {
          moonlight: typeof sc.moonlight === "number" ? sc.moonlight : null,
          zero_two: typeof sc.zero_two === "number" ? sc.zero_two : null,
        },
        thresholds: {
          moonlight: typeof th.moonlight === "number" ? th.moonlight : null,
          zero_two: typeof th.zero_two === "number" ? th.zero_two : null,
        },
      });
    }
  }, 200);

  // /timeline 2s → turns + latency (deduped)
  window.setInterval(async () => {
    const d = (await getJSON("/engine/timeline")) as
      | { timeline?: Array<{ event: string; timestamp: number; data: Record<string, unknown> }> }
      | null;
    if (!d?.timeline) return;
    for (const e of d.timeline) {
      if (e.event?.toLowerCase() !== "voiceloopcomplete") continue;
      const key = Math.round(e.timestamp * 1000);
      if (seenTurns.has(key)) continue;
      seenTurns.add(key);
      useHolo.getState().ingestEvent(e.event, e.data ?? {}, e.timestamp);
    }
  }, 2000);

  // /health 5s → engine truth
  window.setInterval(async () => {
    const d = await getJSON("/engine/health");
    useHolo.getState().setOnline(d !== null);
    useHolo.getState().setServices({ engine: d !== null });
  }, 5000);

  // Phase 5: voice status 5s → power mode, wake lock, persona and Canvas.
  window.setInterval(async () => {
    const d = (await getJSON("/voice/stats")) as
      | { power?: Record<string, unknown>; active_persona?: unknown; canvas?: unknown }
      | null;
    if (!d) return;
    const p = (d.power ?? {}) as Record<string, unknown>;
    const lock = (p.wake_lock ?? d.wake_lock ?? {}) as Record<string, unknown>;
    const canvas = (p.canvas ?? d.canvas ?? {}) as Record<string, unknown>;
    const mode = p.power_mode ?? p.requested_mode ?? d.power_mode;
    useHolo.getState().setLiveStatus({
      powerMode: typeof mode === "string" ? mode : null,
      wakeLocked: typeof lock.locked === "boolean" ? lock.locked : null,
      activePersona:
        typeof p.persona === "string" ? p.persona
          : typeof d.active_persona === "string" ? d.active_persona : null,
      canvas: typeof canvas === "object" && canvas !== null
        ? {
            visible: canvas.visible === true,
            mode: typeof canvas.mode === "string" ? canvas.mode : null,
            dock: typeof canvas.dock === "string" ? canvas.dock : null,
            hasDocument: canvas.has_document === true,
          }
        : null,
      autopilotEnabled:
        typeof (p.autopilot as Record<string, unknown> | undefined)?.enabled === "boolean"
          ? ((p.autopilot as Record<string, unknown>).enabled as boolean)
          : null,
    });
  }, 5000);

  // P7d: service probes 5s (all GET/reachability only)
  window.setInterval(async () => {
    const [asr, ttsQ, ttsFast, router] = await Promise.all([
      getReachable("/asr/health", 2500),
      getReachable("/tts/health", 2500),
      getReachable("/fast/health", 2500),
      getReachable("/router/healthz", 2500),
    ]);
    useHolo.getState().setServices({ asr, ttsQ, ttsFast, router });
  }, 5000);

  // boot one-shots
  // (P12: /engine/voice removed — engine has no /voice route; it 404'd every boot)
  getJSON("/engine/capabilities").then(() => {});

  // P9b: voice registry 30s → read-only mirror of starlight-gsv2-ggml :9880/voices
  const pullVoices = async () => {
    const d = (await getJSON("/moon/voices", 5000)) as Record<string, unknown> | null;
    if (!d || typeof d !== "object") return;
    const personas: Array<{ id: string; display: string; loaded: boolean; engine: "ggml_cuda" | "gpt_sovits" | "pocket"; weights: string; style: string }> = [];
    const workers: Array<{ id: string; pocketVoice: string; supervisor: string; role: string }> = [];
    const pushWorker = (id: string, wk: { pocket_voice?: string; supervisor?: string; role?: string }) =>
      workers.push({
        id,
        pocketVoice: wk.pocket_voice ?? id,
        supervisor: wk.supervisor ?? "—",
        role: wk.role ?? "",
      });
    // Native starlight-gsv2-ggml schema: { default, sample_rate, voices: [{ name, speed, top_k, emotions }] }
    if (Array.isArray(d.voices)) {
      const sr = typeof d.sample_rate === "number" ? `${Math.round(d.sample_rate / 1000)} kHz` : "32 kHz";
      for (const entry of d.voices) {
        const isObj = entry && typeof entry === "object";
        const id = isObj ? String((entry as { name?: unknown }).name ?? "") : String(entry ?? "");
        if (!id) continue;
        const emotions = isObj && Array.isArray((entry as { emotions?: unknown[] }).emotions)
          ? (entry as { emotions: unknown[] }).emotions.map(String).join(", ")
          : "default";
        const speed = isObj && typeof (entry as { speed?: unknown }).speed === "number"
          ? ` · ${(entry as { speed: number }).speed}×`
          : "";
        personas.push({
          id,
          display: id.replace(/_/g, " ").replace(/\b\w/g, (c) => c.toUpperCase()),
          loaded: true,
          engine: "ggml_cuda",
          weights: `GGML CUDA · ${sr}${speed}`,
          style: emotions,
        });
      }
    } else {
      for (const [id, v] of Object.entries(d)) {
        if (!v || typeof v !== "object") continue;
        const any = v as { loaded?: boolean; config?: string; weights?: string[] | string };
        if (typeof any.config === "string" || Array.isArray(any.weights) || typeof any.weights === "string") {
          const wArr = Array.isArray(any.weights) ? any.weights : typeof any.weights === "string" ? [any.weights] : [];
          const ckpt = wArr.find((w) => typeof w === "string" && w.endsWith(".pth")) ?? wArr[0] ?? "—";
          personas.push({
            id,
            display: id.replace(/_/g, " ").replace(/\b\w/g, (c) => c.toUpperCase()),
            loaded: any.loaded === true,
            engine: any.config ? "gpt_sovits" : "pocket",
            weights: String(ckpt),
            style: "",
          });
        } else if (id === "workers") {
          for (const [wid, wv] of Object.entries(v as Record<string, { pocket_voice?: string; supervisor?: string; role?: string }>)) {
            pushWorker(wid, wv);
          }
        } else {
          pushWorker(id, v as { pocket_voice?: string; supervisor?: string; role?: string });
        }
      }
    }
    if (personas.length + workers.length > 0) {
      useHolo.getState().setVoiceRegistry({ personas, workers, ts: Date.now() / 1000 });
    }
  };
  pullVoices();
  window.setInterval(pullVoices, 30000);
}
