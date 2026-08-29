/**
 * P3a — MIND GRAPH DATA MODEL.
 *
 * Fake now, real-shaped later (P4 wires the Starlight vault / engine
 * services / timeline). The schema matches the spec exactly so the real
 * sources can drop in without touching the renderer:
 *
 *   node { id, type, label, importance, activity, phase, cluster }
 *   edge { a, b, w, active }
 *
 * Topology: CORE at origin → 4 HUBS (MEMORY / AGENTS / TASKS / SIGNALS),
 * small-world intra-cluster, hub↔core spokes, ~4% cross-links. Labels are
 * OUR lore so the graph already feels like her mind, not lorem ipsum.
 */

export type NodeType = "core" | "hub" | "memory" | "agent" | "task" | "signal";
export type ClusterId = "core" | "memory" | "agents" | "tasks" | "signals";

export interface GNode {
  id: number;
  type: NodeType;
  label: string;
  importance: number; // 0..1 — brightness/size weight
  activity: number;   // 0..1 — current heat (fake for now)
  phase: number;      // 0..1 — pulse phase offset
  cluster: ClusterId;
  x: number; y: number; z: number;
}

export interface GEdge {
  a: number; b: number;  // node ids
  w: number;             // 0..1 weight
  active: boolean;       // flow/bright baseline
}

export type Tier = "FULL" | "MED" | "LOW" | "TEXT";

export const TIER_SPEC: Record<Exclude<Tier, "TEXT">, { nodes: number; edges: number; flows: number }> = {
  FULL: { nodes: 260, edges: 700, flows: 300 },
  MED:  { nodes: 160, edges: 400, flows: 150 },
  LOW:  { nodes: 90,  edges: 220, flows: 60 },
};

// cluster tints (spec): memory #A78BFA, agents #60A5FA, tasks #FBBF24, signals #34D399
export const CLUSTER_RGB: Record<ClusterId, [number, number, number]> = {
  core:    [196, 181, 253], // persona crossfade color, overridden live
  memory:  [167, 139, 250],
  agents:  [96, 165, 250],
  tasks:   [251, 191, 36],
  signals: [52, 211, 153],
};

// OUR lore labels — each cluster draws from the real stack's history.
const LORE: Record<Exclude<ClusterId, "core">, string[]> = {
  memory: [
    "qiqi first words", "starlight embedding", "int16 wake fix", "warm window 120s",
    "moon phase math", "jaipur sky map", "summer triangle", "earthshine glow",
    "braille moon v2", "circadian white point", "demucs vocal clean", "wake word clips",
    "omnivoice lora", "zero two studio set", "cockpit fft dance", "starlight favorites",
    "wiki memory bridge", "codecity 3d city", "staredit timeline", "telegram handoff",
  ],
  agents: [
    "hermes", "omnirouter", "guardian", "moonlight-tts", "pi-telegram",
    "wiki bridge", "nemo asr", "openwakeword", "voice loop", "hud proxy",
  ],
  tasks: [
    "rvc training", "asr watchdog", "fp16 squeeze", "xet disable", "demucs split",
    "subnet build", "latency budget", "vram diet", "warm cache", "spectrum bands",
    "persona switch", "interrupt path", "recall demo", "graph warp",
  ],
  signals: [
    "wake score", "mic rms", "vad state", "aec level", "ambient 18k",
    "llm ttft", "tts latency", "gpu util", "vram used", "turn rate",
  ],
};

export interface GraphData {
  nodes: GNode[];
  edges: GEdge[];
  hubs: Record<Exclude<ClusterId, "core">, number>; // cluster → hub node id
  adjacency: Map<number, number[]>;                 // node → neighbor ids
  edgeByPair: Map<string, number>;                   // "a_b" (a<b) → edge idx
  /** P4: memory-entry index → node id (real graphs; synthetic leaves it empty) */
  memNodeIds?: number[];
}

