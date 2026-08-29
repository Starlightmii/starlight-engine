/**
 * P3b/P3c/P3d/P3e — MIND GRAPH RENDERER.
 *
 * The GLOBAL view: her whole mind as a living constellation. One core node
 * (her), four hub clusters (MEMORY / AGENTS / TASKS / SIGNALS), small-world
 * links, flow particles riding the active edges. ENTERING GLOBAL is the
 * video move: the persona field contracts into the core node, the camera
 * pulls back through the starfield, the graph fades in around her.
 *
 * DISCIPLINE (kept from P2): state changes mutate UNIFORMS/attributes in
 * place. No per-frame allocations, no geometry rebuilds, no new objects.
 *   • node heat/phase/size live in BufferAttributes updated by index
 *   • edge activity is one Float32 attribute + needsUpdate on the range
 *   • warp + recall are scalar timeline animators
 */
import { useEffect, useRef, useState } from "react";
import * as THREE from "three";
import { useHolo } from "../store/holo";
import { FieldEngine } from "../field";
import {
  generateGraph, pickRecall, hubSummary, CLUSTER_RGB, buildRealGraph,
  parseMemoryRecent, parseTimelineTurns, appendNode,
  type GraphData, type Tier, type ClusterId,
} from "./model";
import { buildDataSource, refreshIncremental, realRecall, type DataSource } from "./dataSource";

// ─── shader: node points ─────────────────────────────────────────────────────
const NODE_VERT = `
attribute float aSize;   // base size
attribute float aHeat;   // 0..1 activity heat (drives glow)
attribute float aPhase;  // pulse phase offset
attribute vec3 aColor;   // cluster tint
uniform float uTime;
uniform float uPulse;    // life pulse (core shimmer etc.)
uniform float uDim;      // global dim (warp fade)
uniform float uFocus;    // 0..1 camera-focus zoom-in factor (dof-ish)
uniform float uRing;    // recall search-ring radius (0 = off)
varying vec3 vColor;
varying float vGlow;
void main() {
  vColor = aColor;
  float pulse = 0.5 + 0.5 * sin(uTime * 1.6 + aPhase * 6.28318);
  // recall ring: nodes near the expanding radius flash
  float ringGlow = 0.0;
  if (uRing > 0.0) {
    float d = length(position);
    float near = 1.0 - smoothstep(0.0, 2.5, abs(d - uRing));
    ringGlow = near * 0.8;
  }
  vGlow = max(aHeat * (0.55 + 0.45 * pulse * uPulse), ringGlow);
  vec4 mv = modelViewMatrix * vec4(position, 1.0);
  gl_PointSize = aSize * (0.85 + vGlow * 0.6) * (140.0 / -mv.z) * (1.0 + uFocus);
  gl_Position = projectionMatrix * mv;
}`;
const NODE_FRAG = `
varying vec3 vColor;
varying float vGlow;
uniform float uDim;
void main() {
  vec2 uv = gl_PointCoord - 0.5;
  float d = length(uv);
  if (d > 0.5) discard;
  float core = smoothstep(0.5, 0.0, d);
  float glow = pow(core, 2.6);
  vec3 col = vColor * (0.35 + vGlow * 1.1);
  float a = glow * (0.35 + vGlow * 0.65) * (1.0 - uDim);
  gl_FragColor = vec4(col * (0.4 + glow * 1.2), a);
}`;

// ─── shader: edges ───────────────────────────────────────────────────────────
const EDGE_VERT = `
attribute float aW;      // weight
attribute float aActive; // 0..1 activity
attribute vec3 aColor;
varying float vA;
varying vec3 vColor;
void main() {
  vColor = aColor;
  vA = aActive;
  gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0);
}`;
const EDGE_FRAG = `
varying float vA;
varying vec3 vColor;
uniform float uOpacity;
uniform float uDim;
void main() {
  vec3 col = mix(vColor * 0.5, vColor, vA);
  float a = uOpacity * (0.10 + 0.06 * vA) * (1.0 - uDim);
  gl_FragColor = vec4(col, a);
}`;

// flow particles ride edges — plain Points with a small CPU lerp (≤300)
const FLOW_VERT = `
attribute float aSize;
attribute vec3 aColor;
varying vec3 vColor;
void main() {
  vColor = aColor;
  vec4 mv = modelViewMatrix * vec4(position, 1.0);
  gl_PointSize = aSize * (120.0 / -mv.z);
  gl_Position = projectionMatrix * mv;
}`;
const FLOW_FRAG = `
varying vec3 vColor;
uniform float uDim;
void main() {
  vec2 uv = gl_PointCoord - 0.5;
  float d = length(uv);
  if (d > 0.5) discard;
  float core = smoothstep(0.5, 0.05, d);
  gl_FragColor = vec4(vColor, core * 0.9 * (1.0 - uDim));
}`;

type GraphView = "PERSONA" | "WARP" | "GLOBAL";

interface Props { tier: Tier }

