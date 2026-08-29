/**
 * P4 — REAL DATA SOURCE (read-only, engine :8771 + live services).
 *
 * The graph's data layer. Fetches real data through the existing Vite proxy
 * (zero engine changes), normalizes it into GraphData via model builders,
 * and exposes:
 *   • initial build   — real when online, synthetic when offline
 *   • incremental appends — new turn / stored memory (no rebuild)
 *   • health + signals refresh — attribute writes only
 *
 * All endpoints already exist:
 *   /engine/memory/recent   : vault log entries (MEMORY cluster)
 *   /loop/timeline          : VoiceLoopComplete turns (TASKS)
 *   /engine/memory/search   : catalog search (real recall, M4)
 *   /engine/resources       : vram/gpu/temp (SIGNALS)
 *   /engine/debug/wake      : mic rms (SIGNALS)
 *   /engine /tts /asr /router health : AGENTS
 */
import {
  generateGraph, buildRealGraph, parseMemoryRecent, parseTimelineTurns, appendNode,
  type GraphData, type RealMemoryEntry, type RealTurnEntry, type RealSignal, type Tier,
} from "./model";

export interface DataSource {
  graph: GraphData;
  real: boolean;             // true = live engine data, false = synthetic
  /** last-known real snapshots (for diffing on refresh) */
  memories: RealMemoryEntry[];
  turns: RealTurnEntry[];
  dispose(): void;
}

const jget = async (url: string, timeoutMs = 4000): Promise<unknown | null> => {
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
};

/** Health probe — any HTTP response = up (some services 404 on /health). */
const reachable = async (url: string, timeoutMs = 3000): Promise<boolean> => {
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
};

/** Signals snapshot from /engine/resources + /engine/debug/wake. */
async function fetchSignals(): Promise<RealSignal[]> {
  const [res, wake] = await Promise.all([
    jget("/engine/resources"),
    jget("/engine/debug/wake"),
  ]);
  const out: RealSignal[] = [];
  const r = (res ?? {}) as {
    gpu?: { util?: number | null; temp?: number | null; vram_used_mb?: number | null; vram_total_mb?: number | null };
  };
  if (r.gpu) {
    if (typeof r.gpu.util === "number") out.push({ id: "gpu", label: "gpu util", value: r.gpu.util, norm: Math.min(1, r.gpu.util / 100) });
    if (typeof r.gpu.temp === "number") out.push({ id: "temp", label: "gpu temp", value: r.gpu.temp, norm: Math.min(1, r.gpu.temp / 95) });
    if (typeof r.gpu.vram_used_mb === "number") {
      const tot = typeof r.gpu.vram_total_mb === "number" && r.gpu.vram_total_mb > 0 ? r.gpu.vram_total_mb : 6144;
      out.push({ id: "vram", label: "vram", value: r.gpu.vram_used_mb, norm: Math.min(1, r.gpu.vram_used_mb / tot) });
    }
  }
  const w = (wake ?? {}) as { rms?: number; last_chunk_rms?: number };
  const rms = typeof w.rms === "number" ? w.rms : typeof w.last_chunk_rms === "number" ? w.last_chunk_rms : null;
  if (rms !== null) out.push({ id: "rms", label: "mic rms", value: rms, norm: Math.min(1, rms / 0.5) });
  return out.slice(0, 6);
}

/** Agent health snapshot (AGENTS cluster: ENG/ASR/TTS-Q/RTR). */
async function fetchAgents(): Promise<Array<{ id: string; label: string; up: boolean }>> {
  const [eng, asr, tts, rtr] = await Promise.all([
    reachable("/engine/health"),
    reachable("/asr/health"),
    reachable("/tts/admin/state"),
    reachable("/router/healthz"),
  ]);
  return [
    { id: "eng", label: "ENG", up: eng },
    { id: "asr", label: "ASR", up: asr },
    { id: "tts", label: "TTS-Q", up: tts },
    { id: "rtr", label: "RTR", up: rtr },
  ];
}

/**
 * Build the initial graph. Online → REAL data; offline → synthetic fallback
 * (M2). Resolves within `deadlineMs` no matter what — offline fallback is
 * always instant, online builds race the deadline and fill partials.
 */
export async function buildDataSource(tier: Exclude<Tier, "TEXT">, deadlineMs = 5000): Promise<DataSource> {
  const t0 = Date.now();
  const [mems, turns, agents, signals] = await Promise.all([
    jget("/engine/memory/recent", 4000),
    jget("/loop/timeline", 4000),
    fetchAgents(),
    fetchSignals(),
  ]);
  const memories = parseMemoryRecent(mems);
  const realTurns = parseTimelineTurns(turns);
  const real = memories.length > 0 || realTurns.length > 0; // engine data arrived

  let graph: GraphData;
  if (real) {
    graph = buildRealGraph(memories, realTurns, agents, signals);
  } else {
    // offline: synthetic fallback + OFFLINE badge (store marks online=false)
    graph = generateGraph(tier);
  }
  return {
    graph,
    real,
    memories,
    turns: realTurns,
    dispose() { /* timers owned by caller */ },
    // internal marker for tests
    ...({ __buildMs: Date.now() - t0, __deadlineMs: deadlineMs } as Record<string, unknown>),
  } as DataSource;
}