// deterministic-ish rand keeps tiers comparable across rebuilds
let _rs = 20260829;
function rnd() {
  _rs = (_rs * 1103515245 + 12345) & 0x7fffffff;
  return _rs / 0x7fffffff;
}

/** Hub anchor directions (tetrahedral, slightly flattened). */
const HUB_DIR: Record<Exclude<ClusterId, "core">, [number, number, number]> = {
  memory:  [ 0.72,  0.30,  0.44],
  agents:  [-0.66,  0.24, -0.52],
  tasks:   [ 0.48, -0.34, -0.62],
  signals: [-0.52, -0.30,  0.58],
};
const HUB_DIST = 27;
const CLUSTER_RADIUS = [5.5, 11.5]; // fuzzy ball around the hub

/**
 * Generate a full graph at a tier. Node counts: 1 core + 4 hubs + the rest
 * split evenly across clusters (memory gets a small bias — a mind is mostly
 * memory). Every cluster node gets exactly ONE spoke to its hub (guarantees
 * a recall path node→hub→core), plus 1-2 nearest-neighbor links, hub↔core
 * spokes, and ~4% cross-cluster links.
 */
export function generateGraph(tier: Exclude<Tier, "TEXT">): GraphData {
  _rs = 20260829; // same seed → same shape per tier every build
  const spec = TIER_SPEC[tier];
  const nodes: GNode[] = [];
  const edges: GEdge[] = [];
  const push = (n: Omit<GNode, "id">) => { nodes.push({ ...n, id: nodes.length }); return nodes.length - 1; };

  // ── core ──
  push({ type: "core", label: "MOONLIGHT", importance: 1, activity: 1, phase: 0, cluster: "core", x: 0, y: 0, z: 0 });

  // ── hubs ──
  const hubs: Partial<Record<Exclude<ClusterId, "core">, number>> = {};
  const hubIds: number[] = [];
  (Object.keys(HUB_DIR) as Array<Exclude<ClusterId, "core">>).forEach((c) => {
    const [dx, dy, dz] = HUB_DIR[c];
    const id = push({
      type: "hub", label: c.toUpperCase(), importance: 0.9, activity: 0.7,
      phase: rnd(), cluster: c, x: dx * HUB_DIST, y: dy * HUB_DIST, z: dz * HUB_DIST,
    });
    hubs[c] = id;
    hubIds.push(id);
    // hub ↔ core spokes (always active — the spine of the mind)
    edges.push({ a: 0, b: id, w: 0.9, active: true });
  });

  // ── cluster nodes ──
  const clusterKeys = Object.keys(HUB_DIR) as Array<Exclude<ClusterId, "core">>;
  const per = Math.floor((spec.nodes - 5) / 4);
  const clusterNodes: Record<string, number[]> = {};
  for (const c of clusterKeys) {
    const list: number[] = [];
    const pool = LORE[c];
    const count = c === "memory" ? per + 1 : per; // memory bias
    for (let i = 0; i < count; i++) {
      const hubId = hubs[c]!;
      const hx = nodes[hubId].x, hy = nodes[hubId].y, hz = nodes[hubId].z;
      // uniform point in a ball (volume-feeling cluster, not a shell)
      const r = CLUSTER_RADIUS[0] + rnd() * (CLUSTER_RADIUS[1] - CLUSTER_RADIUS[0]);
      const th = rnd() * Math.PI * 2;
      const ph = Math.acos(2 * rnd() - 1);
      const imp = 0.15 + Math.pow(rnd(), 1.6) * 0.85; // skew toward low
      const id = push({
        type: c === "memory" ? "memory" : c === "agents" ? "agent" : c === "tasks" ? "task" : "signal",
        label: pool[i % pool.length] + (i >= pool.length ? ` ${Math.floor(i / pool.length) + 1}` : ""),
        importance: imp, activity: rnd() * imp, phase: rnd(),
        cluster: c,
        x: hx + r * Math.sin(ph) * Math.cos(th),
        y: hy + r * Math.sin(ph) * Math.sin(th) * 0.7,
        z: hz + r * Math.cos(ph),
      });
      list.push(id);
    }
    clusterNodes[c] = list;
  }

  // ── intra-cluster edges: 1 hub spoke (guaranteed) + 1-2 nearest neighbors ──
  const usedPairs = new Set<string>();
  const pairKey = (a: number, b: number) => (a < b ? `${a}_${b}` : `${b}_${a}`);
  const addEdge = (a: number, b: number, w: number, active = false) => {
    const k = pairKey(a, b);
    if (a === b || usedPairs.has(k)) return;
    usedPairs.add(k);
    edges.push({ a, b, w, active });
  };
  for (const c of clusterKeys) {
    const list = clusterNodes[c];
    const hubId = hubs[c]!;
    for (const id of list) {
      addEdge(id, hubId, 0.2 + nodes[id].importance * 0.5, nodes[id].importance > 0.75);
      // nearest neighbors: sample a few, keep closest 1-2
      let best: Array<[number, number]> = [];
      for (let t = 0; t < 6; t++) {
        const o = list[(rnd() * list.length) | 0];
        if (o === id) continue;
        const d = Math.hypot(nodes[id].x - nodes[o].x, nodes[id].y - nodes[o].y, nodes[id].z - nodes[o].z);
        best.push([o, d]);
      }
      best.sort((p, q) => p[1] - q[1]);
      const nn = 1 + (rnd() < 0.5 ? 1 : 0);
      for (let k = 0; k < nn && k < best.length; k++) addEdge(id, best[k][0], 0.25 + rnd() * 0.4);
    }
  }

  // ── ~4% cross-cluster links ──
  const all = clusterKeys.flatMap((c) => clusterNodes[c]);
  const crossN = Math.floor(all.length * 0.04);
  for (let i = 0; i < crossN; i++) {
    const a = all[(rnd() * all.length) | 0];
    const b = all[(rnd() * all.length) | 0];
    if (nodes[a].cluster !== nodes[b].cluster) addEdge(a, b, 0.1 + rnd() * 0.2);
  }

  // ── trim to the tier edge budget (drop weakest non-spoke edges) ──
  if (edges.length > spec.edges) {
    const spare = edges.filter((e) => e.a !== 0 && !hubIds.includes(e.b) && !hubIds.includes(e.a) || e.w < 0.3);
    spare.sort((a, b) => a.w - b.w);
    const drop = new Set(spare.slice(0, edges.length - spec.edges));
    for (let i = edges.length - 1; i >= 0; i--) if (drop.has(edges[i])) edges.splice(i, 1);
  }

  // ── adjacency + pair index (for hover/expand/recall path) ──
  const adjacency = new Map<number, number[]>();
  const edgeByPair = new Map<string, number>();
  edges.forEach((e, i) => {
    edgeByPair.set(pairKey(e.a, e.b), i);
    if (!adjacency.has(e.a)) adjacency.set(e.a, []);
    if (!adjacency.has(e.b)) adjacency.set(e.b, []);
    adjacency.get(e.a)!.push(e.b);
    adjacency.get(e.b)!.push(e.a);
  });

  return { nodes, edges, hubs: hubs as Record<Exclude<ClusterId, "core">, number>, adjacency, edgeByPair };
}

