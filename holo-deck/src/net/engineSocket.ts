/**
 * HOLO-DECK — engine network layer.
 * WS primary (ws://127.0.0.1:8771/ws) → SSE fallback (/events) → REST pollers.
 * Poll rates EXACTLY per spec §2.1/§5:
 *   /health 1s · /resources 1s · /debug/wake 200ms · /timeline 2s · /capabilities 30s
 *   /status 5s (service dots) · /memory/search on demand only
 */
import { useEngine, type EngineEvent, type ServiceDot } from "../store/useEngine";

export const ENGINE = "http://127.0.0.1:8771";
const ENGINE_WS = "ws://127.0.0.1:8771/ws";
const ENGINE_SSE = "http://127.0.0.1:8771/events";
const VOICE_LOOP = "http://127.0.0.1:8760";

let ws: WebSocket | null = null;
let sse: EventSource | null = null;
let stopped = false;
let wsRetries = 0;
const timers: ReturnType<typeof setInterval>[] = [];

export async function jget(url: string, timeoutMs = 2500): Promise<unknown | null> {
  const ctl = new AbortController();
  const t = setTimeout(() => ctl.abort(), timeoutMs);
  try {
    const r = await fetch(url, { signal: ctl.signal });
    if (!r.ok) return null;
    return await r.json();
  } catch {
    return null;
  } finally {
    clearTimeout(t);
  }
}

// ── Event ingestion ──────────────────────────────────────────────────────────
function ingest(raw: unknown) {
  if (!raw || typeof raw !== "object") return;
  const e = raw as EngineEvent;
  if (!e.event || e.event === "_keepalive") return;
  useEngine.getState().handleEvent(e);
}

// ── WebSocket primary ────────────────────────────────────────────────────────
function connectWS() {
  if (stopped) return;
  useEngine.getState().setConn("connecting");
  try {
    ws = new WebSocket(ENGINE_WS);
  } catch {
    scheduleSSE();
    return;
  }
  ws.onopen = () => {
    wsRetries = 0;
    useEngine.getState().setConn("ws");
  };
  ws.onmessage = (m) => {
    try {
      ingest(JSON.parse(m.data));
    } catch {
      /* ignore malformed frame */
    }
  };
  ws.onclose = () => {
    ws = null;
    if (stopped) return;
    wsRetries += 1;
    // 3 fast retries, then fall back to SSE; keep trying WS in background
    if (wsRetries <= 3) {
      setTimeout(connectWS, 1000 * wsRetries);
    } else {
      scheduleSSE();
      setTimeout(connectWS, 15000); // slow background retry
    }
  };
  ws.onerror = () => {
    ws?.close();
  };
}

// ── SSE fallback ─────────────────────────────────────────────────────────────
function scheduleSSE() {
  if (stopped || sse) return;
  useEngine.getState().setConn("connecting");
  sse = new EventSource(ENGINE_SSE);
  sse.onopen = () => useEngine.getState().setConn("sse");
  sse.onmessage = (m) => {
    try {
      ingest(JSON.parse(m.data));
    } catch {
      /* ignore */
    }
  };
  sse.onerror = () => {
    sse?.close();
    sse = null;
    if (!stopped) {
      useEngine.getState().setConn("disconnected");
      setTimeout(scheduleSSE, 3000);
    }
  };
}