export default function MindGraph({ tier }: Props) {
  const mountRef = useRef<HTMLDivElement>(null);
  const [view, setView] = useState<GraphView>("PERSONA");
  const viewRef = useRef<GraphView>("PERSONA");
  const [hoverLabel, setHoverLabel] = useState<{ x: number; y: number; label: string } | null>(null);

  // exposed for tests: live graph state
  const [stats, setStats] = useState({ nodes: 0, edges: 0, fps: 60, recallActive: false });

  // P4 bridges between render-time JSX and the effect's closure
  const gRef = useRef<GraphData | null>(null);                 // live graph for the search box
  const triggerRecall = useRef<((c: number[], w: number, e: number[]) => void) | null>(null); // M5 reuse
  const flashNodes = useRef<number[]>([]);                      // search matches to flash

  useEffect(() => {
    const mount = mountRef.current;
    if (!mount) return;

    // ── scene / camera / renderer (one-time) ──
    const W = () => mount.clientWidth || 1280;
    const H = () => mount.clientHeight || 800;
    const renderer = new THREE.WebGLRenderer({ antialias: false, alpha: true, powerPreference: "low-power" });
    renderer.setSize(W(), H());
    renderer.setPixelRatio(Math.min(1.5, window.devicePixelRatio));
    // P3e: the graph canvas only takes pointer events in GLOBAL view; in
    // PERSONA view it is invisible and must not swallow holo clicks.
    renderer.domElement.style.pointerEvents = "none";
    mount.appendChild(renderer.domElement);
    const scene = new THREE.Scene();
    const camera = new THREE.PerspectiveCamera(55, W() / H(), 0.1, 400);
    camera.position.set(0, 0, 46);

    // P3b: hub label layer — 4 divs projected at 10Hz (no React churn).
    // Hovered + active-path nodes reuse the hoverLabel state.
    const labelLayer = document.createElement("div");
    labelLayer.style.cssText = "position:absolute;inset:0;pointer-events:none;overflow:hidden";
    mount.appendChild(labelLayer);
    const hubLabels: Array<{ el: HTMLDivElement; id: number }> = [];
    // P4-M6: dynamic node labels (agents/memory-top3/latest task)
    const dynLabelEls: Array<{ el: HTMLDivElement; id: number }> = [];
    const mkLabel = (txt: string, color: string) => {
      const el = document.createElement("div");
      el.textContent = txt;
      el.style.cssText = `position:absolute;transform:translate(-50%,-50%);font:10px 'JetBrains Mono',monospace;letter-spacing:0.18em;color:${color};text-shadow:0 0 6px rgba(0,0,0,0.9);opacity:0;transition:opacity .5s`;
      labelLayer.appendChild(el);
      return el;
    };

    // ── graph data ──
    // P4: REAL data first (engine :8771 + services), synthetic fallback.
    let g: GraphData | null = null;
    let dataSource: DataSource | null = null;
    let realData = false;
    const TEXT = tier === "TEXT";
    // buffer headroom: tier node/edge budget + incremental slack (M2 appends
    // never reallocate — writes stay inside these capacities)
    const NODE_CAP = TEXT ? 0 : (tier === "LOW" ? 90 : tier === "MED" ? 160 : 260) + 40;
    const EDGE_CAP = TEXT ? 0 : (tier === "LOW" ? 220 : tier === "MED" ? 400 : 700) + 80;

    // core↔agents spoke edge index (THINKING flicker target)
    let agentsSpoke = -1;
    let memSpoke = -1;

    // ── node points ──
    let nodePoints: THREE.Points | null = null;
    let nodeMat: THREE.ShaderMaterial | null = null;
    let heatAttr: THREE.BufferAttribute | null = null;
    let sizeAttr: THREE.BufferAttribute | null = null;
    let posAttr: THREE.BufferAttribute | null = null;
    let colorAttr: THREE.BufferAttribute | null = null;
    let nodeCount = 0;

    // ── edges ──
    let edgeLines: THREE.LineSegments | null = null;
    let edgeMat: THREE.ShaderMaterial | null = null;
    let edgeActiveAttr: THREE.BufferAttribute | null = null;
    let edgeCount = 0;

    // ── flows ──
    let flowPts: THREE.Points | null = null;
    let flowMat: THREE.ShaderMaterial | null = null;
    let flowPos: THREE.BufferAttribute | null = null;
    // flow particle state (edge idx, progress, speed, direction) — hoisted so
    // the tick loop can lerp it regardless of build branch
    let flowState: Array<{ edge: number; t: number; speed: number; dir: 1 | -1 }> = [];
    let flowCount = 0;

    const v3 = (n: { x: number; y: number; z: number }) => new THREE.Vector3(n.x, n.y, n.z);

    // M3: agent node index (label → node id) — must exist BEFORE the first
    // buildGraphObjects call (it calls indexAgents at the end). Cleared on
    // every rebuild so stale ids from a previous graph can never survive.
    const agentNodeIds: Record<string, number> = {};
    const indexAgents = (gr: GraphData) => {
      for (const k of Object.keys(agentNodeIds)) delete agentNodeIds[k];
      for (const [id, n] of gr.nodes.entries()) if (n.type === "agent") agentNodeIds[n.label.toLowerCase()] = id;
    };

    /**
     * Build (or rebuild after async real data lands) the GPU buffers from a
     * graph. Buffers are allocated at CAPACITY; nodeCount/edgeCount track the
     * live length so appends are pure attribute writes.
     */
    const buildGraphObjects = (gr: GraphData) => {
      const N = gr.nodes.length;
      const E = gr.edges.length;
      if (N > NODE_CAP || E > EDGE_CAP) {
        // defensive: trim newest-first if a real build overshot capacity
        gr = {
          ...gr,
          nodes: gr.nodes.slice(0, NODE_CAP),
          edges: gr.edges.filter((e) => e.a < NODE_CAP && e.b < NODE_CAP).slice(0, EDGE_CAP),
        };
      }
      const pos = new Float32Array(NODE_CAP * 3);
      const size = new Float32Array(NODE_CAP);
      const heat = new Float32Array(NODE_CAP);
      const phase = new Float32Array(NODE_CAP);
      const color = new Float32Array(NODE_CAP * 3);
      const writeNode = (i: number) => {
        const n = gr.nodes[i];
        pos[i * 3] = n.x; pos[i * 3 + 1] = n.y; pos[i * 3 + 2] = n.z;
        size[i] = n.type === "core" ? 26 : n.type === "hub" ? 15 : 5 + n.importance * 7;
        heat[i] = n.activity;
        phase[i] = n.phase;
        const c = CLUSTER_RGB[n.cluster];
        color[i * 3] = c[0] / 255; color[i * 3 + 1] = c[1] / 255; color[i * 3 + 2] = c[2] / 255;
      };
      for (let i = 0; i < N; i++) writeNode(i);
      nodeCount = N;

      const epos = new Float32Array(EDGE_CAP * 6);
      const ew = new Float32Array(EDGE_CAP * 2);
      const eact = new Float32Array(EDGE_CAP * 2);
      const ecol = new Float32Array(EDGE_CAP * 6);
      const writeEdge = (i: number) => {
        const e = gr.edges[i];
        const A = gr.nodes[e.a], B = gr.nodes[e.b];
        epos[i * 6] = A.x; epos[i * 6 + 1] = A.y; epos[i * 6 + 2] = A.z;
        epos[i * 6 + 3] = B.x; epos[i * 6 + 4] = B.y; epos[i * 6 + 5] = B.z;
        const c = CLUSTER_RGB[A.cluster === "core" ? B.cluster : A.cluster];
        for (const k of [0, 1]) {
          ecol[i * 6 + k * 3] = c[0] / 255; ecol[i * 6 + k * 3 + 1] = c[1] / 255; ecol[i * 6 + k * 3 + 2] = c[2] / 255;
          ew[i * 2 + k] = e.w; eact[i * 2 + k] = e.active ? 1 : 0.15;
        }
      };
      for (let i = 0; i < E; i++) writeEdge(i);
      edgeCount = E;

      // (re)create geometry — only called on mount and once when real data
      // replaces the synthetic placeholder. Appends never come through here.
      nodePoints?.geometry.dispose();
      edgeLines?.geometry.dispose();
      flowPts?.geometry.dispose();

      posAttr = new THREE.BufferAttribute(pos, 3);
      sizeAttr = new THREE.BufferAttribute(size, 1);
      heatAttr = new THREE.BufferAttribute(heat, 1);
      colorAttr = new THREE.BufferAttribute(color, 3);
      const nodeGeo = new THREE.BufferGeometry();
      nodeGeo.setAttribute("position", posAttr);
      nodeGeo.setAttribute("aSize", sizeAttr);
      nodeGeo.setAttribute("aHeat", heatAttr);
      nodeGeo.setAttribute("aPhase", new THREE.BufferAttribute(phase, 1));
      nodeGeo.setAttribute("aColor", colorAttr);
      nodeGeo.setDrawRange(0, nodeCount);
      if (!nodeMat) {
        nodeMat = new THREE.ShaderMaterial({
          vertexShader: NODE_VERT, fragmentShader: NODE_FRAG,
          transparent: true, depthWrite: false, blending: THREE.AdditiveBlending,
          uniforms: { uTime: { value: 0 }, uPulse: { value: 1 }, uDim: { value: 1 }, uFocus: { value: 0 }, uRing: { value: 0 } },
        });
      }
      if (!nodePoints) {
        nodePoints = new THREE.Points(nodeGeo, nodeMat);
        nodePoints.frustumCulled = false;
        scene.add(nodePoints);
      } else {
        nodePoints.geometry = nodeGeo;
      }

      const edgeGeo = new THREE.BufferGeometry();
      edgeGeo.setAttribute("position", new THREE.BufferAttribute(epos, 3));
      edgeGeo.setAttribute("aW", new THREE.BufferAttribute(ew, 1));
      edgeActiveAttr = new THREE.BufferAttribute(eact, 1);
      edgeGeo.setAttribute("aActive", edgeActiveAttr);
      edgeGeo.setAttribute("aColor", new THREE.BufferAttribute(ecol, 3));
      edgeGeo.setDrawRange(0, edgeCount * 2);
      if (!edgeMat) {
        edgeMat = new THREE.ShaderMaterial({
          vertexShader: EDGE_VERT, fragmentShader: EDGE_FRAG,
          transparent: true, depthWrite: false, blending: THREE.AdditiveBlending,
          uniforms: { uOpacity: { value: 1 }, uDim: { value: 1 } },
        });
      }
      if (!edgeLines) {
        edgeLines = new THREE.LineSegments(edgeGeo, edgeMat);
        edgeLines.frustumCulled = false;
        scene.add(edgeLines);
      } else {
        edgeLines.geometry = edgeGeo;
      }

      // flows on active edges (≤ tier budget)
      const specFlows = tier === "FULL" ? 300 : tier === "MED" ? 150 : 60;
      const act = gr.edges.map((e, i) => ({ e, i })).filter((x) => x.e.active || x.e.w > 0.55).slice(0, Math.floor(specFlows / 3));
      const F = act.length * 3;
      const fpos = new Float32Array(F * 3);
      const fcol = new Float32Array(F * 3);
      const fsz = new Float32Array(F);
      flowState = [];
      let fi = 0;
      for (const { e, i } of act) {
        const c = CLUSTER_RGB[gr.nodes[e.a].cluster === "core" ? gr.nodes[e.b].cluster : gr.nodes[e.a].cluster];
        for (let k = 0; k < 3; k++) {
          flowState.push({ edge: i, t: Math.random(), speed: 0.25 + Math.random() * 0.5, dir: Math.random() < 0.5 ? 1 : -1 });
          fcol[fi * 3] = c[0] / 255; fcol[fi * 3 + 1] = c[1] / 255; fcol[fi * 3 + 2] = c[2] / 255;
          fsz[fi] = 2.2;
          fi++;
        }
      }
      flowCount = fi;
      flowPos = new THREE.BufferAttribute(fpos, 3);
      const flowGeo = new THREE.BufferGeometry();
      flowGeo.setAttribute("position", flowPos);
      flowGeo.setAttribute("aSize", new THREE.BufferAttribute(fsz, 1));
      flowGeo.setAttribute("aColor", new THREE.BufferAttribute(fcol, 3));
      if (!flowMat) {
        flowMat = new THREE.ShaderMaterial({
          vertexShader: FLOW_VERT, fragmentShader: FLOW_FRAG,
          transparent: true, depthWrite: false, blending: THREE.AdditiveBlending,
          uniforms: { uDim: { value: 1 } },
        });
      }
      if (!flowPts) {
        flowPts = new THREE.Points(flowGeo, flowMat);
        flowPts.frustumCulled = false;
        scene.add(flowPts);
      } else {
        flowPts.geometry = flowGeo;
      }

      // spoke indices for state flicker / recall + M3 agent index
      agentsSpoke = gr.edgeByPair.get(`0_${gr.hubs.agents}`) ?? -1;
      memSpoke = gr.edgeByPair.get(`0_${gr.hubs.memory}`) ?? -1;
      indexAgents(gr);

      // hub labels (rebuilt with the graph)
      for (const hl of hubLabels) hl.el.remove();
      hubLabels.length = 0;
      (Object.keys(gr.hubs) as Array<keyof typeof gr.hubs>).forEach((c) => {
        const hubId = gr.hubs[c];
        const n = gr.nodes[hubId];
        const rgb = CLUSTER_RGB[c as keyof typeof CLUSTER_RGB];
        const el = mkLabel(n.label, `rgb(${rgb[0]},${rgb[1]},${rgb[2]})`);
        hubLabels.push({ el, id: hubId });
      });
    };

    /**
     * P4 M2 — append an incremental node WITHOUT rebuilding geometry: write
     * the attribute slots at nodeCount/edgeCount, bump drawRange, needsUpdate.
     */
    const appendNodeToGpu = (gr: GraphData, nodeId: number, edgeIdx: number): boolean => {
      if (!nodePoints || !edgeLines || !posAttr || !sizeAttr || !heatAttr || !colorAttr || !edgeActiveAttr) return false;
      if (nodeId >= NODE_CAP || edgeIdx >= EDGE_CAP) return false;
      const n = gr.nodes[nodeId];
      const pa = posAttr.array as Float32Array;
      pa[nodeId * 3] = n.x; pa[nodeId * 3 + 1] = n.y; pa[nodeId * 3 + 2] = n.z;
      (sizeAttr.array as Float32Array)[nodeId] = 5 + n.importance * 7;
      (heatAttr.array as Float32Array)[nodeId] = n.activity;
      (colorAttr.array as Float32Array)[nodeId * 3] = CLUSTER_RGB[n.cluster][0] / 255;
      (colorAttr.array as Float32Array)[nodeId * 3 + 1] = CLUSTER_RGB[n.cluster][1] / 255;
      (colorAttr.array as Float32Array)[nodeId * 3 + 2] = CLUSTER_RGB[n.cluster][2] / 255;
      const e = gr.edges[edgeIdx];
      const eposA = (edgeLines.geometry.getAttribute("position") as THREE.BufferAttribute).array as Float32Array;
      const ecolA = (edgeLines.geometry.getAttribute("aColor") as THREE.BufferAttribute).array as Float32Array;
      const ewA = (edgeLines.geometry.getAttribute("aW") as THREE.BufferAttribute).array as Float32Array;
      const A = gr.nodes[e.a], B = gr.nodes[e.b];
      eposA[edgeIdx * 6] = A.x; eposA[edgeIdx * 6 + 1] = A.y; eposA[edgeIdx * 6 + 2] = A.z;
      eposA[edgeIdx * 6 + 3] = B.x; eposA[edgeIdx * 6 + 4] = B.y; eposA[edgeIdx * 6 + 5] = B.z;
      const c = CLUSTER_RGB[A.cluster === "core" ? B.cluster : A.cluster];
      for (const k of [0, 1]) {
        ecolA[edgeIdx * 6 + k * 3] = c[0] / 255; ecolA[edgeIdx * 6 + k * 3 + 1] = c[1] / 255; ecolA[edgeIdx * 6 + k * 3 + 2] = c[2] / 255;
        ewA[edgeIdx * 2 + k] = e.w;
        (edgeActiveAttr.array as Float32Array)[edgeIdx * 2 + k] = e.active ? 1 : 0.15;
      }
      nodeCount = Math.max(nodeCount, nodeId + 1);
      edgeCount = Math.max(edgeCount, edgeIdx + 1);
      nodePoints.geometry.setDrawRange(0, nodeCount);
      edgeLines.geometry.setDrawRange(0, edgeCount * 2);
      posAttr.needsUpdate = true; sizeAttr.needsUpdate = true; heatAttr.needsUpdate = true; colorAttr.needsUpdate = true;
      edgeActiveAttr.needsUpdate = true;
      (edgeLines.geometry.getAttribute("position") as THREE.BufferAttribute).needsUpdate = true;
      (edgeLines.geometry.getAttribute("aColor") as THREE.BufferAttribute).needsUpdate = true;
      (edgeLines.geometry.getAttribute("aW") as THREE.BufferAttribute).needsUpdate = true;
      // give the fresh edge a flow particle
      if (flowState.length < 300 && flowPts) {
        flowState.push({ edge: edgeIdx, t: 0, speed: 0.5, dir: 1 });
      }
      return true;
    };

    // ── P3c: WARP timeline (scalar animator; no rebuilds) ──
    // phases: contract(0.35s) → pullback(1.1s cubic) → fadein(0.6s)
    let warpT = -1;         // start time of the current warp; -1 = idle
    let warpDir = 1;         // 1 persona→global, -1 global→persona
    const setViewBoth = (v: GraphView) => {
      viewRef.current = v; setView(v); syncPointer();
      useHolo.getState().setGraphView(v); // P3g: TopBar badge
    };
    const syncPointer = () => {
      // graph canvas interactive ONLY in GLOBAL view (hover/click/drag/zoom)
      renderer.domElement.style.pointerEvents = viewRef.current === "GLOBAL" ? "auto" : "none";
    };

    const startWarp = (dir: 1 | -1) => {
      if (warpT >= 0) return;                 // input locked during warp
      warpDir = dir; warpT = 0;
      setViewBoth("WARP");
    };

    // ── P3d: RECALL timeline (scalar animator) ──
    // core flash → ring expand → 4 candidates light in sequence → winner
    // brightens → path returns to core → core flash → decay
    let recall: { t: number; candidates: number[]; winner: number; pathEdges: number[] } | null = null;

    // ── P4: initial build — REAL data, synthetic fallback ──
    if (!TEXT) {
      // placeholder graph immediately (synthetic tier shape) so the warp
      // always has something; real data replaces it when the fetch resolves
      g = generateGraph(tier === "LOW" ? "LOW" : tier === "MED" ? "MED" : "FULL");
      buildGraphObjects(g);
      gRef.current = g;
      // M5: expose a recall trigger (search box reuses the recall timeline)
      triggerRecall.current = (candidates, winner, pathEdges) => {
        if (recall) return;
        recall = { t: 0, candidates, winner, pathEdges };
        setStats((s) => ({ ...s, recallActive: true }));
      };
      const bootReal = async () => {
        const src = await buildDataSource(tier === "LOW" ? "LOW" : tier === "MED" ? "MED" : "FULL");
        if (!alive || TEXT) return;
        dataSource = src;
        g = src.graph;
        realData = src.real;
        buildGraphObjects(src.graph);
        gRef.current = g;
        recall = null; // graph replaced — any running recall is stale
        setStats((s) => ({ ...s, recallActive: false }));
        useHolo.getState().setGraphStats({ nodes: src.graph.nodes.length, edges: src.graph.edges.length, fps: useHolo.getState().graphStats.fps });
        // M2 polls: memory 60s, turns 10s, agents 10s — incremental only
        const memPoll = window.setInterval(async () => {
          if (!dataSource || !g) return;
          const id = await refreshIncremental(dataSource, "memory");
          if (id !== null && g) {
            const lastEdge = g.edges.length - 1;
            appendNodeToGpu(g, id, lastEdge);
            useHolo.getState().setGraphStats({ nodes: g.nodes.length, edges: g.edges.length, fps: useHolo.getState().graphStats.fps });
          }
        }, 60000);
        const turnPoll = window.setInterval(async () => {
          if (!dataSource) return;
          const id = await refreshIncremental(dataSource, "turn");
          if (id !== null && g) {
            const lastEdge = g.edges.length - 1;
            appendNodeToGpu(g, id, lastEdge);
            useHolo.getState().setGraphStats({ nodes: g.nodes.length, edges: g.edges.length, fps: useHolo.getState().graphStats.fps });
          }
        }, 10000);
        pollTimers.push(memPoll, turnPoll);
      };
      bootReal();
    }

    // M2 poll timer registry (cleaned on unmount)
    const pollTimers: number[] = [];
    let alive = true; // effect lifetime — async builds + polls check this

    // ── M3: LIVE EVENT → NODE ACTIVITY (store subscription) ──
    // asr→ASR · router→ENG · tts-q→TTS · wake→ENG · verified→ENG green flash ·
    // interrupted→ENG red flash. Attribute writes only.
    const AGENT_BY_EVENT: Record<string, string> = {
      asrpartial: "asr", asrcompleted: "asr", asrfinished: "asr", speechdetected: "asr",
      llmstarted: "eng", llmtoken: "eng", llmfinished: "eng",
      ttsstarted: "tts", ttssentenceplayed: "tts",
      wakedetected: "eng", speakerverified: "eng", userinterrupted: "eng",
    };
    const unsub = useHolo.subscribe((st, prev) => {
      if (!g || st.events === prev.events) return;
      const latest = st.events[0];
      if (!latest) return;
      const key = latest.raw.toLowerCase().replace(/[^a-z0-9]/g, "");
      const agentKey = AGENT_BY_EVENT[key];
      if (agentKey && agentNodeIds[agentKey] !== undefined) {
        heatIdx(agentNodeIds[agentKey], 1.0); // decays via life pulse naturally
      }
    });

    // ── M4: REAL RECALL on ASRCompleted (debounce 300ms) ──
    let recallDebounce: number | null = null;
    const unsubRecall = useHolo.subscribe((st, prev) => {
      if (!g || st.events === prev.events || !st.transcript) return;
      const latest = st.events[0];
      if (!latest || latest.raw.toLowerCase() !== "ASRCompleted".toLowerCase()) return;
      const transcript = st.transcript;
      if (recallDebounce) window.clearTimeout(recallDebounce);
      recallDebounce = window.setTimeout(async () => {
        if (!g || !dataSource) return;
        const hit = await realRecall(g, transcript);
        if (!hit || !alive) return; // <1 result → skip silently
        if (recall) return; // a demo is running
        recall = { t: 0, candidates: hit.candidates, winner: hit.winner, pathEdges: hit.pathEdges };
        setStats((s) => ({ ...s, recallActive: true }));
      }, 300);
    });

    // ── camera control (P3e) ──
    // dist: persona camera sits at 46; global view default 74 (pull-back).
    const camState = { theta: 0.62, phi: 1.12, dist: 74, focus: 0, shake: 0 };
    let drag: { x: number; y: number } | null = null;
    let focusTarget = 0; // node id or -1
    let hovered = -1;
    let hoverValid = false;

    // raycast helpers (only on demand)
    const raycaster = new THREE.Raycaster();
    const pickNode = (mx: number, my: number): number => {
      if (TEXT || !nodePoints) return -1;
      const rect = renderer.domElement.getBoundingClientRect();
      raycaster.setFromCamera(new THREE.Vector2(
        ((mx - rect.left) / rect.width) * 2 - 1,
        -((my - rect.top) / rect.height) * 2 + 1,
      ), camera);
      const hits = raycaster.intersectObject(nodePoints);
      // Points raycast threshold is finicky; fall back to nearest-in-2D
      if (hits.length) {
        const idx = hits[0].index ?? -1;
        if (idx !== null && idx >= 0) return idx;
      }
      return -1;
    };

    const onClick = (ev: MouseEvent) => {
      if (viewRef.current !== "GLOBAL" || TEXT) return;
      const id = pickNode(ev.clientX, ev.clientY);
      if (id >= 0) { focusTarget = id; }        // click node → focus ease
      else { focusTarget = 0; }                 // click empty → return to core
    };
    const onDbl = (ev: MouseEvent) => {
      if (viewRef.current !== "GLOBAL" || TEXT) return;
      const id = pickNode(ev.clientX, ev.clientY);
      if (id >= 0 && g) {
        // expand neighborhood: light the node + its neighbors (attribute writes)
        const neigh = g.adjacency.get(id) ?? [];
        heatIdx(id, 1);
        for (const nId of neigh) heatIdx(nId, 1);
      }
    };
    const onMove = (ev: MouseEvent) => {
      if (viewRef.current !== "GLOBAL" || TEXT) { setHoverLabel(null); return; }
      const id = pickNode(ev.clientX, ev.clientY);
      if (id >= 0 && g) {
        hovered = id; hoverValid = true;
        setHoverLabel({ x: ev.clientX, y: ev.clientY, label: g.nodes[id].label });
        renderer.domElement.style.cursor = "pointer";
      } else {
        hovered = -1; hoverValid = false;
        setHoverLabel(null);
        renderer.domElement.style.cursor = "grab";
      }
    };
    const onDown = (ev: MouseEvent) => { drag = { x: ev.clientX, y: ev.clientY }; };
    const onUp = () => { drag = null; };
    const onDragMove = (ev: MouseEvent) => {
      if (!drag) return;
      camState.theta -= (ev.clientX - drag.x) * 0.005;
      camState.phi = Math.max(0.15, Math.min(2.9, camState.phi - (ev.clientY - drag.y) * 0.005));
      drag = { x: ev.clientX, y: ev.clientY };
    };
    const onWheel = (ev: WheelEvent) => {
      if (viewRef.current !== "GLOBAL") return;
      camState.dist = Math.max(18, Math.min(90, camState.dist + ev.deltaY * 0.03));
      ev.preventDefault();
    };
    renderer.domElement.addEventListener("click", onClick);
    renderer.domElement.addEventListener("dblclick", onDbl);
    renderer.domElement.addEventListener("mousemove", onMove);
    renderer.domElement.addEventListener("mousedown", onDown);
    renderer.domElement.addEventListener("mouseup", onUp);
    renderer.domElement.addEventListener("mousemove", onDragMove);
    renderer.domElement.addEventListener("wheel", onWheel, { passive: false });

    const onKey = (ev: KeyboardEvent) => {
      const tag = (ev.target as HTMLElement)?.tagName;
      if (tag === "INPUT" || tag === "TEXTAREA") return;
      if (ev.key === "g" || ev.key === "G") {
        if (viewRef.current === "PERSONA") startWarp(1);
        else if (viewRef.current === "GLOBAL") startWarp(-1);
      } else if (ev.key === "Escape" && viewRef.current === "GLOBAL") {
        startWarp(-1);
      } else if ((ev.key === "m" || ev.key === "M") && viewRef.current === "GLOBAL" && g && recall === null) {
        const r = pickRecall(g);
        recall = { t: 0, candidates: r.candidates, winner: r.winner, pathEdges: r.pathEdges };
        setStats((s) => ({ ...s, recallActive: true }));
      }
    };
    window.addEventListener("keydown", onKey);

    // heat a node (attribute write, no rebuild)
    function heatIdx(i: number, v: number) {
      if (!heatAttr) return;
      heatAttr.array[i] = v;
      heatAttr.needsUpdate = true;
    }
    function edgeAct(i: number, v: number) {
      if (!edgeActiveAttr) return;
      const arr = edgeActiveAttr.array as Float32Array;
      arr[i * 2] = v; arr[i * 2 + 1] = v;
      edgeActiveAttr.needsUpdate = true;
    }

    // ── animation loop ──
    let raf = 0;
    let last = performance.now();
    let frames = 0; let fpsWin = 0; let fps = 60;
    let labelTick = 0;
    const resize = () => {
      renderer.setSize(W(), H());
      camera.aspect = W() / H();
      camera.updateProjectionMatrix();
    };
    const ro = new ResizeObserver(resize);
    ro.observe(mount);

    const tick = (now: number) => {
      raf = requestAnimationFrame(tick);
      const dtMs = now - last; last = now;
      const dt = Math.min(0.05, dtMs / 1000);
      const t = now / 1000;
      const st = useHolo.getState();

      // fps window (2s)
      frames++; fpsWin += dtMs;
      if (fpsWin >= 2000) {
        fps = (frames * 1000) / fpsWin;
        frames = 0; fpsWin = 0;
        setStats((s) => ({ ...s, fps: Math.round(fps) }));
        // P3g: publish live counts + fps for the TopBar badge
        useHolo.getState().setGraphStats({ nodes: g?.nodes.length ?? 0, edges: g?.edges.length ?? 0, fps: Math.round(fps) });
      }

      // ── warp timeline ──
      let personaK = viewRef.current === "PERSONA" ? 1 : 0;
      if (warpT >= 0) {
        warpT += dt;
        if (warpDir === 1) {
          // contract 0.35s → pullback 1.1s → fadein 0.6s = 2.05s total
          if (warpT >= 2.05) { warpT = -1; setViewBoth("GLOBAL"); }
        } else {
          // reverse: fadeout 0.5s → dive 0.9s → reform 0.45s = 1.85s
          if (warpT >= 1.85) { warpT = -1; setViewBoth("PERSONA"); }
        }
      }
      if (viewRef.current === "WARP") personaK = warpDir === 1 ? Math.max(0, 1 - warpT / 0.9) : Math.min(1, warpT / 1.0);

      // ── recall timeline (synthetic demo; real hook P4) ──
      if (recall) {
        recall.t += dt;
        const rt = recall.t;
        // guard: graph may have been rebuilt under us (real data landing) —
        // clamp reads to the live node range
        const N = g ? g.nodes.length : 0;
        const cand = recall.candidates.filter((c) => c < N);
        if (recall.winner >= N || cand.length === 0) {
          recall = null; // graph changed mid-recall — abandon gracefully
          setStats((s) => ({ ...s, recallActive: false }));
        } else {
        // 0-0.4 core flash | 0.4-1.4 ring expand | 1.0-2.2 candidates seq
        // | 2.2-2.8 winner | 2.8-3.6 path return | 3.6-4.0 core flash | 4-5 decay
        if (rt < 0.4) {
          heatIdx(0, 1.0);
          if (memSpoke >= 0) edgeAct(memSpoke, 1);
        }
        // ring expands from core through the whole mind (0.4→1.4s)
        if (nodeMat) nodeMat.uniforms.uRing.value = rt > 0.4 && rt < 1.4 ? 2 + ((rt - 0.4) / 1.0) * 40 : 0;
        if (rt >= 1.0 && rt < 2.2) {
          const k = Math.floor((rt - 1.0) / 0.3);
          for (let i = 0; i <= Math.min(k, 3); i++) heatIdx(recall.candidates[i], 1);
        }
        if (rt >= 2.2 && rt < 2.8) { heatIdx(recall.winner, 1.5); }
        if (rt >= 2.8 && rt < 3.6) {
          for (const ei of recall.pathEdges) edgeAct(ei, 1);
          heatIdx(0, 1.0);
        }
        if (rt >= 4.0) {
          // decay: reset touched attributes to their stored base values
          heatIdx(0, 0.9);
          for (const c of recall.candidates) heatIdx(c, g!.nodes[c].activity);
          heatIdx(recall.winner, g!.nodes[recall.winner].activity);
          for (const ei of recall.pathEdges) {
            const e = g!.edges[ei];
            edgeAct(ei, e.active ? 1 : 0.15);
          }
          if (memSpoke >= 0) {
            const e = g!.edges[memSpoke];
            edgeAct(memSpoke, e.active ? 1 : 0.15);
          }
          recall = null;
          setStats((s) => ({ ...s, recallActive: false }));
        }
        } // end live-range guard
      }

      // ── life uniforms → graph behavior (reuse P2 lifeState) ──
      if (nodeMat) {
        const life = st.lifeState;
        nodeMat.uniforms.uTime.value = t;
        // LISTENING: core pulse + signal shimmer; THINKING: agent edge flicker;
        // SPEAKING: radial wave; ERROR/OFFLINE: dim slow pulse
        let pulse = 0.5;
        if (life === "LISTENING") pulse = 1.2;
        else if (life === "THINKING") pulse = 1.6;
        else if (life === "SPEAKING") pulse = 2.0;
        else if (life === "ERROR") pulse = 0.3;
        else if (life === "OFFLINE") pulse = 0.4;
        nodeMat.uniforms.uPulse.value = pulse;
        // uDim: 1 = fully hidden (persona view), 0 = fully visible (global view).
        // personaK: 1 in PERSONA, 0 in GLOBAL, eased during WARP.
        nodeMat.uniforms.uDim.value = personaK;
        // THINKING flicker: core↔agents spoke brightens/flickers
        if (life === "THINKING" && agentsSpoke >= 0 && edgeActiveAttr) {
          const flick = 0.5 + 0.5 * Math.sin(t * 9.0);
          edgeAct(agentsSpoke, 0.3 + flick * 0.7);
        }
      }
      if (edgeMat) edgeMat.uniforms.uDim.value = personaK;
      if (flowMat) flowMat.uniforms.uDim.value = personaK;

      // ── flow particles: lerp along active edges (guard: rebuilt graph may
      //    have fewer edges than the flow state references) ──
      if (flowPts && g && flowPos) {
        const maxE = g.edges.length;
        const arr = flowPos.array as Float32Array;
        for (let i = 0; i < flowState.length; i++) {
          const fs = flowState[i];
          if (fs.edge >= maxE) continue;
          fs.t += dt * fs.speed * fs.dir;
          if (fs.t > 1) { fs.t = 1; fs.dir = -1; }
          if (fs.t < 0) { fs.t = 0; fs.dir = 1; }
          const e = g.edges[fs.edge];
          const A = g.nodes[e.a], B = g.nodes[e.b];
          const tt = fs.t;
          arr[i * 3] = A.x + (B.x - A.x) * tt;
          arr[i * 3 + 1] = A.y + (B.y - A.y) * tt;
          arr[i * 3 + 2] = A.z + (B.z - A.z) * tt;
        }
        flowPos.needsUpdate = true;
      }

      // ── camera ──
      // warp pull-back: persona dist 46 → global dist 74 (camState.dist, user
      // zoomable 18..90). Single axis (straight out along +Z look vector at
      // start), no roll, no shake — the spec's no-dizziness rules.
      let warpK = 0;
      if (viewRef.current === "WARP") {
        const k = warpDir === 1 ? Math.min(1, warpT / 1.45) : 1 - Math.min(1, warpT / 1.35);
        warpK = k * k * (3 - 2 * k); // smoothstep
      } else if (viewRef.current === "GLOBAL") warpK = 1;
      const globalDist = camState.dist;
      const dist = 46 + (globalDist - 46) * warpK;
      // idle drift (extremely slow, never aggressive)
      const idleTh = camState.theta + (viewRef.current === "GLOBAL" ? t * 0.02 : 0);
      camera.position.set(
        dist * Math.sin(camState.phi) * Math.sin(idleTh),
        dist * Math.cos(camState.phi),
        dist * Math.sin(camState.phi) * Math.cos(idleTh),
      );
      camera.lookAt(0, 0, 0);
      // focus ease on a clicked node
      if (focusTarget > 0 && g) {
        const n = g.nodes[focusTarget];
        camera.lookAt(n.x * 0.5, n.y * 0.5, n.z * 0.5); // gentle move toward cluster
      }

      // ── label projection @10Hz (P3b hubs + P4-M6 real nodes) ──
      // agents ALWAYS labeled; memory top-3 by mtime; latest task; hubs.
      labelTick += dtMs;
      if (labelTick >= 100) {
        labelTick = 0;
        const showK = 1 - personaK; // 1 when global
        // M6: pick real-node labels to show (rebuilt each tick — 10Hz, cheap)
        const dynLabels: Array<{ id: number }> = [];
        if (g && realData) {
          // agents always
          for (const [k, id] of Object.entries(agentNodeIds)) if (id >= 0) dynLabels.push({ id });
          // memory top-3 (first 3 memory nodes — buildRealGraph sorts newest
          // first, so indices 0-2 of memNodeIds are the newest)
          const memIds = g.memNodeIds ?? [];
          for (let i = 0; i < Math.min(3, memIds.length); i++) dynLabels.push({ id: memIds[i] });
          // latest task (first task node)
          const latestTask = g.nodes.findIndex((n) => n.type === "task");
          if (latestTask >= 0) dynLabels.push({ id: latestTask });
        }
        // sync the dynamic label pool with the pick (create/remove as needed)
        while (dynLabelEls.length < dynLabels.length) {
          const el = mkLabel("", "var(--text)");
          el.style.fontSize = "9px";
          el.style.letterSpacing = "0.08em";
          el.style.opacity = "0";
          dynLabelEls.push({ el, id: -1 });
        }
        while (dynLabelEls.length > dynLabels.length) dynLabelEls.pop()?.el.remove();
        for (let i = 0; i < dynLabels.length; i++) {
          dynLabelEls[i].id = dynLabels[i].id;
          if (g) dynLabelEls[i].el.textContent = g.nodes[dynLabels[i].id].label.slice(0, 22);
        }
        // project all labels (hubs + dynamic)
        const all = [...hubLabels, ...dynLabelEls];
        for (const hl of all) {
          if (!g) break;
          const n = g.nodes[hl.id];
          const p = new THREE.Vector3(n.x, n.y, n.z).project(camera);
          const sx = (p.x * 0.5 + 0.5) * W();
          const sy = (-p.y * 0.5 + 0.5) * H();
          const vis = showK > 0.5 && p.z < 1 && sx > 0 && sx < W() && sy > 0 && sy < H();
          hl.el.style.left = `${sx | 0}px`;
          hl.el.style.top = `${(sy - 18) | 0}px`;
          hl.el.style.opacity = vis ? String(showK) : "0";
        }
      }

      // ── M5: search matches flash (3s window) ──
      if (flashNodes.current.length && Date.now() - searchFlashBridge.current < 3000) {
        for (const id of flashNodes.current) heatIdx(id, 1.0);
      } else if (flashNodes.current.length) {
        flashNodes.current = [];
      }

      renderer.render(scene, camera);
    };
    raf = requestAnimationFrame(tick);

    // expose live state for tests + App wiring
    (window as unknown as Record<string, unknown>).__mindGraph = {
      get view() { return viewRef.current; },
      startWarp, tier,
      getStats: () => ({ nodes: g?.nodes.length ?? 0, edges: g?.edges.length ?? 0 }),
      recallActive: () => recall !== null,
    };

    return () => {
      alive = false;
      cancelAnimationFrame(raf);
      for (const t of pollTimers) window.clearInterval(t);
      if (recallDebounce) window.clearTimeout(recallDebounce);
      unsub();
      unsubRecall();
      for (const hl of [...hubLabels, ...dynLabelEls]) hl.el.remove();
      hubLabels.length = 0;
      dynLabelEls.length = 0;
      ro.disconnect();
      window.removeEventListener("keydown", onKey);
      renderer.domElement.removeEventListener("click", onClick);
      renderer.domElement.removeEventListener("dblclick", onDbl);
      renderer.domElement.removeEventListener("mousemove", onMove);
      renderer.domElement.removeEventListener("mousemove", onDragMove);
      renderer.domElement.removeEventListener("mousedown", onDown);
      renderer.domElement.removeEventListener("mouseup", onUp);
      renderer.domElement.removeEventListener("wheel", onWheel);
      scene.traverse((o) => {
        const any2 = o as unknown as { geometry?: THREE.BufferGeometry; material?: THREE.Material };
        any2.geometry?.dispose();
        any2.material?.dispose();
      });
      renderer.dispose();
      labelLayer.remove();
      mount.removeChild(renderer.domElement);
    };
  }, [tier]);

  const lifeState = useHolo((s) => s.lifeState);
  const online = useHolo((s) => s.online);
  const [hubInfo] = useState(() => hubSummary(null, "TEXT"));

  // ── M5: SEARCH BOX (GLOBAL view only) ──
  const [searchQ, setSearchQ] = useState("");
  const searchRef = useRef<HTMLInputElement>(null);
  const searchFlashBridge = useRef<number>(0);
  const flashNodesBridge = useRef<number[]>([]);

  const runSearch = async () => {
    const q = searchQ.trim();
    if (!q || !gRef.current) return;
    const hit = await realRecall(gRef.current, q);
    if (!hit) return;
    // uRing sweep + matches bright for 3s
    searchFlashBridge.current = Date.now();
    flashNodesBridge.current = hit.candidates;
    flashNodes.current = hit.candidates;
    // also trigger the visual ring via the M-key recall timeline (reuse)
    triggerRecall.current?.(hit.candidates, hit.winner, hit.pathEdges);
  };

  return (
    <div ref={mountRef} className="mind-graph-mount" style={{ position: "absolute", inset: 0 }}>
      {tier === "TEXT" ? (
        <div className="mono" style={{ position: "absolute", inset: 0, display: "flex", flexDirection: "column", alignItems: "center", justifyContent: "center", gap: 8, color: "var(--text)", pointerEvents: "none" }}>
          <div style={{ fontSize: 11, letterSpacing: "0.3em", color: "var(--text-dim)" }}>MIND GRAPH · TEXT</div>
          {hubInfo.map((h) => (
            <div key={h.label} className="mono" style={{ fontSize: 13, color: h.label === "MEMORY" ? "#A78BFA" : h.label === "AGENTS" ? "#60A5FA" : h.label === "TASKS" ? "#FBBF24" : "#34D399" }}>
              {h.label} · {h.count} NODES
            </div>
          ))}
        </div>
      ) : (
        <>
          {/* view badge + tier + counts (P3g) */}
          <div className="mono" style={{ position: "absolute", top: 8, left: "50%", transform: "translateX(-50%)", fontSize: 10, letterSpacing: "0.28em", color: "var(--text-dim)", pointerEvents: "none" }}>
            {view} · {tier} · {stats.nodes}N {stats.edges}E · {stats.fps}FPS
          </div>
          {/* life label persists in global view */}
          <div className="mono" style={{
            position: "absolute", bottom: 64, left: 0, right: 0, textAlign: "center",
            fontSize: 10, letterSpacing: "0.22em", pointerEvents: "none",
            color: lifeState === "ERROR" ? "var(--alert)" : lifeState === "OFFLINE" ? "var(--text-dim)" : "var(--text)",
          }}>
            {lifeState}{!online && lifeState !== "ERROR" ? " · DEMO" : ""}
          </div>
          {/* M5 — search box (GLOBAL view only): Enter → vault search,
              uRing sweep + matches bright 3s; ESC clears. */}
          {view === "GLOBAL" && (
            <input
              ref={searchRef}
              className="mono"
              value={searchQ}
              placeholder="search memory…"
              aria-label="search memory"
              onChange={(e) => setSearchQ(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter") { e.preventDefault(); runSearch(); }
                if (e.key === "Escape") { setSearchQ(""); flashNodes.current = []; (e.target as HTMLInputElement).blur(); }
                e.stopPropagation(); // never leak keys to the global handlers
              }}
              style={{
                position: "absolute", top: 40, left: 16,
                width: 220, padding: "5px 9px",
                fontSize: 11, letterSpacing: "0.04em",
                color: "var(--text)", background: "rgba(5,7,10,0.85)",
                border: "1px solid var(--glass-border)", outline: "none",
                borderRadius: 3,
              }}
            />
          )}
          {/* hover label */}
          {hoverLabel && (
            <div className="mono" style={{
              position: "absolute", left: hoverLabel.x + 14, top: hoverLabel.y - 10,
              fontSize: 11, color: "var(--text)", background: "rgba(5,7,10,0.85)",
              border: "1px solid var(--glass-border)", padding: "3px 7px", pointerEvents: "none",
            }}>
              {hoverLabel.label}
            </div>
          )}
          {/* interaction hints */}
          {view === "GLOBAL" && (
            <div className="mono" style={{ position: "absolute", bottom: 86, left: 0, right: 0, textAlign: "center", fontSize: 9, letterSpacing: "0.2em", color: "var(--text-dim)", pointerEvents: "none" }}>
              DRAG ROTATE · SCROLL ZOOM · CLICK FOCUS · DBLCLICK EXPAND · M RECALL · G/ESC RETURN
            </div>
          )}
        </>
      )}
    </div>
  );
}