/** Pick a recall demo: 4 memory candidates, a winner, and its lit path to core. */
export function pickRecall(g: GraphData): { candidates: number[]; winner: number; pathNodes: number[]; pathEdges: number[] } {
  const mems = g.nodes.filter((n) => n.cluster === "memory");
  const sorted = [...mems].sort((a, b) => b.importance - a.importance).slice(0, 12);
  const candidates: number[] = [];
  while (candidates.length < 4 && sorted.length) {
    const pick = sorted.splice((rnd() * sorted.length) | 0, 1)[0];
    candidates.push(pick.id);
  }
  const winner = candidates.reduce((m, id) => (g.nodes[id].importance > g.nodes[m].importance ? id : m), candidates[0]);
  const hub = g.hubs.memory;
  const pathNodes = [winner, hub, 0];
  const pathEdges: number[] = [];
  for (let i = 0; i < pathNodes.length - 1; i++) {
    const a = Math.min(pathNodes[i], pathNodes[i + 1]);
    const b = Math.max(pathNodes[i], pathNodes[i + 1]);
    const ei = g.edgeByPair.get(`${a}_${b}`);
    if (ei !== undefined) pathEdges.push(ei);
  }
  return { candidates, winner, pathNodes, pathEdges };
}

/** Hub summary for the TEXT fallback tier. */
export function hubSummary(g: GraphData | null, tier: Tier): Array<{ label: string; count: number }> {
  if (!g || tier === "TEXT") {
    return (["memory", "agents", "tasks", "signals"] as const).map((c) => ({
      label: c.toUpperCase(),
      count: c === "memory" ? 21 : c === "agents" ? 10 : c === "tasks" ? 14 : 10,
    }));
  }
  return (["memory", "agents", "tasks", "signals"] as const).map((c) => ({
    label: c.toUpperCase(),
    count: g.nodes.filter((n) => n.cluster === c).length,
  }));
}

