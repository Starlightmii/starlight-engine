/**
 * MIND GRAPH (P7c) — the GLOBAL view. The dotted sphere becomes the CORE
 * node; G warps out to the whole mind (clusters from read-only sources),
 * ESC/G returns. Read-only sources:
 *   /engine/memory/recent   MEMORY cluster (vault log entries)
 *   /engine/memory/search   real recall (M on keyboard / recall box)
 *   service health probes   AGENTS
 *   /engine/timeline        TASKS (turns)
 *   /engine/resources       SIGNALS (gpu/vram/temp)
 * ?mock=1 synthesizes the same clusters.
 *
 * One Points draw call for nodes, one LineSegments for edges, ≤200 flow
 * particles. Buffers pre-allocated; appends are attribute writes.
 */
import { useEffect, useRef, useState } from "react";
import * as THREE from "three";
import { useHolo } from "./store";
import { makeGlowTexture } from "./scene-shared";
import { webglAvailable } from "./scene";

export type GraphView = "PERSONA" | "WARP" | "GLOBAL";

interface GNode {
  id: number; type: "core" | "hub" | "memory" | "agent" | "task" | "signal" | "wiki";
  label: string; importance: number; activity: number; phase: number;
  cluster: "core" | "memory" | "agents" | "tasks" | "signals";
  /** P13-C: persona roots carry their own v1 hues (moon violet / zt pink). */
  rgb?: [number, number, number];
  x: number; y: number; z: number;
}
/** P13-B2: vault page node from /engine/memory/graph (id = "Wiki/<region>/<title>"). */
interface WikiPage {
  id: string; title: string; region: string;
  links: number; indeg: number; mtime: number;
}
interface WikiLink { source: string; target: string }
interface GEdge { a: number; b: number; w: number; active: boolean }
interface Graph {
  nodes: GNode[]; edges: GEdge[];
  hubs: Record<"memory" | "agents" | "tasks" | "signals", number>;
  edgeByPair: Map<string, number>;
  memNodeIds: number[];
  real: boolean;
  /** P13-C: the two persona sphere anchors — the graph roots ARE the universes. */
  roots: { moon: number; zt: number };
}

const CLUSTER_RGB: Record<GNode["cluster"], [number, number, number]> = {
  core: [196, 181, 253],
  memory: [167, 139, 250],
  agents: [96, 165, 250],
  tasks: [251, 191, 36],
  signals: [52, 211, 153],
};
const HUB_DIR: Record<Exclude<GNode["cluster"], "core">, [number, number, number]> = {
  memory: [0.72, 0.30, 0.44], agents: [-0.66, 0.24, -0.52],
  tasks: [0.48, -0.34, -0.62], signals: [-0.52, -0.30, 0.58],
};
const HUB_DIST = 8.5; // P13-D: scene-space scale (was 27 in the old orbit-cam space)

const LORE: Record<"memory" | "agents" | "tasks" | "signals", string[]> = {
  // P8c §6.2 lore catalog (real nodes; read-only sources override when live)
  memory: [
    "qiqi_first_words", "int16_wake_fix", "fp16_squeeze_1375MB", "starlight_embedding_0.98",
    "warm_window_120s", "hu_tao_e50_s5200", "mi_fp16_1258MB", "holo_P1_field",
    "holo_P2_lifestate", "holo_P3_mindgraph", "holo_P4_realdata", "gesture_universe_p8",
    "shared_starlight_mem",
  ],
  agents: ["omniroute_fastest", "guardian_timer", "hermes", "nemo asr", "openwakeword"],
  tasks: ["asr_watchdog_5.7s", "vram_budget_5500", "phrase_cache_20", "latency budget", "voice_loop_complete"],
  signals: ["wake_model_moonlight_v1", "zero_two_wake_0.84_0.94", "semantic_vad_0.3s", "barge_in_400ms", "wake score", "mic rms"],
};

