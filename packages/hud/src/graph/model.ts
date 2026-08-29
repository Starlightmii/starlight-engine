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