// ─── P4 — REAL DATA (read-only; engine :8771 + live services) ────────────────
//
// Data sources → clusters:
//   MEMORY  : engine /memory/recent (vault log entries) + /memory/search hits
//   AGENTS  : static registry {ENG,ASR,TTS-Q,RTR} + 10s health probes
//   TASKS   : loop :8760 /timeline VoiceLoopComplete turns (cap 20)
//   SIGNALS : engine /resources + /debug/wake (vram, gpu, temp, wake rms)
// All builders emit the SAME GNode/GEdge shapes — the renderer is untouched.

export interface RealMemoryEntry { id: string; title: string; desc: string; ts: number; }
export interface RealTurnEntry { ts: number; persona: string; snippet: string; totalMs: number | null; }
export interface RealSignal { id: string; label: string; value: number; norm: number; }

/** Parse engine /memory/recent → memory entries (newest first). */
export function parseMemoryRecent(json: unknown): RealMemoryEntry[] {
  const o = (json ?? {}) as { entries?: Array<{ ts?: string; title?: string; desc?: string }> };
  const entries = Array.isArray(o.entries) ? o.entries : [];
  return entries.map((e, i) => ({
    id: `mem_${e.ts ?? i}`,
    title: String(e.title ?? "untitled"),
    desc: String(e.desc ?? ""),
    ts: Date.parse(String(e.ts ?? "").replace(" ", "T") + "Z") / 1000 || 0,
  }));
}

/** Parse loop :8760 /timeline → recent turn entries (VoiceLoopComplete). */
export function parseTimelineTurns(json: unknown, cap = 20): RealTurnEntry[] {
  const o = (json ?? {}) as { timeline?: Array<{ event?: string; timestamp?: number; data?: Record<string, unknown> }> };
  const tl = Array.isArray(o.timeline) ? o.timeline : [];
  const turns: RealTurnEntry[] = [];
  for (const e of tl) {
    if (String(e.event ?? "").toLowerCase() !== "voiceloopcomplete") continue;
    const d = e.data ?? {};
    const ts = typeof e.timestamp === "number" ? e.timestamp : 0;
    const persona = String(d.persona ?? "moonlight");
    const transcript = String(d.transcript ?? "");
    turns.push({
      ts,
      persona,
      snippet: transcript.length > 22 ? transcript.slice(0, 21) + "…" : transcript || "(no transcript)",
      totalMs: typeof d.latency === "number" ? d.latency : null,
    });
  }
  // newest first, cap
  return turns.sort((a, b) => b.ts - a.ts).slice(0, cap);
}

export const AGENT_REGISTRY: Array<{ id: string; label: string; clusterColor: "agents" }> = [
  { id: "eng", label: "ENG", clusterColor: "agents" },
  { id: "asr", label: "ASR", clusterColor: "agents" },
  { id: "tts", label: "TTS-Q", clusterColor: "agents" },
  { id: "rtr", label: "RTR", clusterColor: "agents" },
];