// ── graph builders (fake now, real-shaped — same GNode schema) ──────────────
function buildGraph(kind: "fake" | "real", realData?: {
  memories: Array<{ title: string }>;
  agents: Array<{ label: string; up: boolean }>;
  turns: Array<{ snippet: string }>;
  signals: Array<{ label: string; norm: number }>;
  wiki: { nodes: WikiPage[]; edges: WikiLink[] };
}): Graph {
  const nodes: GNode[] = [];
  const edges: GEdge[] = [];
  const push = (n: Omit<GNode, "id">) => { nodes.push({ ...n, id: nodes.length }); return nodes.length - 1; };
  // P13-C: THE GRAPH LIVES ON THE SPHERES — two persona roots anchored at the
  // universe positions (moonlight left, zero two right; the scene's twin
  // binary at ±3.6 scaled into graph space). The old lone CORE node floated
  // unrelated to the field; now MEMORY + wiki hang from her (the vault IS her
  // mind) and the machinery clusters (agents/tasks/signals) hang from her twin.
  const MOON_RGB: [number, number, number] = [196, 181, 253]; // v1 #C4B5FD
  const ZT_RGB: [number, number, number] = [244, 114, 182];   // v1 #F472B6
  const ROOT_X = 3.6; // == scene UNIVERSE_OFFSET — roots sit IN the spheres
  push({ type: "core", label: "MOONLIGHT", importance: 1, activity: 1, phase: 0, cluster: "core", rgb: MOON_RGB, x: -ROOT_X, y: 0, z: 0 });
  push({ type: "core", label: "ZERO TWO", importance: 1, activity: 1, phase: 0.5, cluster: "core", rgb: ZT_RGB, x: ROOT_X, y: 0, z: 0 });
  const roots = { moon: 0, zt: 1 };
  // the sphere bridge — the shared heartbeat between the two universes
  edges.push({ a: 0, b: 1, w: 0.85, active: true });
  const HUB_OWNER: Record<keyof typeof HUB_DIR, "moon" | "zt"> = {
    memory: "moon", agents: "zt", tasks: "zt", signals: "zt",
  };
  const hubs = {} as Graph["hubs"];
  (Object.keys(HUB_DIR) as Array<keyof typeof HUB_DIR>).forEach((c) => {
    const [dx, dy, dz] = HUB_DIR[c];
    const root = HUB_OWNER[c] === "moon" ? roots.moon : roots.zt;
    const ox = nodes[root].x, oy = nodes[root].y;
    const id = push({ type: "hub", label: c.toUpperCase(), importance: 0.9, activity: 0.7, phase: 0.5, cluster: c, x: ox + dx * HUB_DIST, y: oy + dy * HUB_DIST, z: dz * HUB_DIST });
    hubs[c] = id;
    edges.push({ a: root, b: id, w: 0.9, active: true });
  });
  const used = new Set<string>();
  const pk = (a: number, b: number) => (a < b ? `${a}_${b}` : `${b}_${a}`);
  const addEdge = (a: number, b: number, w: number, active = false) => {
    if (a === b) return;
    const k = pk(a, b);
    if (used.has(k)) return;
    used.add(k);
    edges.push({ a, b, w, active });
  };
  const memNodeIds: number[] = [];
  const place = (hub: number, i: number, n: number, r: number) => {
    const golden = Math.PI * (3 - Math.sqrt(5));
    const y = 1 - (i / Math.max(1, n - 1)) * 2;
    const rad = Math.sqrt(Math.max(0, 1 - y * y));
    const th = golden * i + hub;
    return {
      x: nodes[hub].x + Math.cos(th) * rad * r,
      y: nodes[hub].y + y * r * 0.7,
      z: nodes[hub].z + Math.sin(th) * rad * r,
    };
  };
  if (kind === "real" && realData) {
    // P13-B2: VAULT WIKI — real pages from /memory/graph placed in a
    // region-sorted galaxy around the memory hub, with REAL wikilink
    // edges between them (page↔page, not just hub spokes). Highest-degree
    // pages sit nearer the hub; recency warms activity.
    const wikiNodeIds = new Map<string, number>();
    const wikiSet = new Set(realData.wiki.nodes.map((p) => p.id));
    const now = Date.now() / 1000;
    const WIKI_R = 10.5;
    realData.wiki.nodes.forEach((p, i) => {
      const n = realData.wiki.nodes.length;
      const deg = p.links + p.indeg;
      // region → sub-angle so Concepts/Entities/Topics fan out separately
      const regions = ["Concepts", "Entities", "Topics", "Projects", "Beings", "Logs"];
      const rIdx = Math.max(0, regions.indexOf(p.region));
      const sub = (rIdx / 6) * Math.PI * 2;
      const golden = Math.PI * (3 - Math.sqrt(5));
      const y = 1 - (i / Math.max(1, n - 1)) * 2;
      const rad = Math.sqrt(Math.max(0, 1 - y * y));
      const th = golden * i + sub;
      const rScale = WIKI_R * (1.15 - Math.min(1, deg / 14) * 0.5); // hubs closer
      const hub = hubs.memory;
      const id = push({
        type: "wiki", label: p.title.slice(0, 24),
        importance: Math.min(1, 0.45 + deg / 20),
        activity: Math.min(1, 0.35 + Math.max(0, 1 - (now - p.mtime) / (30 * 24 * 3600)) * 0.5),
        phase: (i * 0.37) % 1, cluster: "memory",
        x: nodes[hub].x + Math.cos(th) * rad * rScale,
        y: nodes[hub].y + y * rScale * 0.7,
        z: nodes[hub].z + Math.sin(th) * rad * rScale,
      });
      wikiNodeIds.set(p.id, id);
      addEdge(id, hub, Math.min(0.9, 0.35 + deg / 18), deg >= 10);
    });
    // real wikilink edges between placed pages
    let wikiEdgeCount = 0;
    for (const le of realData.wiki.edges) {
      const a = wikiNodeIds.get(le.source);
      const b = wikiNodeIds.get(le.target);
      if (a === undefined || b === undefined) continue;
      addEdge(a, b, 0.6, false);
      if (++wikiEdgeCount >= 90) break; // cap: buffer budget
    }
    // P13-B test hook: expose wiki build stats for verify scripts
    (window as unknown as Record<string, unknown>).__holoWiki = {
      pages: wikiNodeIds.size, links: wikiEdgeCount, real: true,
    };
    realData.memories.slice(0, 26).forEach((m, i) => {
      const p = place(hubs.memory, i, realData.memories.length, 2.68);
      const id = push({ type: "memory", label: m.title.slice(0, 22), importance: 0.9 - i * 0.03, activity: 0.8 - i * 0.03, phase: (i * 0.61) % 1, cluster: "memory", ...p });
      memNodeIds.push(id);
      addEdge(id, hubs.memory, 0.5, i < 3);
    });
    realData.agents.forEach((a, i) => {
      const p = place(hubs.agents, i, realData.agents.length, 2.05);
      const id = push({ type: "agent", label: a.label, importance: a.up ? 0.85 : 0.35, activity: a.up ? 0.7 : 0.08, phase: (i * 0.73) % 1, cluster: "agents", ...p });
      addEdge(id, hubs.agents, a.up ? 0.7 : 0.2, a.up);
    });
    realData.turns.slice(0, 12).forEach((t, i) => {
      const p = place(hubs.tasks, i, realData.turns.length, 2.36);
      const id = push({ type: "task", label: t.snippet.slice(0, 22), importance: 0.85 - i * 0.05, activity: 0.7 - i * 0.05, phase: (i * 0.39) % 1, cluster: "tasks", ...p });
      addEdge(id, hubs.tasks, 0.4, i === 0);
    });
    realData.signals.forEach((sg, i) => {
      const p = place(hubs.signals, i, realData.signals.length, 1.73);
      const id = push({ type: "signal", label: sg.label, importance: 0.6, activity: sg.norm, phase: (i * 0.51) % 1, cluster: "signals", ...p });
      addEdge(id, hubs.signals, 0.4, sg.norm > 0.5);
    });
  } else {
    // fake (offline / engine data unavailable)
    (Object.keys(LORE) as Array<keyof typeof LORE>).forEach((c) => {
      LORE[c].forEach((label, i) => {
        const p = place(hubs[c], i, LORE[c].length, 2.52);
        const type = c === "memory" ? "memory" : c === "agents" ? "agent" : c === "tasks" ? "task" : "signal";
        const id = push({ type, label, importance: 0.3 + Math.random() * 0.6, activity: Math.random() * 0.6, phase: Math.random(), cluster: c, ...p });
        if (c === "memory") memNodeIds.push(id);
        addEdge(id, hubs[c], 0.3 + Math.random() * 0.3, Math.random() < 0.3);
      });
    });
  }
  const edgeByPair = new Map<string, number>();
  edges.forEach((e, i) => edgeByPair.set(pk(e.a, e.b), i));
  return { nodes, edges, hubs, edgeByPair, memNodeIds, real: kind === "real", roots };
}