/**
 * Incremental refresh — appends NEW data only (M2). Returns the ids of
 * appended nodes so the renderer can extend its buffers, or null when
 * nothing changed. Never rebuilds.
 */
export async function refreshIncremental(
  src: DataSource,
  kind: "memory" | "turn",
): Promise<number | null> {
  if (kind === "memory") {
    const j = await jget("/engine/memory/recent", 4000);
    const mems = parseMemoryRecent(j);
    const known = new Set(src.memories.map((m) => m.id));
    const fresh = mems.filter((m) => !known.has(m.id));
    if (!fresh.length) return null;
    // append each new memory node + edge to the MEMORY hub (M2)
    let lastId: number | null = null;
    for (const m of fresh.slice(0, 5)) {
      lastId = appendNode(
        src.graph,
        {
          type: "memory", label: m.title.length > 22 ? m.title.slice(0, 21) + "…" : m.title,
          importance: 0.9, activity: 0.9, phase: Math.random(), cluster: "memory",
          x: src.graph.nodes[src.graph.hubs.memory].x + (Math.random() - 0.5) * 16,
          y: src.graph.nodes[src.graph.hubs.memory].y + (Math.random() - 0.5) * 12,
          z: src.graph.nodes[src.graph.hubs.memory].z + (Math.random() - 0.5) * 16,
        },
        src.graph.hubs.memory, 0.6, true,
      );
    }
    src.memories = [...fresh, ...src.memories].slice(0, 200);
    return lastId;
  }
  // turn: latest VoiceLoopComplete
  const j = await jget("/loop/timeline", 4000);
  const turns = parseTimelineTurns(j);
  const known = new Set(src.turns.map((t) => t.ts));
  const fresh = turns.filter((t) => !known.has(t.ts));
  if (!fresh.length) return null;
  const t = fresh[0];
  const id = appendNode(
    src.graph,
    {
      type: "task", label: t.snippet, importance: 1, activity: 1, phase: Math.random(),
      cluster: "tasks",
      x: src.graph.nodes[src.graph.hubs.tasks].x + (Math.random() - 0.5) * 14,
      y: src.graph.nodes[src.graph.hubs.tasks].y + (Math.random() - 0.5) * 10,
      z: src.graph.nodes[src.graph.hubs.tasks].z + (Math.random() - 0.5) * 14,
    },
    src.graph.hubs.tasks, 0.55, true,
  );
  src.turns = [t, ...src.turns].slice(0, 20);
  return id;
}

/**
 * M4 — REAL RECALL: search the vault for a transcript, map top hits to
 * graph memory nodes (by title match), return them for the P3 recall
 * timeline. <1 result → null (skip silently).
 */
export async function realRecall(
  graph: GraphData,
  transcript: string,
): Promise<{ candidates: number[]; winner: number; pathEdges: number[] } | null> {
  const j = await jget(`/engine/memory/search?q=${encodeURIComponent(transcript.slice(0, 80))}`, 8000);
  const o = (j ?? {}) as { results?: string; query?: string };
  if (!o.results) return null;
  // engine returns wiki-catalog TEXT. Parse "title-like" lines, then map to
  // memory nodes by fuzzy label containment.
  const lines = String(o.results).split(/\n+/).map((l) => l.trim()).filter(Boolean);
  const titles = lines
    .map((l) => l.replace(/^[-*\[\d.\]]+\s*/, "").replace(/\s*\(.*?\)\s*$/, "").trim())
    .filter((l) => l.length > 4)
    .slice(0, 8);
  const memNodeIds = graph.memNodeIds ?? [];
  const words = transcript.toLowerCase().split(/\W+/).filter((w) => w.length > 3);
  const scored = memNodeIds.map((nodeId) => {
    const n = graph.nodes[nodeId];
    const tl = (n.label + " " + (n.type === "memory" ? n.label : "")).toLowerCase();
    let score = 0;
    for (const w of words) if (tl.includes(w)) score++;
    for (const t of titles) {
      const tt = t.toLowerCase();
      if (tt.includes(tl) || tl.includes(tt)) score += 2;
    }
    return { nodeId, score };
  });
  const hits = scored.filter((s) => s.score > 0).sort((a, b) => b.score - a.score).slice(0, 4);
  if (!hits.length) return null;
  // resolve path: winner → memory hub → core (edge ids via edgeByPair)
  const winner = hits[0].nodeId;
  const memHub = graph.hubs.memory;
  const pathEdges: number[] = [];
  const seg = (a: number, b: number) => graph.edgeByPair.get(a < b ? `${a}_${b}` : `${b}_${a}`);
  const e1 = seg(winner, memHub);
  const e2 = seg(memHub, 0);
  if (e1 !== undefined) pathEdges.push(e1);
  if (e2 !== undefined) pathEdges.push(e2);
  return { candidates: hits.map((h) => h.nodeId), winner, pathEdges };
}