/** Build a REAL graph from fetched data (called once online, then incrementally). */
export function buildRealGraph(
  memories: RealMemoryEntry[],
  turns: RealTurnEntry[],
  agents: Array<{ id: string; label: string; up: boolean }>,
  signals: RealSignal[],
): GraphData {
  const nodes: GNode[] = [];
  const edges: GEdge[] = [];
  const push = (n: Omit<GNode, "id">) => { nodes.push({ ...n, id: nodes.length }); return nodes.length - 1; };

  push({ type: "core", label: "MOONLIGHT", importance: 1, activity: 1, phase: 0, cluster: "core", x: 0, y: 0, z: 0 });

  const hubs: Partial<Record<Exclude<ClusterId, "core">, number>> = {};
  const hubIds: number[] = [];
  (Object.keys(HUB_DIR) as Array<Exclude<ClusterId, "core">>).forEach((c) => {
    const [dx, dy, dz] = HUB_DIR[c];
    const id = push({ type: "hub", label: c.toUpperCase(), importance: 0.9, activity: 0.7, phase: 0.5, cluster: c, x: dx * HUB_DIST, y: dy * HUB_DIST, z: dz * HUB_DIST });
    hubs[c] = id;
    hubIds.push(id);
    edges.push({ a: 0, b: id, w: 0.9, active: true });
  });

  const usedPairs = new Set<string>();
  const pairKey = (a: number, b: number) => (a < b ? `${a}_${b}` : `${b}_${a}`);
  const addEdge = (a: number, b: number, w: number, active = false) => {
    const k = pairKey(a, b);
    if (a === b || usedPairs.has(k)) return;
    usedPairs.add(k);
    edges.push({ a, b, w, active });
  };
  const memNodeIds: number[] = [];

  // ── MEMORY nodes: vault log entries around the memory hub ──
  // Budget: >120 → fold oldest into an "archive" meta-node (M2).
  const memHub = hubs.memory!;
  let mems = memories;
  let archive: RealMemoryEntry[] = [];
  if (mems.length > 120) {
    archive = mems.slice(120);
    mems = mems.slice(0, 120);
  }
  const memPos = (i: number, n: number) => {
    // spiral around the hub — deterministic from index, volume ball
    const golden = Math.PI * (3 - Math.sqrt(5));
    const y = 1 - (i / Math.max(1, n - 1)) * 2;
    const rad = Math.sqrt(Math.max(0, 1 - y * y));
    const th = golden * i;
    const r = CLUSTER_RADIUS[0] + ((i * 0.37) % 1) * (CLUSTER_RADIUS[1] - CLUSTER_RADIUS[0]);
    return {
      x: nodes[memHub].x + Math.cos(th) * rad * r,
      y: nodes[memHub].y + y * r * 0.7,
      z: nodes[memHub].z + Math.sin(th) * rad * r,
    };
  };
  mems.forEach((m, i) => {
    const p = memPos(i, mems.length);
    const id = push({
      type: "memory", label: m.title.length > 22 ? m.title.slice(0, 21) + "…" : m.title,
      importance: 0.4 + 0.6 * Math.max(0, 1 - i / Math.max(1, mems.length)), // newer = brighter
      activity: 0.15 + 0.35 * Math.max(0, 1 - i / Math.max(1, mems.length)),
      phase: (i * 0.618) % 1, cluster: "memory",
      x: p.x, y: p.y, z: p.z,
    });
    memNodeIds.push(id);
    addEdge(id, memHub, 0.3 + (id % 3) * 0.1, i < 3);
  });
  if (archive.length) {
    const p = memPos(mems.length, mems.length + 1);
    const id = push({
      type: "memory", label: `archive ×${archive.length}`,
      importance: 0.5, activity: 0.1, phase: 0.9, cluster: "memory",
      x: p.x, y: p.y, z: p.z,
    });
    memNodeIds.push(id);
    addEdge(id, memHub, 0.25);
  }

  // ── AGENT nodes: registry + live health ──
  const agHub = hubs.agents!;
  agents.forEach((a, i) => {
    const ang = (i / Math.max(1, agents.length)) * Math.PI * 2;
    const r = 6.5;
    const id = push({
      type: "agent", label: a.label,
      importance: a.up ? 0.85 : 0.35, activity: a.up ? 0.7 : 0.08,
      phase: (i * 0.73) % 1, cluster: "agents",
      x: nodes[agHub].x + Math.cos(ang) * r,
      y: nodes[agHub].y + Math.sin(ang * 1.3) * r * 0.45,
      z: nodes[agHub].z + Math.sin(ang) * r,
    });
    addEdge(id, agHub, a.up ? 0.7 : 0.2, a.up);
  });

  // ── TASK nodes: recent turns, newest bright ──
  const tHub = hubs.tasks!;
  turns.forEach((t, i) => {
    const ang = (i / Math.max(1, turns.length)) * Math.PI * 2 + 0.4;
    const r = 6.5 + (i % 3) * 1.4;
    const id = push({
      type: "task", label: t.snippet || `turn ${i + 1}`,
      importance: Math.max(0.2, 0.9 - i * 0.04), // newest brightest
      activity: Math.max(0.1, 0.8 - i * 0.035),
      phase: (i * 0.39) % 1, cluster: "tasks",
      x: nodes[tHub].x + Math.cos(ang) * r,
      y: nodes[tHub].y + Math.sin(ang) * r * 0.5,
      z: nodes[tHub].z + Math.sin(ang) * r,
    });
    addEdge(id, tHub, 0.35, i === 0); // newest = active edge
  });

  // ── SIGNAL nodes: live resource values ──
  const sHub = hubs.signals!;
  signals.forEach((sg, i) => {
    const ang = (i / Math.max(1, signals.length)) * Math.PI * 2 + 1.1;
    const r = 5.5;
    const id = push({
      type: "signal", label: sg.label,
      importance: 0.6, activity: sg.norm, // live value drives the pulse
      phase: (i * 0.51) % 1, cluster: "signals",
      x: nodes[sHub].x + Math.cos(ang) * r,
      y: nodes[sHub].y + Math.sin(ang) * r * 0.5,
      z: nodes[sHub].z + Math.sin(ang) * r,
    });
    addEdge(id, sHub, 0.4, sg.norm > 0.5);
  });

  // ── adjacency + pair index ──
  const adjacency = new Map<number, number[]>();
  const edgeByPair = new Map<string, number>();
  edges.forEach((e, i) => {
    edgeByPair.set(pairKey(e.a, e.b), i);
    if (!adjacency.has(e.a)) adjacency.set(e.a, []);
    if (!adjacency.has(e.b)) adjacency.set(e.b, []);
    adjacency.get(e.a)!.push(e.b);
    adjacency.get(e.b)!.push(e.a);
  });

  return { nodes, edges, hubs: hubs as Record<Exclude<ClusterId, "core">, number>, adjacency, edgeByPair, memNodeIds };
}

/** Append one incremental node to an EXISTING graph (no rebuild). Returns new node id. */
export function appendNode(g: GraphData, n: Omit<GNode, "id">, linkTo: number, w = 0.4, active = false): number {
  const id = g.nodes.length;
  g.nodes.push({ ...n, id });
  g.edges.push({ a: id, b: linkTo, w, active });
  const k = id < linkTo ? `${id}_${linkTo}` : `${linkTo}_${id}`;
  g.edgeByPair.set(k, g.edges.length - 1);
  if (!g.adjacency.has(id)) g.adjacency.set(id, []);
  if (!g.adjacency.has(linkTo)) g.adjacency.set(linkTo, []);
  g.adjacency.get(id)!.push(linkTo);
  g.adjacency.get(linkTo)!.push(id);
  return id;
}