// ── read-only source fetchers (null-safe; mock synthesizes) ─────────────────
async function fetchRealSources(): Promise<{
  memories: Array<{ title: string }>;
  agents: Array<{ label: string; up: boolean }>;
  turns: Array<{ snippet: string }>;
  signals: Array<{ label: string; norm: number }>;
  wiki: { nodes: WikiPage[]; edges: WikiLink[] };
} | null> {
  const jget = async (url: string, ms = 3000): Promise<unknown | null> => {
    const ctrl = new AbortController();
    const t = setTimeout(() => ctrl.abort(), ms);
    try {
      const r = await fetch(url, { signal: ctrl.signal });
      if (!r.ok) return null;
      return await r.json();
    } catch { return null; } finally { clearTimeout(t); }
  };
  const reachable = async (url: string): Promise<boolean> => {
    const ctrl = new AbortController();
    const t = setTimeout(() => ctrl.abort(), 2500);
    try { await fetch(url, { signal: ctrl.signal }); return true; }
    catch { return false; } finally { clearTimeout(t); }
  };
  const [memJ, tlJ, resJ, eng, asr, ttsQ, rtr, wikiJ] = await Promise.all([
    jget("/engine/memory/recent"),
    jget("/engine/timeline"),
    jget("/engine/resources"),
    reachable("/engine/health"),
    reachable("/asr/health"),
    reachable("/tts/admin/state"),
    reachable("/router/healthz"),
    jget("/engine/memory/graph", 5000), // P13-B2: the vault mind-graph
  ]);
  const memories = ((memJ as { entries?: Array<{ title?: string }> })?.entries ?? [])
    .map((e) => ({ title: String(e.title ?? "untitled") }));
  const turns = ((tlJ as { timeline?: Array<{ event?: string; data?: Record<string, unknown> }> })?.timeline ?? [])
    .filter((e) => String(e.event ?? "").toLowerCase() === "voiceloopcomplete")
    .slice(0, 12)
    .map((e) => ({ snippet: String(e.data?.transcript ?? "(turn)") }));
  const g = (resJ as { gpu?: { util?: number | null; temp?: number | null; vram_used_mb?: number | null; vram_total_mb?: number | null } })?.gpu;
  const signals: Array<{ label: string; norm: number }> = [];
  if (g) {
    if (typeof g.util === "number") signals.push({ label: "gpu util", norm: Math.min(1, g.util / 100) });
    if (typeof g.temp === "number") signals.push({ label: "gpu temp", norm: Math.min(1, g.temp / 95) });
    if (typeof g.vram_used_mb === "number") signals.push({ label: "vram", norm: Math.min(1, g.vram_used_mb / (g.vram_total_mb || 6144)) });
  }
  signals.push({ label: "mic rms", norm: Math.min(1, useHolo.getState().micRms / 0.5) || 0.05 });
  // P13-B2: /engine/memory/graph — real vault pages + wikilink edges
  const wikiRaw = wikiJ as { nodes?: WikiPage[]; edges?: WikiLink[] } | null;
  const wiki = {
    nodes: (wikiRaw?.nodes ?? []).slice(0, 44), // top pages by degree (engine sorts)
    edges: wikiRaw?.edges ?? [],
  };
  const real = memories.length > 0 || turns.length > 0 || wiki.nodes.length > 0;
  if (!real) return null;
  return {
    memories,
    agents: [
      { label: "ENG", up: eng }, { label: "ASR", up: asr },
      { label: "TTS-Q", up: ttsQ }, { label: "RTR", up: rtr },
    ],
    turns,
    signals: signals.slice(0, 6),
    wiki,
  };
}

const NODE_VERT = `
attribute float aSize; attribute float aHeat; attribute float aPhase; attribute vec3 aColor;
uniform float uTime; uniform float uPulse; uniform float uDim; uniform float uRing;
varying vec3 vColor; varying float vGlow;
void main() {
  vColor = aColor;
  float pulse = 0.5 + 0.5 * sin(uTime * 1.6 + aPhase * 6.28318);
  float ringGlow = 0.0;
  if (uRing > 0.0) {
    float d = length(position);
    ringGlow = (1.0 - smoothstep(0.0, 2.5, abs(d - uRing))) * 0.8;
  }
  vGlow = max(aHeat * (0.55 + 0.45 * pulse * uPulse), ringGlow);
  vec4 mv = modelViewMatrix * vec4(position, 1.0);
  gl_PointSize = aSize * (0.85 + vGlow * 0.6) * (140.0 / -mv.z);
  gl_Position = projectionMatrix * mv;
}`;
const NODE_FRAG = `
varying vec3 vColor; varying float vGlow; uniform float uDim;
void main() {
  vec2 uv = gl_PointCoord - 0.5;
  float d = length(uv);
  if (d > 0.5) discard;
  float glow = pow(smoothstep(0.5, 0.0, d), 2.6);
  gl_FragColor = vec4(vColor * (0.4 + glow * 1.2), glow * (0.35 + vGlow * 0.65) * (1.0 - uDim));
}`;
const EDGE_FRAG = `
varying float vA; varying vec3 vColor; uniform float uDim;
void main() { gl_FragColor = vec4(mix(vColor * 0.5, vColor, vA), (0.10 + 0.06 * vA) * (1.0 - uDim)); }`;
const EDGE_VERT = `
attribute float aActive; attribute vec3 aColor; varying float vA; varying vec3 vColor;
void main() { vA = aActive; vColor = aColor; gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0); }`;
const FLOW_FRAG = `
varying vec3 vColor; uniform float uDim;
void main() {
  vec2 uv = gl_PointCoord - 0.5; float d = length(uv); if (d > 0.5) discard;
  gl_FragColor = vec4(vColor, smoothstep(0.5, 0.05, d) * 0.9 * (1.0 - uDim));
}`;
const FLOW_VERT = `
attribute float aSize; attribute vec3 aColor; varying vec3 vColor;
void main() { vColor = aColor; vec4 mv = modelViewMatrix * vec4(position, 1.0);
  gl_PointSize = aSize * (120.0 / -mv.z); gl_Position = projectionMatrix * mv; }`;