// ── REST pollers ─────────────────────────────────────────────────────────────
function startPollers() {
  const st = useEngine.getState();

  // /debug/wake @ 200ms (5Hz) — wake scores + RMS from the REAL voice loop
  timers.push(
    setInterval(async () => {
      const d = (await jget(`${VOICE_LOOP}/debug/wake`, 400)) as {
        wake?: { last_scores?: Record<string, number>; threshold?: Record<string, number> };
        capture?: { rms?: number };
      } | null;
      if (d?.wake?.last_scores) {
        useEngine
          .getState()
          .setWakeScores(
            d.wake.last_scores,
            d.wake.threshold ?? { moonlight: 0.3, zero_two: 0.15 },
            d.capture?.rms ?? 0
          );
        useEngine.getState().setMicRms(d.capture?.rms ?? 0);
      }
    }, 200)
  );

  // /health @ 1s — engine liveness + uptime
  timers.push(
    setInterval(async () => {
      const d = (await jget(`${ENGINE}/health`, 900)) as
        | { status?: string; uptime_s?: number }
        | null;
      const up = !!d && d.status === "ok";
      useEngine.getState().setEngineHealth(up, up ? d!.uptime_s ?? null : null);
    }, 1000)
  );

  // /resources @ 1s — GPU + per-engine VRAM
  timers.push(
    setInterval(async () => {
      const d = (await jget(`${ENGINE}/resources`, 1500)) as never;
      if (d) useEngine.getState().setResources(d);
    }, 1000)
  );

  // /status @ 5s — service dots (engine aggregates all ports)
  timers.push(
    setInterval(async () => {
      const d = (await jget(`${ENGINE}/status`, 3000)) as {
        services?: Record<string, { status: string }>;
      } | null;
      const portMap: Record<string, [string, number]> = {
        engine: ["ENGINE", 8771],
        asr_ws: ["ASR", 8765],
        tts_quality: ["TTS-Q", 9880],
        tts_fast: ["TTS-F", 9881],
        llm_router: ["ROUTER", 20128],
        local_llm: ["LOCAL", 8081],
      };
      const dots: ServiceDot[] = [];
      if (d?.services) {
        for (const [k, [name, port]] of Object.entries(portMap)) {
          dots.push({ name, port, up: d.services[k]?.status === "ok" });
        }
      }
      useEngine.getState().setServiceDots(dots);
    }, 5000)
  );

  // /timeline @ 2s — latency stats + per-stage breakdown (HOLO-DECK H2)
  timers.push(
    setInterval(async () => {
      const d = (await jget(`${ENGINE}/timeline`, 2500)) as {
        latency?: { last_ms?: number; p95_ms?: number; count?: number };
        stage_ms?: Record<string, number>;
      } | null;
      if (d?.latency) {
        useEngine.getState().setLatency({
          last_ms: d.latency.last_ms ?? null,
          p95_ms: d.latency.p95_ms ?? null,
          count: d.latency.count ?? 0,
        });
      }
      if (d?.stage_ms) {
        useEngine.getState().setStageMs(d.stage_ms);
      }
    }, 2000)
  );

  // /capabilities @ 30s — persona manifest (drives nameplate if engine disagrees)
  timers.push(
    setInterval(async () => {
      await jget(`${ENGINE}/capabilities`, 3000); // manifest cached by consumers
    }, 30000)
  );

  // /toggles @ 10s — keep ControlsBar LLM-mode chips in sync
  fetchToggles();
  timers.push(setInterval(() => void fetchToggles(), 10000));

  void st;
}

// ── Lifecycle ────────────────────────────────────────────────────────────────
export function startEngineSocket() {
  stopped = false;
  connectWS();
  startPollers();
}

export function stopEngineSocket() {
  stopped = true;
  timers.forEach(clearInterval);
  timers.length = 0;
  ws?.close();
  sse?.close();
  ws = null;
  sse = null;
}

// ── Commands (ControlsBar / P6) ──────────────────────────────────────────────
export function sendWsCommand(cmd: Record<string, unknown>): boolean {
  if (ws && ws.readyState === WebSocket.OPEN) {
    ws.send(JSON.stringify(cmd));
    return true;
  }
  return false;
}

export async function postToggle(key: string, value: unknown): Promise<boolean> {
  try {
    const r = await fetch(`${ENGINE}/toggles`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ key, value }),
    });
    if (r.ok) {
      // refresh store immediately
      const d = (await jget(`${ENGINE}/toggles`, 2000)) as {
        toggles?: Record<string, unknown>;
        providers?: Record<string, unknown>;
      } | null;
      if (d) useEngine.getState().setToggles({ ...d.toggles, ...d.providers });
    }
    return r.ok;
  } catch {
    return false;
  }
}

export async function fetchToggles(): Promise<Record<string, unknown>> {
  const d = (await jget(`${ENGINE}/toggles`, 2000)) as {
    toggles?: Record<string, unknown>;
    providers?: Record<string, unknown>;
  } | null;
  const merged = { ...(d?.toggles ?? {}), ...(d?.providers ?? {}) };
  useEngine.getState().setToggles(merged);
  return merged;
}

export async function syntheticTurn(persona: string, text: string): Promise<boolean> {
  try {
    const r = await fetch(`${ENGINE}/turn`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ persona, text }),
    });
    return r.ok;
  } catch {
    return false;
  }
}

export async function memorySearch(q: string): Promise<string> {
  const d = (await jget(`${ENGINE}/memory/search?q=${encodeURIComponent(q)}`, 30000)) as {
    results?: string;
    error?: string;
  } | null;
  return d?.results ?? d?.error ?? "no result";
}

// ── HOLO-DECK H3: voice-loop live config (:8760) ────────────────────────────
export interface VoiceConfig {
  vad?: { silence_threshold?: number; speech_confidence?: number };
  wake?: { threshold?: { moonlight?: number; zero_two?: number } };
  barge_in?: { rms_threshold?: number; rms_duration?: number };
}

export async function fetchVoiceConfig(): Promise<VoiceConfig | null> {
  return (await jget(`${VOICE_LOOP}/config`, 2500)) as VoiceConfig | null;
}

export async function postVoiceConfig(cfg: VoiceConfig): Promise<boolean> {
  try {
    const r = await fetch(`${VOICE_LOOP}/config`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(cfg),
    });
    return r.ok;
  } catch {
    return false;
  }
}
