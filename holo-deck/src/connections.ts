/**
 * CONNECTIONS — SSE + GET polls. READ-ONLY by construction: this module
 * contains no POST/PUT/DELETE anywhere.
 *
 *   EventSource /engine/events          live stream
 *   GET /engine/health        every 5s
 *   GET /engine/resources     every 1s
 *   GET /engine/debug/wake    every 200ms
 *   GET /engine/timeline      every 2s
 *   GET /engine/voice, /engine/capabilities   once on boot
 */
import { useHolo } from "./store";

let started = false;
let sse: EventSource | null = null;
let backoff = 1000;
let reconnectTimer: number | null = null;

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
    return await r.json();
  } catch {
    return null;
  } finally {
    clearTimeout(t);
  }
}

// latency from /timeline VoiceLoopComplete records (dedup by ts)
const seenTurns = new Set<number>();

export function startConnections() {
  if (started) return;
  started = true;
  connectSSE();

  // /resources 1s → vitals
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

  // /debug/wake 200ms → mic rms
  window.setInterval(async () => {
    const d = (await getJSON("/engine/debug/wake", 1500)) as
      | { last_chunk_rms?: number; rms?: number; capture_gain?: number }
      | null;
    if (!d) return;
    const rms = typeof d.last_chunk_rms === "number" ? d.last_chunk_rms : typeof d.rms === "number" ? d.rms : null;
    if (rms !== null) useHolo.getState().setWake({ rms, captureGain: typeof d.capture_gain === "number" ? d.capture_gain : undefined });
  }, 200);

  // /timeline 2s → turns + latency (seed history)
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

  // /health 5s → online truth
  window.setInterval(async () => {
    const d = await getJSON("/engine/health");
    useHolo.getState().setOnline(d !== null);
  }, 5000);

  // boot one-shots (informational)
  getJSON("/engine/voice").then(() => {});
  getJSON("/engine/capabilities").then(() => {});
}