export default function MindGraph() {
  const mountRef = useRef<HTMLDivElement>(null);
  const [view, setView] = useState<GraphView>("PERSONA");
  const viewRef = useRef<GraphView>("PERSONA");
  const [searchQ, setSearchQ] = useState("");

  useEffect(() => {
    const mount = mountRef.current;
    if (!mount) return;
    // P12: WebGL guard — same as HoloScene; without it the renderer ctor
    // throws on WebGL-blocklisted browsers and kills the whole app
    if (!webglAvailable()) return;
    const W = () => mount.clientWidth || 1280;
    const H = () => mount.clientHeight || 800;

    const renderer = new THREE.WebGLRenderer({ antialias: false, alpha: true, powerPreference: "low-power" });
    renderer.setPixelRatio(Math.min(1.5, window.devicePixelRatio));
    renderer.setSize(W(), H());
    renderer.domElement.style.pointerEvents = "none";
    mount.appendChild(renderer.domElement);
    const scene = new THREE.Scene();
    const camera = new THREE.PerspectiveCamera(55, W() / H(), 0.1, 400);
    camera.position.set(0, 0, 46);

    const glowTex = makeGlowTexture();

    // label layer (10Hz DOM projection)
    const labelLayer = document.createElement("div");
    labelLayer.style.cssText = "position:absolute;inset:0;pointer-events:none;overflow:hidden";
    mount.appendChild(labelLayer);
    const mkLabel = (color: string) => {
      const el = document.createElement("div");
      el.style.cssText = `position:absolute;transform:translate(-50%,-50%);font:9px 'Share Tech Mono',monospace;letter-spacing:0.14em;color:${color};text-shadow:0 0 6px rgba(0,0,0,0.9);opacity:0;transition:opacity .5s`;
      labelLayer.appendChild(el);
      return el;
    };

    // ── build graph: fake first, real replaces when sources resolve ──
    let g: Graph | null = null;
    let nodeMat: THREE.ShaderMaterial | null = null;
    let edgeMat: THREE.ShaderMaterial | null = null;
    let flowMat: THREE.ShaderMaterial | null = null;
    let nodePoints: THREE.Points | null = null;
    let edgeLines: THREE.LineSegments | null = null;
    let flowPts: THREE.Points | null = null;
    let heatAttr: THREE.BufferAttribute | null = null;
    let edgeActiveAttr: THREE.BufferAttribute | null = null;
    let flowPos: THREE.BufferAttribute | null = null;
    let flowState: Array<{ edge: number; t: number; speed: number; dir: 1 | -1 }> = [];
    const labels: Array<{ el: HTMLDivElement; id: number }> = [];
    let agentsSpoke = -1;

    const buildGraphObjects = (gr: Graph) => {
      const N = gr.nodes.length, E = gr.edges.length;
      const pos = new Float32Array(N * 3), size = new Float32Array(N), heat = new Float32Array(N);
      const phase = new Float32Array(N), color = new Float32Array(N * 3);
      gr.nodes.forEach((n, i) => {
        pos[i * 3] = n.x; pos[i * 3 + 1] = n.y; pos[i * 3 + 2] = n.z;
        // P13-D: scaled 0.315 (scene cam 21.7 vs old orbit cam 74 — gl_PointSize
        // divides by -mv.z, so closer camera = 3.4x bigger sprites without this)
        size[i] = n.type === "core" ? 8.2 : n.type === "hub" ? 4.4 : n.type === "wiki" ? 1.6 + n.importance * 2.2 : 1.4 + n.importance * 1.9;
        heat[i] = n.activity; phase[i] = n.phase;
        const c = n.rgb ?? CLUSTER_RGB[n.cluster];
        color[i * 3] = c[0] / 255; color[i * 3 + 1] = c[1] / 255; color[i * 3 + 2] = c[2] / 255;
      });
      const epos = new Float32Array(E * 6), ew = new Float32Array(E * 2), eact = new Float32Array(E * 2), ecol = new Float32Array(E * 6);
      gr.edges.forEach((e, i) => {
        const A = gr.nodes[e.a], B = gr.nodes[e.b];
        epos[i * 6] = A.x; epos[i * 6 + 1] = A.y; epos[i * 6 + 2] = A.z;
        epos[i * 6 + 3] = B.x; epos[i * 6 + 4] = B.y; epos[i * 6 + 5] = B.z;
        const c = CLUSTER_RGB[A.cluster === "core" ? B.cluster : A.cluster];
        for (const k of [0, 1]) {
          ecol[i * 6 + k * 3] = c[0] / 255; ecol[i * 6 + k * 3 + 1] = c[1] / 255; ecol[i * 6 + k * 3 + 2] = c[2] / 255;
          ew[i * 2 + k] = e.w; eact[i * 2 + k] = e.active ? 1 : 0.15;
        }
      });
      nodePoints?.geometry.dispose(); edgeLines?.geometry.dispose(); flowPts?.geometry.dispose();
      for (const l of labels) l.el.remove();
      labels.length = 0;

      heatAttr = new THREE.BufferAttribute(heat, 1);
      const nodeGeo = new THREE.BufferGeometry();
      nodeGeo.setAttribute("position", new THREE.BufferAttribute(pos, 3));
      nodeGeo.setAttribute("aSize", new THREE.BufferAttribute(size, 1));
      nodeGeo.setAttribute("aHeat", heatAttr);
      nodeGeo.setAttribute("aPhase", new THREE.BufferAttribute(phase, 1));
      nodeGeo.setAttribute("aColor", new THREE.BufferAttribute(color, 3));
      if (!nodeMat) nodeMat = new THREE.ShaderMaterial({
        vertexShader: NODE_VERT, fragmentShader: NODE_FRAG,
        transparent: true, depthWrite: false, blending: THREE.AdditiveBlending,
        uniforms: { uTime: { value: 0 }, uPulse: { value: 1 }, uDim: { value: 1 }, uRing: { value: 0 } },
      });
      nodePoints = new THREE.Points(nodeGeo, nodeMat);
      nodePoints.frustumCulled = false;
      scene.add(nodePoints);

      edgeActiveAttr = new THREE.BufferAttribute(eact, 1);
      const edgeGeo = new THREE.BufferGeometry();
      edgeGeo.setAttribute("position", new THREE.BufferAttribute(epos, 3));
      edgeGeo.setAttribute("aActive", edgeActiveAttr);
      edgeGeo.setAttribute("aColor", new THREE.BufferAttribute(ecol, 3));
      if (!edgeMat) edgeMat = new THREE.ShaderMaterial({
        vertexShader: EDGE_VERT, fragmentShader: EDGE_FRAG,
        transparent: true, depthWrite: false, blending: THREE.AdditiveBlending,
        uniforms: { uDim: { value: 1 } },
      });
      edgeLines = new THREE.LineSegments(edgeGeo, edgeMat);
      edgeLines.frustumCulled = false;
      scene.add(edgeLines);

      const act = gr.edges.map((e, i) => ({ e, i })).filter((x) => x.e.active || x.e.w > 0.55).slice(0, 66);
      const F = act.length * 3;
      const fpos = new Float32Array(F * 3), fcol = new Float32Array(F * 3), fsz = new Float32Array(F);
      flowState = [];
      let fi = 0;
      for (const { e, i } of act) {
        const c = CLUSTER_RGB[gr.nodes[e.a].cluster === "core" ? gr.nodes[e.b].cluster : gr.nodes[e.a].cluster];
        for (let k = 0; k < 3; k++) {
          flowState.push({ edge: i, t: Math.random(), speed: 0.25 + Math.random() * 0.5, dir: Math.random() < 0.5 ? 1 : -1 });
          fcol[fi * 3] = c[0] / 255; fcol[fi * 3 + 1] = c[1] / 255; fcol[fi * 3 + 2] = c[2] / 255;
          fsz[fi] = 0.7; fi++; // P13-D scene-scale
        }
      }
      flowPos = new THREE.BufferAttribute(fpos, 3);
      const flowGeo = new THREE.BufferGeometry();
      flowGeo.setAttribute("position", flowPos);
      flowGeo.setAttribute("aSize", new THREE.BufferAttribute(fsz, 1));
      flowGeo.setAttribute("aColor", new THREE.BufferAttribute(fcol, 3));
      if (!flowMat) flowMat = new THREE.ShaderMaterial({
        vertexShader: FLOW_VERT, fragmentShader: FLOW_FRAG,
        transparent: true, depthWrite: false, blending: THREE.AdditiveBlending,
        uniforms: { uDim: { value: 1 } },
      });
      flowPts = new THREE.Points(flowGeo, flowMat);
      flowPts.frustumCulled = false;
      scene.add(flowPts);

      agentsSpoke = gr.edgeByPair.get(`${gr.roots.zt}_${gr.hubs.agents}`) ?? -1;

      // labels: P13-C persona roots first, then hubs + agents + top wiki
      const rootLabels: Array<[number, string, string]> = [
        [gr.roots.moon, "MOONLIGHT", "rgb(196,181,253)"],
        [gr.roots.zt, "ZERO TWO", "rgb(244,114,182)"],
      ];
      rootLabels.forEach(([id, text, col]) => {
        const el = mkLabel(col);
        el.textContent = text;
        el.style.font = "10px 'Share Tech Mono',monospace";
        labels.push({ el, id });
      });
      (Object.keys(gr.hubs) as Array<keyof typeof gr.hubs>).forEach((c) => {
        const el = mkLabel(`rgb(${CLUSTER_RGB[c].join(",")})`);
        el.textContent = c.toUpperCase();
        labels.push({ el, id: gr.hubs[c] });
      });
      gr.nodes.forEach((n, i) => {
        if (n.type === "agent") {
          const el = mkLabel("rgb(150,180,255)");
          el.textContent = n.label;
          labels.push({ el, id: i });
        }
        if (n.type === "wiki" && n.importance >= 0.85) { // ≈ deg ≥ 8
          const el = mkLabel("rgb(196,181,253)");
          el.textContent = n.label;
          labels.push({ el, id: i });
        }
      });
    };

    g = buildGraph("fake");
    buildGraphObjects(g);
    // real sources replace the fake graph when they resolve
    fetchRealSources().then((real) => {
      if (!real) return; // offline → fake graph stays
      g = buildGraph("real", real);
      buildGraphObjects(g);
    });

    // ── warp state ──
    let warpT = -1, warpDir = 1;
    const setViewBoth = (v: GraphView) => {
      viewRef.current = v; setView(v);
      useHolo.getState().setGraphView(v); // P8a: shared view — sphere scene fades
    };
    // P13-B3: external graphView flips (setGraphView from scripts/other panes)
    // must reach viewRef too — recall + camera gates read viewRef, and before
    // this sync a store-level flip left them stuck on the stale view.
    useHolo.subscribe((st, prev) => {
      if (st.graphView !== prev.graphView) viewRef.current = st.graphView;
    });

    // ── recall timeline ──
    let recall: { t: number; candidates: number[]; winner: number; pathEdges: number[] } | null = null;

    // ── attribute writers ──
    const heatIdx = (i: number, v: number) => { if (heatAttr) { (heatAttr.array as Float32Array)[i] = v; heatAttr.needsUpdate = true; } };
    const edgeAct = (i: number, v: number) => {
      if (edgeActiveAttr) { const a = edgeActiveAttr.array as Float32Array; a[i * 2] = v; a[i * 2 + 1] = v; edgeActiveAttr.needsUpdate = true; }
    };

    // ── keyboard ──
    // ── P8c: REAL RECALL on ASRCompleted (debounce 300ms → /memory/search).
    // Lights the recall timeline with REAL vault hits mapped onto memory
    // nodes by label scoring. <1 result → skip silently. Runs only in GLOBAL.
    let recallDebounce: number | null = null;
    let unsubRecall: (() => void) | null = null;
    unsubRecall = useHolo.subscribe((st, prev) => {
      if (st.events === prev.events || !st.transcript) return;
      const latest = st.events[0];
      if (!latest || latest.name.toLowerCase() !== "asrcompleted") return;
      if (viewRef.current !== "GLOBAL") return;
      const transcript = st.transcript;
      if (recallDebounce) window.clearTimeout(recallDebounce);
      recallDebounce = window.setTimeout(async () => {
        if (!g) return;
        try {
          // P11b: recall retry ladder — the engine's catalog search is
          // exact-substring, so imperfect speech ("monlight engine") finds
          // nothing. On empty: retry the longest word alone, then its
          // 4-char prefix (progressive relaxation). Max 3 tries, 200ms apart.
          const query = (q: string) => fetch(`/engine/memory/search?q=${encodeURIComponent(q)}`).then((r) => r.json()).then((j) => String(j?.results ?? ""));
          let results = await query(transcript.slice(0, 80));
          let fuzzy = false;
          if (!results || results.includes("No results")) {
            const words = transcript.toLowerCase().split(/\W+/).filter((w: string) => w.length > 3).sort((a, b) => b.length - a.length);
            for (const w of words.slice(0, 2)) {
              await new Promise((res) => setTimeout(res, 200));
              results = await query(w);
              if (results && !results.includes("No results")) { fuzzy = true; break; }
              if (w.length > 4) {
                await new Promise((res) => setTimeout(res, 200));
                results = await query(w.slice(0, 4));
                if (results && !results.includes("No results")) { fuzzy = true; break; }
              }
            }
          }
          if (!results || results.includes("No results")) return; // nothing anywhere → silent skip
          if (fuzzy) useHolo.getState().pushActivity("system", `recall relaxed → ${transcript.slice(0, 18)}…`, false);
          // score lore/memory nodes by keyword overlap with transcript + results
          const words = (transcript.toLowerCase() + " " + results.toLowerCase()).split(/\W+/).filter((w: string) => w.length > 3);
          const scored = g.nodes
            .map((n, i) => {
              const l = n.label.toLowerCase();
              let score = 0;
              for (const w of words) if (l.includes(w)) score++;
              return { i, score };
            })
            .filter((x) => x.score > 0)
            .sort((a, b) => b.score - a.score)
            .slice(0, 4);
          if (!scored.length || recall) return;
          const winner = scored[0].i;
          const pathEdges: number[] = [];
          const seg = (a: number, b: number) => g!.edgeByPair.get(a < b ? `${a}_${b}` : `${b}_${a}`);
          const memHub = g.hubs.memory;
          const e1 = seg(winner, memHub);
          const e2 = seg(memHub, 0);
          if (e1 !== undefined) pathEdges.push(e1);
          if (e2 !== undefined) pathEdges.push(e2);
          recall = { t: 0, candidates: scored.map((s) => s.i), winner, pathEdges };
          // P13-B3 test hook: last recall outcome for verify scripts
          (window as unknown as Record<string, unknown>).__holoRecall = {
            ok: true, winner, winnerLabel: g.nodes[winner].label,
            winnerType: g.nodes[winner].type, edges: pathEdges.length,
            fuzzy,
          };
          useHolo.getState().pushActivity("recall", `${transcript.slice(0, 24)} → ${g.nodes[winner].label}`);
        } catch {
          /* offline → silent */
        }
      }, 300);
    });

    const onKey = (e: KeyboardEvent) => {
      const tag = (e.target as HTMLElement)?.tagName;
      if (tag === "INPUT" || tag === "TEXTAREA") return;
      if (e.key === "g" || e.key === "G") {
        if (viewRef.current === "PERSONA" && warpT < 0) { warpDir = 1; warpT = 0; setViewBoth("WARP"); useHolo.setState({ warpCaption: "ENTERING GLOBAL" }); }
        else if (viewRef.current === "GLOBAL" && warpT < 0) { warpDir = -1; warpT = 0; setViewBoth("WARP"); useHolo.setState({ warpCaption: "RETURNING TO CORE" }); }
      } else if (e.key === "Escape" && viewRef.current === "GLOBAL" && warpT < 0) {
        warpDir = -1; warpT = 0; setViewBoth("WARP"); useHolo.setState({ warpCaption: "RETURNING TO CORE" });
      } else if ((e.key === "m" || e.key === "M") && viewRef.current === "GLOBAL" && g && !recall) {
        // synthetic recall demo (offline-safe)
        const mems = g.memNodeIds.slice(0, 4);
        if (mems.length) {
          const winner = mems[0];
          const pathEdges: number[] = [];
          const seg = (a: number, b: number) => g!.edgeByPair.get(a < b ? `${a}_${b}` : `${b}_${a}`);
          const e1 = seg(winner, g.hubs.memory); const e2 = seg(g.hubs.memory, g.roots.moon);
          if (e1 !== undefined) pathEdges.push(e1);
          if (e2 !== undefined) pathEdges.push(e2);
          recall = { t: 0, candidates: mems, winner, pathEdges };
        }
      }
    };
    window.addEventListener("keydown", onKey);

    // ── camera ──
    const cam = { theta: 0.62, phi: 1.12, dist: 74 };
    let drag: { x: number; y: number } | null = null;
    const syncPointer = () => { renderer.domElement.style.pointerEvents = viewRef.current === "GLOBAL" ? "auto" : "none"; };
    syncPointer();
    const raycaster = new THREE.Raycaster();
    const pickNode = (mx: number, my: number): number => {
      if (!g || !nodePoints) return -1;
      const rect = renderer.domElement.getBoundingClientRect();
      raycaster.setFromCamera(new THREE.Vector2(
        ((mx - rect.left) / rect.width) * 2 - 1, -((my - rect.top) / rect.height) * 2 + 1), camera);
      const hits = raycaster.intersectObject(nodePoints);
      return hits.length ? (hits[0].index ?? -1) : -1;
    };
    const onMove = (ev: MouseEvent) => {
      if (viewRef.current !== "GLOBAL" || !g) return;
      const id = pickNode(ev.clientX, ev.clientY);
      renderer.domElement.style.cursor = id >= 0 ? "pointer" : "grab";
      // hover glow
      for (const l of labels) l.el.style.outline = "";
      if (id >= 0) heatIdx(id, 1.0);
    };
    const onDown = (ev: MouseEvent) => { drag = { x: ev.clientX, y: ev.clientY }; };
    const onUp = () => { drag = null; };
    const onDrag = (ev: MouseEvent) => {
      if (!drag) return;
      cam.theta -= (ev.clientX - drag.x) * 0.005;
      cam.phi = Math.max(0.15, Math.min(2.9, cam.phi - (ev.clientY - drag.y) * 0.005));
      drag = { x: ev.clientX, y: ev.clientY };
    };
    const onWheel = (ev: WheelEvent) => {
      if (viewRef.current !== "GLOBAL") return;
      cam.dist = Math.max(18, Math.min(95, cam.dist + ev.deltaY * 0.03));
      ev.preventDefault();
    };
    renderer.domElement.addEventListener("mousemove", onMove);
    renderer.domElement.addEventListener("mousedown", onDown);
    window.addEventListener("mouseup", onUp);
    renderer.domElement.addEventListener("mousemove", onDrag);
    renderer.domElement.addEventListener("wheel", onWheel, { passive: false });

    let raf = 0;
    let hidden = false;
    const onVis = () => { hidden = document.hidden; };
    document.addEventListener("visibilitychange", onVis);
    let labelTick = 0;
    let frames = 0, fpsWin = 0;

    const tick = (nowMs: number) => {
      raf = requestAnimationFrame(tick);
      if (hidden) return;
      const dtMs = 16;
      const dt = Math.min(0.05, dtMs / 1000);
      const t = nowMs / 1000;
      const st = useHolo.getState();

      // P8b-perf: the MindGraph renders ONLY when not PERSONA — with our
      // heavier 12k-point universes, rendering an invisible graph every frame
      // was the hidden 60fps→30fps drag (P8a regression lesson).
      const inGlobal = st.graphView !== "PERSONA" || warpT >= 0;
      if (!inGlobal) {
        // still monitor the store (view flips need to wake us) but skip all
        // render work — renderer.render skipped → zero GPU cost
        return;
      }

      frames++; fpsWin += dtMs;
      if (fpsWin >= 2000) { frames = 0; fpsWin = 0; }

      // warp timeline (out 1.45s smoothstep; back 1.2s)
      let warpK = 0;
      if (warpT >= 0) {
        warpT += dt;
        const dur = warpDir === 1 ? 1.45 : 1.2;
        const k = Math.min(1, warpT / dur);
        warpK = warpDir === 1 ? k * k * (3 - 2 * k) : 1 - k;
        if (warpT >= dur) { warpT = -1; setViewBoth(warpDir === 1 ? "GLOBAL" : "PERSONA"); useHolo.setState({ warpCaption: "" }); syncPointer(); }
      } else if (viewRef.current === "GLOBAL") warpK = 1;

      // persona dim: graph hidden in PERSONA view
      if (nodeMat) {
        nodeMat.uniforms.uTime.value = t;
        let pulse = 0.5;
        if (st.lifeState === "LISTENING") pulse = 1.2;
        else if (st.lifeState === "THINKING") pulse = 1.6;
        else if (st.lifeState === "SPEAKING") pulse = 2.0;
        else if (st.lifeState === "OFFLINE") pulse = 0.4;
        nodeMat.uniforms.uPulse.value = pulse;
        nodeMat.uniforms.uDim.value = 1 - warpK;
        if (agentsSpoke >= 0 && st.lifeState === "THINKING") {
          edgeAct(agentsSpoke, 0.3 + 0.7 * (0.5 + 0.5 * Math.sin(t * 9)));
        }
      }
      if (edgeMat) edgeMat.uniforms.uDim.value = 1 - warpK;
      if (flowMat) flowMat.uniforms.uDim.value = 1 - warpK;

      // recall timeline
      if (recall && g) {
        recall.t += dt;
        const rt = recall.t;
        const N = g.nodes.length;
        if (recall.winner >= N || !recall.candidates.every((c) => c < N)) {
          recall = null;
        } else {
          if (rt < 0.4) { heatIdx(0, 1); }
          if (nodeMat) nodeMat.uniforms.uRing.value = rt > 0.4 && rt < 1.4 ? 2 + (rt - 0.4) * 40 : 0;
          if (rt >= 1.0 && rt < 2.2) {
            const k = Math.floor((rt - 1.0) / 0.3);
            for (let i = 0; i <= Math.min(k, 3); i++) heatIdx(recall.candidates[i], 1);
          }
          if (rt >= 2.2 && rt < 2.8) heatIdx(recall.winner, 1.5);
          if (rt >= 2.8 && rt < 3.6) { for (const ei of recall.pathEdges) edgeAct(ei, 1); heatIdx(0, 1); }
          if (rt >= 4.0) {
            for (const c of recall.candidates) heatIdx(c, g.nodes[c].activity);
            heatIdx(recall.winner, g.nodes[recall.winner].activity);
            for (const ei of recall.pathEdges) { const e = g.edges[ei]; edgeAct(ei, e.active ? 1 : 0.15); }
            recall = null;
          }
        }
      } else if (nodeMat) nodeMat.uniforms.uRing.value = 0;

      // flows
      if (flowPts && g && flowPos) {
        const arr = flowPos.array as Float32Array;
        for (let i = 0; i < flowState.length; i++) {
          const fs = flowState[i];
          if (fs.edge >= g.edges.length) continue;
          fs.t += dt * fs.speed * fs.dir;
          if (fs.t > 1) { fs.t = 1; fs.dir = -1; }
          if (fs.t < 0) { fs.t = 0; fs.dir = 1; }
          const e = g.edges[fs.edge];
          const A = g.nodes[e.a], B = g.nodes[e.b];
          arr[i * 3] = A.x + (B.x - A.x) * fs.t;
          arr[i * 3 + 1] = A.y + (B.y - A.y) * fs.t;
          arr[i * 3 + 2] = A.z + (B.z - A.z) * fs.t;
        }
        flowPos.needsUpdate = true;
      }

      // camera: warp pull-back; P13-D GLOBAL — MIRROR THE SCENE CAMERA so the
      // graph lives in the SAME world space as the twin spheres (roots sit
      // pixel-on the universes; the old orbit cam floated the graph 120px off).
      const sceneCam = (window as unknown as Record<string, () => { x: number; y: number; z: number; fov: number } | undefined>).__holoSceneCam?.();
      if (viewRef.current === "GLOBAL" && warpK > 0.98 && sceneCam) {
        camera.position.set(sceneCam.x, sceneCam.y, sceneCam.z);
        if (Math.abs(camera.fov - sceneCam.fov) > 0.01) { camera.fov = sceneCam.fov; camera.updateProjectionMatrix(); }
        camera.lookAt(0, 0, 0);
      } else {
        const dist = 46 + (cam.dist - 46) * warpK;
        const idleTh = cam.theta + (viewRef.current === "GLOBAL" ? t * 0.02 : 0);
        camera.position.set(
          dist * Math.sin(cam.phi) * Math.sin(idleTh),
          dist * Math.cos(cam.phi),
          dist * Math.sin(cam.phi) * Math.cos(idleTh),
        );
        camera.lookAt(0, 0, 0);
      }

      // labels @10Hz
      labelTick += dtMs;
      if (labelTick >= 100) {
        labelTick = 0;
        const showK = warpK;
        for (const hl of labels) {
          if (!g) break;
          const n = g.nodes[hl.id];
          const p = new THREE.Vector3(n.x, n.y, n.z).project(camera);
          const sx = (p.x * 0.5 + 0.5) * W();
          const sy = (-p.y * 0.5 + 0.5) * H();
          const vis = showK > 0.5 && p.z < 1 && sx > 0 && sx < W() && sy > 0 && sy < H();
          hl.el.style.left = `${sx | 0}px`;
          hl.el.style.top = `${(sy - 16) | 0}px`;
          hl.el.style.opacity = vis ? String(showK) : "0";
        }
      }

      renderer.render(scene, camera);
    };
    raf = requestAnimationFrame(tick);

    const resize = () => {
      if (W() < 2 || H() < 2) return;
      renderer.setSize(W(), H());
      camera.aspect = W() / H();
      camera.updateProjectionMatrix();
    };
    const ro = new ResizeObserver(resize);
    ro.observe(mount);

    return () => {
      cancelAnimationFrame(raf);
      ro.disconnect();
      document.removeEventListener("visibilitychange", onVis);
      window.removeEventListener("keydown", onKey);
      if (recallDebounce) window.clearTimeout(recallDebounce);
      unsubRecall?.();
      window.removeEventListener("mouseup", onUp);
      renderer.domElement.removeEventListener("mousemove", onMove);
      renderer.domElement.removeEventListener("mousemove", onDrag);
      renderer.domElement.removeEventListener("mousedown", onDown);
      renderer.domElement.removeEventListener("wheel", onWheel);
      scene.traverse((o) => {
        const a = o as unknown as { geometry?: THREE.BufferGeometry; material?: THREE.Material };
        a.geometry?.dispose(); a.material?.dispose();
      });
      glowTex.dispose();
      renderer.dispose();
      labelLayer.remove();
      mount.removeChild(renderer.domElement);
    };
  }, []);

  // ── recall/search box (GLOBAL only; Enter → /engine/memory/search) ──
  const runSearch = async () => {
    const q = searchQ.trim();
    if (!q) return;
    try {
      const r = await fetch(`/engine/memory/search?q=${encodeURIComponent(q.slice(0, 80))}`);
      const j = await r.json();
      const lines = String(j?.results ?? "").split(/\n+/).map((l) => l.trim()).filter(Boolean).slice(0, 4);
      if (lines.length) {
        useHolo.getState().pushActivity("recall", `${q} → ${lines[0].slice(0, 46)}`);
      } else {
        useHolo.getState().pushActivity("recall", `${q} — no memory hits`);
      }
    } catch {
      useHolo.getState().pushActivity("recall", `${q} — search unavailable (offline)`);
    }
  };

  return (
    <div ref={mountRef} style={{ position: "absolute", inset: 0, pointerEvents: "none" }}>
      {/* P14-T4: wrapper is PE:none — it sits above the sphere canvas and used
          to swallow every mouse event in PERSONA view (spin/pan/ripple dead).
          The graph canvas opts back in (auto) only in WARP/GLOBAL below. */}
      {view === "GLOBAL" && (
        <input
          className="mono"
          value={searchQ}
          placeholder="search memory…"
          aria-label="search memory"
          onChange={(e) => setSearchQ(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter") { e.preventDefault(); runSearch(); }
            if (e.key === "Escape") { setSearchQ(""); (e.target as HTMLInputElement).blur(); }
            e.stopPropagation();
          }}
          style={{
            position: "absolute", top: 64, left: 16, width: 210,
            padding: "5px 9px", fontSize: 10,
            color: "var(--text)", background: "rgba(5,7,10,0.85)",
            border: "1px solid var(--glass-border)", outline: "none", borderRadius: 3,
            pointerEvents: "auto",
          }}
        />
      )}
      {view === "GLOBAL" && (
        <div className="mono" style={{
          position: "absolute", bottom: 92, left: 0, right: 0, textAlign: "center",
          fontSize: 9, letterSpacing: "0.2em", color: "var(--text-dim)", pointerEvents: "none",
        }}>
          DRAG ROTATE · SCROLL ZOOM · M RECALL DEMO · G/ESC RETURN TO PERSONA
        </div>
      )}
    </div>
  );
}