/**
 * HOLO SCENE (P8b) — THE TWO UNIVERSES.
 *
 * Moonlight (calm violet, 3 symmetric spiral arms) and Zero Two (wild pink,
 * 2 asymmetric arms) orbit a shared center as a binary star, joined by a
 * shared-memory edge bundle. Each = ONE Points draw call, GPU-morphed
 * between SPHERE / SPIRAL / CONSTELLATION / WAVE via shape weights.
 *
 * Everything from P7 is preserved and upgraded: the restored dotted core is
 * aPos0 (the SPHERE shape); hover repel, click ripple, drag spin w/ inertia,
 * wheel zoom, dblclick persona swap, connection web, emotion colors, rings,
 * waveform — now driving both universes.
 *
 * Keys 1-4 morph shapes; LifeState auto-biases (THINKING→constellation,
 * SPEAKING→spiral pulse, IDLE→slow spiral). GLOBAL fades both toward the
 * mind-graph (P8a contract).
 */
import { useEffect, useRef } from "react";
import * as THREE from "three";
import { useHolo, STATE_UNIFORMS, mouthLive } from "./store";

// P14-T8: ?nodrift=1 pins the camera — pixel/anchor verifiers need a
// deterministic vantage (production always drifts; this is test-only).
const NO_DRIFT = new URLSearchParams(window.location.search).has("nodrift");

// P12: WebGL capability probe — Firefox on some systems blocklists WebGL2
// (AllowWebgl2:false) or WebGL entirely; THREE.WebGLRenderer then THROWS,
// which unmounts the whole app. Probe once, lazily; result cached.
let glProbe: boolean | null = null;
export function webglAvailable(): boolean {
  if (glProbe !== null) return glProbe;
  try {
    const c = document.createElement("canvas");
    const gl = c.getContext("webgl2") || c.getContext("webgl");
    glProbe = !!gl;
  } catch {
    glProbe = false;
  }
  return glProbe;
}
import {
  buildShapeTargets, makeUniverseUniforms, shapeWeightsMorph,
  GALAXY_VERT, GALAXY_FRAG, UNIVERSE_COLORS, CORE_COLORS, PERSONA_RHYTHM, type ShapeIdx,
} from "./universe";
import { buildLoreCatalog, layoutConstellation, loreWeight } from "./lore";
import { GestureBus } from "./gesture";

const MOONLIGHT = UNIVERSE_COLORS.moonlight;
const ZERO_TWO = UNIVERSE_COLORS.zero_two;

// P13: the film v3 palette (pre-P13 look) kept for the LEGACY LOOK toggle OFF.
// White-hot cores + violet/pink arms — the "washed" look some builds loved.
const FILM_COLORS = {
  moonlight: new THREE.Color("#C4B5FD"),
  zero_two: new THREE.Color("#F472B6"),
} as const;
const FILM_CORES = {
  moonlight: new THREE.Color("#F3E8FF"),
  zero_two: new THREE.Color("#FFE3EE"),
} as const;

// layout: binary star — moonlight orbits -3.6 on x, zero two +3.6 (wide
// enough for two full galaxies); scale keeps each galaxy ~6 world units
const UNIVERSE_OFFSET = { moonlight: -3.6, zero_two: 3.6 } as const;
const UNIVERSE_SCALE = 3.4;
const N_PER = 12000; // per universe — DENSITY IS THE LOOK (research: 10-30k)

// P8f tier budgets — visible dots per universe (drawRange; buffers stay
// allocated, we just render fewer). Edges/rings scale similarly.
const TIER_DOTS: Record<string, number> = { FULL: N_PER, MED: 6000, LOW: 1400, TEXT: 0 };
const TIER_RING_DOTS: Record<string, number> = { FULL: 1, MED: 0.66, LOW: 0.4, TEXT: 0 };

// cluster hues (§2.1) — dots carry their cluster color attribute
const CLUSTER_HUES: Record<string, THREE.Color> = {
  MEMORY: new THREE.Color("#A78BFA"),
  EMOTION: new THREE.Color("#F472B6"),
  VOICE: new THREE.Color("#34D399"),
  TIMELINE: new THREE.Color("#FBBF24"),
  AGENTS: new THREE.Color("#60A5FA"),
  RELATIONS: new THREE.Color("#94A3B8"),
};
const CLUSTER_KEYS = Object.keys(CLUSTER_HUES);

export function HoloScene({ side = "full" }: { side?: "full" | "left" | "right" }) {
  const mountRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const mount = mountRef.current;
    if (!mount) return;
    // P12: no WebGL → don't even try to build a renderer (it throws and
    // unmounts the app). The fallback UI (ascii view) is chosen by App.
    if (!webglAvailable()) return;
    const W = () => mount.clientWidth || 640;
    const H = () => mount.clientHeight || 800;

    const renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true, powerPreference: "low-power" });
    renderer.setPixelRatio(Math.min(1.5, window.devicePixelRatio));
    renderer.setSize(W(), H());
    mount.appendChild(renderer.domElement);
    const scene = new THREE.Scene();
    const camera = new THREE.PerspectiveCamera(50, W() / H(), 0.1, 400);
    // P13: camera Y is eased per-tick (camY); starts at the v1 legacy vantage
    // so film mode "rises" into its high composition on boot.
    camera.position.set(0, 2.6, 17);
    camera.lookAt(0, 0, 0);

    const glowTex = (() => {
      const c = document.createElement("canvas");
      c.width = c.height = 64;
      const ctx = c.getContext("2d")!;
      const g = ctx.createRadialGradient(32, 32, 1, 32, 32, 32);
      g.addColorStop(0, "rgba(255,255,255,1)");
      g.addColorStop(0.25, "rgba(255,255,255,0.55)");
      g.addColorStop(0.6, "rgba(255,255,255,0.12)");
      g.addColorStop(1, "rgba(255,255,255,0)");
      ctx.fillStyle = g;
      ctx.fillRect(0, 0, 64, 64);
      const tex = new THREE.CanvasTexture(c);
      tex.needsUpdate = true;
      return tex;
    })();

    // ── per-universe builders ────────────────────────────────────────────
    interface Universe {
      key: "moonlight" | "zero_two";
      points: THREE.Points;
      mat: THREE.ShaderMaterial;
      uniforms: ReturnType<typeof makeUniverseUniforms>;
      seeds: Float32Array;
      weights: THREE.Vector4;      // live shape weights
      morphFrom: THREE.Vector4;    // morph start snapshot
      morphTo: ShapeIdx;
      morphK: number;              // 1 = idle, 0→1 during morph
      spin: number;                // own yaw
      group: THREE.Group;
      legacyIndex: THREE.BufferAttribute;  // P13: strided 2600-dot sample for legacy
    }
    const universes: Universe[] = [];
    let starfield: THREE.Points | null = null;

    const buildUniverse = (key: "moonlight" | "zero_two") => {
      // P8c: CONSTELLATION layout from the LORE CATALOG — real node homes
      // (clusters on orbital shells; shared bridges face the other universe).
      const catalog = buildLoreCatalog();
      const baseLayout = layoutConstellation(catalog, key);
      // expand the node layout to per-dot homes (loreWeight dots per node,
      // deterministic sub-scatter), then pad to N_PER
      const layout = new Float32Array(N_PER * 3);
      const h = (x: number) => {
        const s = Math.sin(x * 127.1 + 311.7) * 43758.5453;
        return s - Math.floor(s);
      };
      const mine = catalog.filter((n) => n.persona === key || n.persona === "shared");
      let di = 0;
      for (let ni = 0; ni < mine.length && di < N_PER; ni++) {
        const w = loreWeight(mine[ni]);
        for (let k = 0; k < w && di < N_PER; k++, di++) {
          layout[di * 3] = baseLayout[ni * 3] + (h(di * 1.7) - 0.5) * 0.12;
          layout[di * 3 + 1] = baseLayout[ni * 3 + 1] + (h(di * 3.1) - 0.5) * 0.12;
          layout[di * 3 + 2] = baseLayout[ni * 3 + 2] + (h(di * 7.3) - 0.5) * 0.12;
        }
      }
      // pad the rest with a loose outer halo (deterministic)
      for (; di < N_PER; di++) {
        const u = h(di * 11.1), v = h(di * 13.7), w2 = h(di * 17.3);
        const r = 0.55 + 0.5 * w2;
        const th = u * Math.PI * 2;
        const ph = Math.acos(2 * v - 1);
        layout[di * 3] = r * Math.sin(ph) * Math.cos(th);
        layout[di * 3 + 1] = r * Math.sin(ph) * Math.sin(th) * 0.8;
        layout[di * 3 + 2] = r * Math.cos(ph);
      }
      const seeds = new Float32Array(N_PER);
      for (let i = 0; i < N_PER; i++) seeds[i] = Math.random();
      const [p0, p1, p2, p3] = buildShapeTargets(N_PER, layout, seeds, key);

      const geo = new THREE.BufferGeometry();
      geo.setAttribute("position", new THREE.BufferAttribute(p0, 3)); // base pos = aPos0
      geo.setAttribute("aPos0", new THREE.BufferAttribute(p0, 3));
      geo.setAttribute("aPos1", new THREE.BufferAttribute(p1, 3));
      geo.setAttribute("aPos2", new THREE.BufferAttribute(p2, 3));
      geo.setAttribute("aPos3", new THREE.BufferAttribute(p3, 3));
      const phase = new Float32Array(N_PER);
      const size = new Float32Array(N_PER);
      const cluster = new Float32Array(N_PER);
      const color = new Float32Array(N_PER * 3);
      const density = new Float32Array(N_PER);
      const h2 = (x: number) => {
        const s = Math.sin(x * 127.1 + 311.7) * 43758.5453;
        return s - Math.floor(s);
      };
      for (let i = 0; i < N_PER; i++) {
        phase[i] = Math.random();
        // P13: v1's exact size roll (2.2..4.8) — the fat disks ARE the old
        // look's crisp limb arcs; 1.7..3.9 thinned them to a washed smear.
        size[i] = 2.2 + Math.random() * 2.6;
        const ck = CLUSTER_KEYS[Math.floor(seeds[i] * CLUSTER_KEYS.length) % CLUSTER_KEYS.length];
        cluster[i] = CLUSTER_KEYS.indexOf(ck);
        const c = CLUSTER_HUES[ck];
        color[i * 3] = c.r; color[i * 3 + 1] = c.g; color[i * 3 + 2] = c.b;
        // density: bulge (18%) and inner-arm dots are DENSE → glow stacks;
        // outer scatter reads as sparse dust. Power-bias for the film look.
        const isBulge = i < N_PER * 0.18;
        density[i] = isBulge
          ? 0.85 + h2(i * 3.3) * 0.15
          : Math.pow(1 - h2(i * 7.7), 2.2) * (0.9 - 0.5 * h2(i * 5.1));
      }
      geo.setAttribute("aPhase", new THREE.BufferAttribute(phase, 1));
      geo.setAttribute("aSize", new THREE.BufferAttribute(size, 1));
      geo.setAttribute("aCluster", new THREE.BufferAttribute(cluster, 1));
      geo.setAttribute("aColor", new THREE.BufferAttribute(color, 3));
      geo.setAttribute("aDensity", new THREE.BufferAttribute(density, 1));
      // never cull (morph moves dots far from the origin bbox)
      geo.boundingSphere = new THREE.Sphere(new THREE.Vector3(), 50);

      // P13: LEGACY LOOK samples 2600 dots EVENLY (every stride-th dot) — the
      // v1 look was 2600 dots spread over the WHOLE sphere. A plain drawRange
      // prefix would take one fib-cap (a dense polar cluster) and stack it
      // white; an index keeps the uniform spread.
      const stride = Math.ceil(N_PER / 2600);
      const legacyIdx: number[] = [];
      for (let li = 0; li < N_PER; li += stride) legacyIdx.push(li);
      const legacyIndex = new THREE.BufferAttribute(new Uint16Array(legacyIdx), 1);

      const uniforms = makeUniverseUniforms(
        key === "moonlight" ? MOONLIGHT : ZERO_TWO,
        key === "moonlight" ? CORE_COLORS.moonlight : CORE_COLORS.zero_two,
      );
      const mat = new THREE.ShaderMaterial({
        vertexShader: GALAXY_VERT, fragmentShader: GALAXY_FRAG,
        transparent: true, depthWrite: false, blending: THREE.AdditiveBlending,
        uniforms: uniforms as unknown as Record<string, THREE.IUniform>,
      });
      const points = new THREE.Points(geo, mat);
      points.frustumCulled = false;
      const group = new THREE.Group();
      group.position.x = UNIVERSE_OFFSET[key];
      group.rotation.z = key === "zero_two" ? 0.4 : 0; // curious tilt
      group.add(points);
      scene.add(group);

      universes.push({
        key, points, mat, uniforms, seeds,
        weights: new THREE.Vector4(1, 0, 0, 0),
        morphFrom: new THREE.Vector4(1, 0, 0, 0),
        morphTo: 0, morphK: 1,
        spin: key === "moonlight" ? 0.4 : -0.55,
        group,
        legacyIndex,
      });
    };
    buildUniverse("moonlight");
    buildUniverse("zero_two");

    // P13 test hook: shader-truth palette probe (screenshots are too dim to
    // bin the legacy/film palettes apart; uniforms are the ground truth).
    (window as unknown as Record<string, unknown>).__holoPalette = () =>
      Object.fromEntries(universes.map((u) => [
        u.key,
        {
          arm: `#${(u.uniforms.uPersona.value as THREE.Color).getHexString()}`,
          core: `#${(u.uniforms.uCore.value as THREE.Color).getHexString()}`,
          // P13: render-state probe — uOpacity/uLegacy/uDim feed the white-clip math
          opacity: u.uniforms.uOpacity.value,
          legacy: u.uniforms.uLegacy.value,
          dim: u.uniforms.uDim.value,
          scale: u.uniforms.uScale.value,
          shapeW: [u.uniforms.uShapeW.value.x, u.uniforms.uShapeW.value.y, u.uniforms.uShapeW.value.z, u.uniforms.uShapeW.value.w],
          humor: u.uniforms.uHumor.value,
          cnf: u.uniforms.uCnf.value,
          cam: [camera.position.x, camera.position.y, camera.position.z],
        },
      ]));

    // P13-D: live camera bridge — the mind graph polls this every frame so its
    // GLOBAL camera can MATCH the sphere scene camera exactly (shared world
    // space → graph roots sit pixel-on the two universe spheres).
    (window as unknown as Record<string, unknown>).__holoSceneCam = () => ({
      x: camera.position.x, y: camera.position.y, z: camera.position.z,
      fov: camera.fov,
    });

    // ── P8 v2: BACKGROUND STARFIELD — depth + layering (film-HUD trick) ────
    // 1400 far stars, tiny + dim, both hues: makes the two galaxies feel
    // like they float in a real void instead of on a black rectangle.
    {
      const STAR_N = 1400;
      const sp = new Float32Array(STAR_N * 3);
      const sc = new Float32Array(STAR_N * 3);
      const ss = new Float32Array(STAR_N);
      for (let i = 0; i < STAR_N; i++) {
        // far shell 40-90 units, biased away from the galactic plane
        const r = 42 + Math.random() * 48;
        const th = Math.random() * Math.PI * 2;
        const ph = Math.acos(2 * Math.random() - 1);
        sp[i * 3] = r * Math.sin(ph) * Math.cos(th);
        sp[i * 3 + 1] = r * Math.sin(ph) * Math.sin(th);
        sp[i * 3 + 2] = r * Math.cos(ph);
        const hue = Math.random() < 0.55 ? MOONLIGHT : ZERO_TWO;
        const dim = 0.25 + Math.random() * 0.5;
        sc[i * 3] = hue.r * dim; sc[i * 3 + 1] = hue.g * dim; sc[i * 3 + 2] = hue.b * dim;
        ss[i] = 0.5 + Math.random() * 1.1;
      }
      const sgeo = new THREE.BufferGeometry();
      sgeo.setAttribute("position", new THREE.BufferAttribute(sp, 3));
      sgeo.setAttribute("color", new THREE.BufferAttribute(sc, 3));
      // starfield uses plain PointsMaterial (vertexColors) — 1 draw call
      starfield = new THREE.Points(sgeo, new THREE.PointsMaterial({
        size: 0.09, sizeAttenuation: true, vertexColors: true,
        transparent: true, opacity: 0.8, depthWrite: false, blending: THREE.AdditiveBlending,
      }));
      starfield.frustumCulled = false;
      scene.add(starfield);
    }

    // ── P8 v2: CORE GLOW SPRITES — the white-hot binary hearts ────────────
    // One large additive sprite at each galaxy center (scaled with breath):
    // additive density stacks into the film's blown-out hot core.
    const mkCoreGlow = (key: "moonlight" | "zero_two"): THREE.Sprite => {
      const mat = new THREE.SpriteMaterial({
        map: glowTex, color: (key === "moonlight" ? CORE_COLORS.moonlight : CORE_COLORS.zero_two).clone(),
        transparent: true, opacity: 0.5, depthWrite: false, blending: THREE.AdditiveBlending,
      });
      const spr = new THREE.Sprite(mat);
      spr.scale.setScalar(2.6);
      spr.position.x = UNIVERSE_OFFSET[key];
      scene.add(spr);
      return spr;
    };
    const coreGlows: THREE.Sprite[] = [mkCoreGlow("moonlight"), mkCoreGlow("zero_two")];

    // ── shared-memory edge bundle (joins the two universes) ─────────────
    const BRIDGE_N = 90;
    const bridgeGeo = new THREE.BufferGeometry();
    const bridgePos = new Float32Array(BRIDGE_N * 6);
    const bridgeAlpha = new Float32Array(BRIDGE_N * 2);
    // P13-D5: stable pair indices + per-frame live-position rebuild
    const bridgePairA = new Int32Array(BRIDGE_N);
    const bridgePairB = new Int32Array(BRIDGE_N);
    bridgeGeo.setAttribute("position", new THREE.BufferAttribute(bridgePos, 3));
    bridgeGeo.setAttribute("aAlpha", new THREE.BufferAttribute(bridgeAlpha, 1));
    const bridgeMat = new THREE.ShaderMaterial({
      transparent: true, depthWrite: false, blending: THREE.AdditiveBlending,
      uniforms: { uDim: { value: 0 }, uColorA: { value: MOONLIGHT.clone() }, uColorB: { value: ZERO_TWO.clone() } },
      vertexShader: `
        attribute float aAlpha; varying float vA;
        void main() { vA = aAlpha; gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0); }`,
      fragmentShader: `
        varying float vA; uniform vec3 uColorA; uniform vec3 uColorB; uniform float uDim;
        void main() { gl_FragColor = vec4(mix(uColorA, uColorB, vPointCoordX()), vA * 0.4 * (1.0 - uDim)); }`
        .replace("vPointCoordX()", "(gl_FragCoord.x * 0.002)"),
    });
    const bridge = new THREE.LineSegments(bridgeGeo, bridgeMat);
    bridge.frustumCulled = false;
    scene.add(bridge);
    const rebuildBridge = () => {
      let bi = 0;
      for (let i = 0; i < BRIDGE_N && bi < BRIDGE_N; i++) {
        // pick pseudo-paired dots across universes (stable seeds)
        const ia = Math.floor(((i * 2654435761) % 100000) / 100000 * N_PER);
        const ib = Math.floor((((i + 7) * 40503) % 99991) / 99991 * N_PER);
        bridgePairA[bi] = ia;
        bridgePairB[bi] = ib;
        const a = 0.25 + 0.35 * ((i * 0.618) % 1);
        bridgeAlpha[bi * 2] = a; bridgeAlpha[bi * 2 + 1] = a;
        bi++;
      }
      updateBridge();
    };
    // P13-D5: bridge endpoints must track the LIVE sphere transform — the
    // visible universes breathe (uScale swing) and sway on the binary orbit
    // (group.position.x ±0.5). The old static build baked endpoints at film
    // scale (aPos*3.4+offset) while legacy spheres render at 0.62 effective
    // — the whole bridge floated in empty space, "lines not connected to the
    // circles" (user report). 90 lines rebuilt per frame is trivial.
    const updateBridge = () => {
      const A = universes[0].points.geometry.getAttribute("aPos0") as THREE.BufferAttribute;
      const B = universes[1].points.geometry.getAttribute("aPos0") as THREE.BufferAttribute;
      const sA = universes[0].uniforms.uScale.value as number;
      const sB = universes[1].uniforms.uScale.value as number;
      const xA = universes[0].group.position.x;
      const xB = universes[1].group.position.x;
      for (let bi = 0; bi < BRIDGE_N; bi++) {
        const ia = bridgePairA[bi], ib = bridgePairB[bi];
        const arrA = A.array as Float32Array, arrB = B.array as Float32Array;
        bridgePos[bi * 6] = arrA[ia * 3] * sA + xA;
        bridgePos[bi * 6 + 1] = arrA[ia * 3 + 1] * sA;
        bridgePos[bi * 6 + 2] = arrA[ia * 3 + 2] * sA;
        bridgePos[bi * 6 + 3] = arrB[ib * 3] * sB + xB;
        bridgePos[bi * 6 + 4] = arrB[ib * 3 + 1] * sB;
        bridgePos[bi * 6 + 5] = arrB[ib * 3 + 2] * sB;
      }
      (bridgeGeo.getAttribute("position") as THREE.BufferAttribute).needsUpdate = true;
    };
    rebuildBridge();

    // ── tick rings per universe — P13: OLD-LOOK DOTTED COMET RINGS ─────────
    // Ported from the original build's Rings.tsx: per-dot twinkle (seed),
    // one traveling comet arc sweeping each orbit, phase-reactive speed,
    // audio-reactive dot size, wake flare. Same 110-dot budget per ring.
    interface TickRing { pts: THREE.Points; mat: THREE.ShaderMaterial; speed: number; group: THREE.Group; key: "moonlight" | "zero_two"; }
    const tickRings: TickRing[] = [];
    const RING_VERT = `
      attribute float aSeed; attribute float aAng;
      uniform float uTime; uniform float uComet; uniform float uSize; uniform float uFlash; uniform float uMouth;
      varying float vTw; varying float vComet;
      void main() {
        vTw = 0.6 + 0.4 * sin(uTime * (1.4 + aSeed * 1.8) + aSeed * 6.28318);
        float dAng = aAng - uComet;
        dAng = mod(dAng + 3.14159265, 6.28318530) - 3.14159265;
        vComet = smoothstep(1.1, 0.0, abs(dAng));        // bright arc near comet head
        vec4 mv = modelViewMatrix * vec4(position, 1.0);
        gl_PointSize = uSize * (1.0 + uMouth * 0.7 + uFlash * 0.9 + vComet * 1.6 + vTw * 0.25) * (140.0 / max(0.1, -mv.z));
        gl_Position = projectionMatrix * mv;
      }`;
    const RING_FRAG = `
      uniform vec3 uColor; uniform float uOpacity; uniform float uFlash;
      varying float vTw; varying float vComet;
      void main() {
        vec2 uv = gl_PointCoord - 0.5;
        float d = length(uv);
        if (d > 0.5) discard;
        float glow = pow(smoothstep(0.5, 0.0, d), 2.0);
        float a = glow * uOpacity * (0.35 + vTw * 0.5 + vComet * 0.65 + uFlash * 0.8);
        gl_FragColor = vec4(uColor * (0.7 + vComet * 1.1 + uFlash), a);
      }`;
    const mkTickRing = (key: "moonlight" | "zero_two", r: number, tilt: [number, number, number], speed: number) => {
      const DOTS = 110;
      const rp = new Float32Array(DOTS * 3);
      const seeds = new Float32Array(DOTS);
      const angs = new Float32Array(DOTS);
      for (let i = 0; i < DOTS; i++) {
        const a = (i / DOTS) * Math.PI * 2;
        rp[i * 3] = Math.cos(a) * r; rp[i * 3 + 1] = 0; rp[i * 3 + 2] = Math.sin(a) * r * 0.86; // ellipse
        seeds[i] = Math.random(); angs[i] = a;
      }
      const geo = new THREE.BufferGeometry();
      geo.setAttribute("position", new THREE.BufferAttribute(rp, 3));
      geo.setAttribute("aSeed", new THREE.BufferAttribute(seeds, 1));
      geo.setAttribute("aAng", new THREE.BufferAttribute(angs, 1));
      const mat = new THREE.ShaderMaterial({
        vertexShader: RING_VERT, fragmentShader: RING_FRAG,
        transparent: true, depthWrite: false, blending: THREE.AdditiveBlending,
        uniforms: {
          uTime: { value: 0 }, uComet: { value: 0 }, uSize: { value: 0.16 },
          uFlash: { value: 0 }, uMouth: { value: 0 }, uOpacity: { value: 0.4 },
          uColor: { value: (key === "moonlight" ? MOONLIGHT : ZERO_TWO).clone() },
        },
      });
      const pts = new THREE.Points(geo, mat);
      pts.rotation.set(tilt[0], tilt[1], tilt[2]);
      const group = new THREE.Group();
      group.position.x = UNIVERSE_OFFSET[key];
      group.add(pts);
      scene.add(group);
      tickRings.push({ pts, mat, speed, group, key });
    };
    mkTickRing("moonlight", 7.4, [0.42, 0, 0.3], 0.16);
    mkTickRing("zero_two", 6.9, [-0.28, 0.25, -0.44], -0.24);
    mkTickRing("moonlight", 9.4, [0.2, -0.5, 0.15], 0.09);
    mkTickRing("zero_two", 8.8, [0.5, 0.1, 0.4], -0.14);

    // ── binary orbit state (the two galaxies circle the shared center) ──
    let binaryAngle = 0;

    // ── interactions (P7 preserved, both universes) ──────────────────────
    let drag: { x: number; y: number } | null = null;
    let zoom = 1;
    let zoomCur = 1; // P14-T5: eased zoom target (wheel + reset flow through this)
    let panX = 0; // P14-T4: shift+drag pan (eased target, reset by click-empty)
    let panY = 0; // (separate from camY — the tick eases camY back to its target)
    let dragMoved = false; // P14-T5: true once a drag exceeded a few px — the
    // trailing synthetic click after a drag must NOT count as click-empty.
    let spinVel = 0.4;
    let hovering = false;
    const mouse2 = new THREE.Vector2(999, 999);
    const raycaster = new THREE.Raycaster();
    const hoverPlane = new THREE.Plane(new THREE.Vector3(0, 0, 1), 0);
    const hitPoint = new THREE.Vector3();

    const onMove = (e: MouseEvent) => {
      const rect = renderer.domElement.getBoundingClientRect();
      mouse2.set(
        ((e.clientX - rect.left) / rect.width) * 2 - 1,
        -((e.clientY - rect.top) / rect.height) * 2 + 1,
      );
      raycaster.setFromCamera(mouse2, camera);
      hovering = raycaster.ray.intersectPlane(hoverPlane, hitPoint) !== null
        && Math.abs(hitPoint.x) < 9 && Math.abs(hitPoint.y) < 5;
    };
    const onDown = (e: MouseEvent) => { drag = { x: e.clientX, y: e.clientY }; dragMoved = false; };
    const onUp = () => { drag = null; };
    const onDrag = (e: MouseEvent) => {
      if (!drag) return;
      if (e.shiftKey) {
        // P14-T4: shift+drag = pan (clamped; eased into camera by the tick)
        panX = THREE.MathUtils.clamp(panX + (e.clientX - drag.x) * 0.012, -6, 6);
        panY = THREE.MathUtils.clamp(panY - (e.clientY - drag.y) * 0.012, -4, 4);
        drag = { x: e.clientX, y: e.clientY };
        dragMoved = true;
        return;
      }
      const dx = e.clientX - drag.x;
      spinVel = THREE.MathUtils.clamp(spinVel + dx * 0.02, -6, 6);
      drag = { x: e.clientX, y: e.clientY };
      if (Math.abs(dx) > 3) dragMoved = true;
    };
    const onWheel = (e: WheelEvent) => {
      zoom = THREE.MathUtils.clamp(zoom + e.deltaY * 0.0009, 0.55, 2.4);
      e.preventDefault();
    };
    let lastClick = 0;
    const onClick = () => {
      const now = performance.now();
      if (now - lastClick < 320) {
        const incoming = useHolo.getState().persona === "moonlight" ? "zero_two" : "moonlight";
        useHolo.getState().togglePersona();
        useHolo.setState({ warpCaption: incoming === "zero_two" ? "ENTERING ZERO TWO" : "ENTERING MOONLIGHT" });
        window.setTimeout(() => { if (useHolo.getState().graphView !== "WARP") useHolo.setState({ warpCaption: "" }); }, 1500);
        lastClick = 0; return;
      }
      lastClick = now;
      // P14-T5: click on empty space (outside the hover gate) = eased return
      // to core — reset the pan/zoom targets; the tick's eases do the motion.
      // A click that ends a drag (trailing synthetic click) is not a command.
      if (!hovering && !dragMoved) {
        panX = 0;
        panY = 0;
        zoom = 1;
        camY = 2.6; // camYTgt lerps from here next frames
        return;
      }
      dragMoved = false;
      // click ripple in whichever universe is nearest (x sign)
      const uni = universes.find((u) => u.key === (hitPoint.x >= 0 ? "zero_two" : "moonlight"));
      if (uni) {
        uni.uniforms.uRippleOrigin.value.set(
          (hitPoint.x - UNIVERSE_OFFSET[uni.key]) / UNIVERSE_SCALE,
          hitPoint.y / UNIVERSE_SCALE, 0,
        );
        uni.uniforms.uRipple.value = 0.001; // start (progresses in tick)
      }
      useHolo.setState((s) => ({ clickRipple: s.clickRipple + 1 }));
    };
    renderer.domElement.style.cursor = "grab";
    renderer.domElement.addEventListener("mousemove", onMove);
    renderer.domElement.addEventListener("mousedown", onDown);
    window.addEventListener("mouseup", onUp);
    renderer.domElement.addEventListener("mousemove", onDrag);
    renderer.domElement.addEventListener("wheel", onWheel, { passive: false });
    renderer.domElement.addEventListener("click", onClick);

    // ── P8d: GESTURE CONDUCTOR — same interaction rig as mouse ──────────
    // GestureBus events drive spin/zoom/spread/warp/return exactly like
    // drag/wheel do (unified camera rig, §3 contract).
    const unsubGesture = GestureBus.on((e) => {
      switch (e.type) {
        case "rotate":
          spinVel = THREE.MathUtils.clamp(spinVel + (e.dx ?? 0) * 26, -6, 6);
          break;
        case "zoom": {
          const z = (e.scale ?? 1) - 1;
          zoom = THREE.MathUtils.clamp(zoom + z * 0.5, 0.55, 2.4);
          break;
        }
        case "spread":
          zoom = THREE.MathUtils.clamp(zoom * (1 - ((e.scale ?? 1) - 1) * 0.35), 0.55, 2.4);
          break;
        case "warp": {
          // lateral swipe → switch the ACTIVE persona universe
          const next = useHolo.getState().persona === "moonlight" ? "zero_two" : "moonlight";
          useHolo.getState().togglePersona();
          useHolo.setState({ warpCaption: next === "zero_two" ? "ENTERING ZERO TWO" : "ENTERING MOONLIGHT" });
          window.setTimeout(() => { if (useHolo.getState().graphView !== "WARP") useHolo.setState({ warpCaption: "" }); }, 1500);
          useHolo.getState().pushActivity("system", `gesture warp → ${next}`);
          break;
        }
        case "return":
          // FIST → back to core: sphere shape + default zoom
          zoom = 1;
          useHolo.getState().setShapeLock(0);
          useHolo.getState().pushActivity("system", "gesture return → core");
          break;
        case "select":
          // PINCH tap → click ripple in the nearest universe
          onClick();
          break;
        case "global":
          // BOTH PALMS UP → GLOBAL (dispatch a G keypress-equivalent via store)
          useHolo.getState().setGraphView(useHolo.getState().graphView === "GLOBAL" ? "PERSONA" : "GLOBAL");
          break;
        default:
          break;
      }
    });

    // ── smooth state uniforms + morph state ─────────────────────────────
    const su = { ...STATE_UNIFORMS.IDLE };
    let lastWake = 0, lastShock = 0, lastVerify = 0, lastReject = 0;
    let flashT = 0, verifyT = 0, rejectT = 0;
    let globalFade = 0;
    // P13: init to the INVERSE of the store value so the first tick always runs
    // the look-swap block — that block (not the ctor) is the single source of
    // truth for palette + uLegacy + bridge/starfield/camera state.
    const legacyLookRef = { current: !useHolo.getState().legacyLook };

    let raf = 0;
    let camY = 2.6; // P13: eased camera Y — starts at v1 legacy vantage, film pulls it up
    let sfOpacity = 0.8; // P13: eased starfield opacity (legacy fades it out)
    let hidden = false;
    const onVis = () => { hidden = document.hidden; };
    document.addEventListener("visibilitychange", onVis);

    const MORPH_MS = 900;
    const activeShape = (life: string, base: ShapeIdx): ShapeIdx => {
      if (base !== 0) return base;
      // LifeState auto-bias when the user hasn't pinned a shape
      if (life === "THINKING") return 2;
      return base;
    };

    // P8e: pause — time freezes (all motion driven by this clock); still renders
    let pausedClock = 0;
    const tick = (nowMs: number) => {
      raf = requestAnimationFrame(tick);
      if (hidden) return;
      const st = useHolo.getState();
      const dt = Math.min(0.05, 1 / 60);
      if (st.paused) {
        pausedClock += dt * 0; // frozen
        // still render (labels/interactions live), but time doesn't advance
        renderer.render(scene, camera);
        return;
      }
      const t = nowMs / 1000;

      // state uniforms easing
      const tu = STATE_UNIFORMS[st.lifeState];
      const k = Math.min(1, dt * 4);
      su.breathRate += (tu.breathRate - su.breathRate) * k;
      su.flowIn += (tu.flowIn - su.flowIn) * k;
      su.flowOut += (tu.flowOut - su.flowOut) * k;
      su.turbulence += (tu.turbulence - su.turbulence) * k;
      su.dissolve += (tu.dissolve - su.dissolve) * k;
      su.contract += (tu.contract - su.contract) * k;
      su.dim += (tu.dim - su.dim) * k;

      // GLOBAL fade (P8a contract — graph takes the stage). P13-C: eased to
      // 0.62 — the spheres are the graph's roots now (mindgraph anchors MEMORY
      // to moonlight, machinery to zero two); fading them to ghosts orphaned
      // the graph. Keep them present as the substrate under the graph.
      const gv = st.graphView;
      const globalK = gv === "GLOBAL" ? 0.62 : gv === "WARP" ? 0.55 : 0;
      globalFade += (globalK - globalFade) * Math.min(1, dt * 3.2);

      // ── P8f: TIER — drawRange trims visible dots; TEXT hides the universes
      // entirely (the ascii hub-list view owns the stage then).
      // P13: LEGACY restores the v1 density via a STRIDED index (every ~5th
      // dot — uniform over the whole sphere, like v1's 2600 fib dots) instead
      // of a drawRange prefix, which would sample one dense fib cap.
      const tier = st.tier;
      for (const u of universes) {
        if (st.legacyLook) {
          // P13: indexed stride draw — setIndex reuses the shared attribute; drawRange
          // MUST be the index count (Infinity renders an undefined/garbage count).
          // V1 parity at FULL tier: on a real GPU v1 drew its WHOLE 2600-dot
          // lattice (the 600-dot headless reading was swiftshader auto-degrade
          // — an invisible ghost on screen). Tier still gates the visible count.
          u.points.geometry.setIndex(u.legacyIndex);
          u.points.geometry.setDrawRange(0, Math.min(u.legacyIndex.count, TIER_DOTS[tier] ?? u.legacyIndex.count));
        } else {
          const dotsVisible = TIER_DOTS[tier] ?? N_PER;
          u.points.geometry.setIndex(null);
          u.points.geometry.setDrawRange(0, dotsVisible);
        }
        u.points.visible = tier !== "TEXT";
      }
      for (const tr of tickRings) {
        tr.group.visible = tier !== "TEXT" && st.showRings;
        // shrink ring dot count via size trick: drawRange on the ring geometry
        const geo = tr.pts.geometry;
        const cnt = Math.floor((geo.getAttribute("position") as THREE.BufferAttribute).count * (TIER_RING_DOTS[tier] ?? 1));
        geo.setDrawRange(0, cnt);
      }
      // P13: LEGACY hides the bridge — its geometry is baked at film scale
      // (UNIVERSE_SCALE at build time), so it would float outside the shrunken
      // v1 spheres. Known deviation from true v1 (which had a small bridge).
      bridge.visible = !st.legacyLook && tier !== "TEXT" && tier !== "LOW" && st.showRings;

      // LifeState → shape auto-bias (only when the user hasn't pinned)
      const pinned = st.shapeLock !== null && st.shapeLock <= 3;
      for (const u of universes) {
        const target: ShapeIdx = pinned ? (st.shapeLock as ShapeIdx) : activeShape(st.lifeState, 0);
        if (u.morphK >= 1 && (u.weights.x + u.weights.y + u.weights.z + u.weights.w > 0) && target !== u.morphTo) {
          u.morphFrom.copy(u.weights);
          u.morphTo = target;
          u.morphK = 0;
        }
        if (u.morphK < 1) {
          u.morphK = Math.min(1, u.morphK + dt / (MORPH_MS / 1000));
          const ease = u.morphK * u.morphK * (3 - 2 * u.morphK);
          shapeWeightsMorph(u.morphFrom, u.morphTo, ease, u.weights);
        }
        u.uniforms.uShapeW.value.copy(u.weights);

        // state/emotion uniforms
        u.uniforms.uTime.value = t;
        // P13: per-persona life rhythm from the ORIGINAL build — Moonlight
        // breathes at 0.16Hz calm, Zero Two at 0.24Hz (PERSONA_RHYTHM). The
        // life-state rate multiplies it (thinking = faster breath).
        const rhythm = PERSONA_RHYTHM[u.key];
        u.uniforms.uBreathRate.value = su.breathRate * rhythm.motion;
        u.uniforms.uAudio.value = (mouthLive.v) * (u.key === st.persona ? 1 : 0.35);
        u.uniforms.uListen.value = su.flowIn;
        u.uniforms.uThink.value = su.turbulence * 1.2;
        u.uniforms.uSpeak.value = su.flowOut;
        u.uniforms.uSrs.value = st.emotion.seriousness;
        u.uniforms.uCur.value = st.emotion.curiosity * (u.key === "zero_two" ? 1.4 : 0.8);
        u.uniforms.uHumor.value = st.emotion.humor;
        // P11c: THE DREAM EMOTION — energy is the speed of her breathing,
        // warmth is the gold in her light (the color of comfort).
        u.uniforms.uEnergy.value = st.emotion.energy;
        u.uniforms.uWarmth.value = st.emotion.warmth;
        // THE DREAM - SLEEP dissolves into a resting constellation; WAKE gathers back
        const sleepT = st.lifeState === "SLEEPING" ? 1 : 0;
        u.uniforms.uSleep.value += (sleepT - u.uniforms.uSleep.value) * Math.min(1, dt * 1.6);
        u.uniforms.uCnf.value = st.emotion.confidence;
        u.uniforms.uDim.value = Math.min(1, su.dim * 0.85 + globalFade * 0.92);
        // P13: legacy keeps cores TINTED, not clipped-neutral — film density
        // (12k additive dots) saturates past 255,255,255 at galaxy centers
        // when opacity runs hot. Legacy dials it down; film owns the blowout.
        // P14-T5b: v1's twin-sphere opacity hierarchy was INVERTED — cnfBoost
        // halved only the ACTIVE sphere (0.45 rest) while the passive idled
        // at 0.648, so the persona you spoke to was the dimmest thing in the
        // room and the wake flash doubled it (+100% pump). Measured face-
        // saturation of the fat v1 dots sits between 0.648 (limb arcs only,
        // 0.13% frame whites) and 0.9 (solid white balls, 1.3%): active now
        // rests just under it (texture survives), passive drops below, and
        // the flash surges to the old 0.9 peak (+38%, no pump-flicker).
        u.uniforms.uOpacity.value = u.key === st.persona ? 0.62 : 0.48;
        // P13: LEGACY restores the v1 twin-sphere geometry — small dense
        // spheres (scale 0.62), not the film's sprawling galaxies.
        const legacyScale = st.legacyLook ? 0.62 / UNIVERSE_SCALE : 1;
        u.uniforms.uScale.value = (u.key === "moonlight" ? UNIVERSE_SCALE : UNIVERSE_SCALE * 0.74) * legacyScale * (1 - su.contract * 0.18);

        // click ripple progress
        if (u.uniforms.uRipple.value > 0) {
          u.uniforms.uRipple.value += dt * 1.6;
          if (u.uniforms.uRipple.value > 1) u.uniforms.uRipple.value = 0;
        }

        // hover repel (pointer → universe-local space)
        if (hovering) {
          const localX = (hitPoint.x - UNIVERSE_OFFSET[u.key]) / UNIVERSE_SCALE;
          u.uniforms.uPointer.value.set(localX, hitPoint.y / UNIVERSE_SCALE);
          u.uniforms.uHover.value = Math.max(0, 1 - Math.abs(hitPoint.x - UNIVERSE_OFFSET[u.key]) / 4.2);
        } else {
          u.uniforms.uHover.value *= 0.9;
        }

        // spin: drag inertia + base drift (zero_two spins faster, wilder)
        u.spin += spinVel * dt * (u.key === "zero_two" ? 1.35 : 1) + (u.key === "moonlight" ? 0.28 : -0.4) * dt;
        u.group.rotation.y = u.spin;
      }
      spinVel += (0.4 - spinVel) * Math.min(1, dt * 0.5);

      // binary orbit (gentle — never dizzy, §0.4)
      binaryAngle += dt * 0.05;
      universes[0].group.position.x = UNIVERSE_OFFSET.moonlight + Math.sin(binaryAngle) * 0.5;
      universes[1].group.position.x = UNIVERSE_OFFSET.zero_two + Math.sin(binaryAngle + Math.PI) * 0.5;
      updateBridge(); // P13-D5: bridge tracks the swaying, breathing spheres

      // wake flash / verify / reject on the ACTIVE persona's universe
      // THE DREAM - WAKE: flash + spin-up surge on her universe
      if (st.wakeFlash !== lastWake) {
        lastWake = st.wakeFlash; flashT = 0.45;
        const wu = universes.find((x) => x.key === st.persona)!;
        spinVel = wu.key === "zero_two" ? 2.6 : 1.8; // spin-up, decays to drift
      }
      if (flashT > 0) flashT -= dt;
      if (st.verifyPulse !== lastVerify) { lastVerify = st.verifyPulse; verifyT = 0.8; }
      if (verifyT > 0) verifyT -= dt;
      if (st.rejectLock !== lastReject) { lastVerify = 0; lastReject = st.rejectLock; rejectT = 1.2; }
      if (rejectT > 0) rejectT -= dt;
      {
        const u = universes.find((x) => x.key === st.persona)!;
        // P14-T5b (lighting fix): wake flash ADDS on top of rest — it must
        // never gate resting brightness. Rest 0.62 × boost 1.45 = 0.899 ≈
        // v1's 0.9 peak: the flash hits the old max without the v1
        // half-rest/half-flash pump. 1.3 cap guards downstream multiplies.
        const cnfBoost = flashT > 0 ? 1 + 0.45 * (flashT / 0.45) : 1;
        u.uniforms.uOpacity.value = Math.min(1.3, u.uniforms.uOpacity.value * cnfBoost);
        if (verifyT > 0) {
          u.uniforms.uPersona.value.lerp(new THREE.Color("#34D399"), Math.min(0.85, verifyT / 0.8));
        } else if (rejectT > 0) {
          u.uniforms.uPersona.value.lerp(new THREE.Color("#EF4444"), Math.min(0.9, rejectT / 1.2));
          u.uniforms.uScale.value *= 1 - 0.08 * (rejectT / 1.2);
        } else {
          // P13: LEGACY LOOK swaps the whole palette live (blue/red vs
          // film violet/pink) — cores follow the mode too.
          const armCol = st.legacyLook ? (st.persona === "zero_two" ? ZERO_TWO : MOONLIGHT)
            : (st.persona === "zero_two" ? FILM_COLORS.zero_two : FILM_COLORS.moonlight);
          const coreCol = st.legacyLook ? (u.key === "moonlight" ? CORE_COLORS.moonlight : CORE_COLORS.zero_two)
            : (u.key === "moonlight" ? FILM_CORES.moonlight : FILM_CORES.zero_two);
          u.uniforms.uPersona.value.lerp(armCol, Math.min(1, dt * 3));
          u.uniforms.uCore.value.lerp(coreCol, Math.min(1, dt * 3));
        }
      }
      // P13: non-active universe follows the look mode as well (both swap)
      if (legacyLookRef.current !== st.legacyLook) {
        legacyLookRef.current = st.legacyLook;
        for (const u of universes) {
          u.uniforms.uLegacy.value = st.legacyLook ? 1 : 0;
          const armCol = st.legacyLook ? UNIVERSE_COLORS[u.key] : FILM_COLORS[u.key];
          const coreCol = st.legacyLook ? CORE_COLORS[u.key] : FILM_CORES[u.key];
          u.uniforms.uPersona.value.copy(armCol);
          u.uniforms.uCore.value.copy(coreCol);
        }
        for (const tr of tickRings) {
          (tr.mat.uniforms.uColor.value as THREE.Color).copy(st.legacyLook ? UNIVERSE_COLORS[tr.key] : FILM_COLORS[tr.key]);
        }
        for (const cg of coreGlows) {
          const key = cg === coreGlows[0] ? "moonlight" : "zero_two";
          (cg.material as THREE.SpriteMaterial).color.copy(st.legacyLook ? CORE_COLORS[key] : FILM_CORES[key]);
        }
      }

      // tick rings: speed by LifeState + calm mode; fade with global
      // P13: comet arcs sweep, mouth envelope swells dots, wake flare.
      const ringMul = (st.calmMode ? 0.4 : 1) * (st.lifeState === "SPEAKING" ? 1.6 : st.lifeState === "THINKING" ? 1.3 : 1);
      for (const tr of tickRings) {
        tr.pts.rotation.y += tr.speed * ringMul * dt;
        const uu = tr.mat.uniforms;
        uu.uTime.value = t;
        uu.uComet.value = (uu.uComet.value as number + Math.abs(tr.speed) * ringMul * dt * 1.8) % (Math.PI * 2);
        uu.uMouth.value = tr.key === st.persona ? mouthLive.v * 0.8 : mouthLive.v * 0.3;
        uu.uFlash.value = Math.max(0, (uu.uFlash.value as number) - dt * 4) + (flashT > 0 ? dt * 14 : 0);
        uu.uOpacity.value = (1 - globalFade) * (0.34 + st.emotion.energy * 0.2);
        tr.group.visible = st.showRings;
      }

      // shared-memory bridge: gentle shimmer, fades in GLOBAL (graph has its own)
      bridgeMat.uniforms.uDim.value = globalFade;
      // P13: v1's rule verbatim — the bridge showed at FULL/MED tiers. The
      // headless "v1 has no bridge" reading was tier-LOW auto-degrade, an artifact.
      bridge.visible = st.showRings && tier !== "TEXT" && tier !== "LOW";

      // ── P8 v2: core glow sprites pulse with breath + speaking; halo biases
      // cluster hues in graph-ish shapes; starfield dims in GLOBAL.
      const glowPulse = 2.6 * (1 + st.mouth * 0.35) * (1 + 0.06 * Math.sin(t * 1.4 * su.breathRate));
      coreGlows[0].scale.setScalar(glowPulse);
      coreGlows[1].scale.setScalar(glowPulse);
      // P13: LEGACY LOOK keeps the old modest cores — the film's blown-out
      // white-hot hearts only exist when the look is OFF. The 0.42 additive
      // sprite stacked the 12k-dot centers past 255,255,255 (61% of the
      // frame read as "white wash" — exactly what the old look didn't have).
      const glowBase = st.legacyLook ? 0 : 0.42;
      const glowScale = st.legacyLook ? 0.62 : 1;
      coreGlows[0].scale.setScalar(glowPulse * glowScale);
      coreGlows[1].scale.setScalar(glowPulse * glowScale);
      (coreGlows[0].material as THREE.SpriteMaterial).opacity = glowBase * (1 - globalFade) * (1 - su.dim * 0.5) * (st.persona === "moonlight" ? 1.15 : 0.85);
      (coreGlows[1].material as THREE.SpriteMaterial).opacity = glowBase * (1 - globalFade) * (1 - su.dim * 0.5) * (st.persona === "zero_two" ? 1.15 : 0.85);
      for (const u of universes) {
        // constellation weight → show cluster hues; sphere/spiral keep the
        // clean persona gradient
        const haloMix = Math.min(1, u.weights.z * 1.1 + u.weights.w * 0.35);
        u.uniforms.uHalo.value += (haloMix - u.uniforms.uHalo.value) * Math.min(1, dt * 3);
      }
      // P13: LEGACY fades the film's starfield to near-zero — v1 had no
      // starfield (it landed with the P8v2 film commit) and its white pixels
      // were the last neutral wash in legacy renders.
      if (starfield) {
        const sfTarget = st.legacyLook ? 0.06 : 0.8;
        sfOpacity += (sfTarget - sfOpacity) * Math.min(1, dt * 2.5);
        (starfield.material as THREE.PointsMaterial).opacity = sfOpacity * (1 - globalFade) * (1 - su.dim * 0.4);
      }
      // core glows follow the binary orbit positions
      coreGlows[0].position.x = universes[0].group.position.x;
      coreGlows[1].position.x = universes[1].group.position.x;
      // P13-D: LEGACY hides the film's core-glow sprites — v1 had none, and at
      // legacy sphere scale (0.62) a 2.6+ unit additive sprite washes the whole
      // sphere into white light with no texture (user report).
      coreGlows[0].visible = !st.legacyLook;
      coreGlows[1].visible = !st.legacyLook;

      // camera: zoom + breathing + global pull-back (never dizzy)
      // P14-T5: zoom is eased (zoomCur lerps to the wheel target) so the
      // click-empty reset glides home instead of snapping.
      zoomCur += (zoom - zoomCur) * Math.min(1, dt * 3.5);
      const camZ = 17 * zoomCur * (1 + su.dim * 0.1) * (1 + globalFade * 0.5)
        + (st.speaking ? Math.sin(t * 0.9) * 0.25 : 0);
      // P13: LEGACY eases back to the v1 vantage (y=2.6 vs film's high y=0.55*camZ)
      const camYTgt = st.legacyLook ? 2.6 : camZ * 0.55;
      camY += (camYTgt - camY) * Math.min(1, dt * 2.5);
      // P14-T8 §19: idle drift — extremely slow orbit of the vantage
      // (full cycle ~3.5 min; ±0.9 x / ±0.35 y). Never dizzying. Speaking
      // breath (camZ ±0.25) rides on top via the camZ line above.
      // ?nodrift=1 pins the camera for pixel/anchor verifiers (test-only).
      const driftT = t * 0.03;
      const driftX = NO_DRIFT ? 0 : Math.sin(driftT) * 0.9;
      const driftY = NO_DRIFT ? 0 : Math.cos(driftT * 0.7) * 0.35;
      camera.position.set(panX + driftX, camY + panY + driftY, camZ);
      camera.lookAt(panX, panY, 0);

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
      window.removeEventListener("mouseup", onUp);
      unsubGesture();
      renderer.domElement.removeEventListener("mousemove", onMove);
      renderer.domElement.removeEventListener("mousemove", onDrag);
      renderer.domElement.removeEventListener("mousedown", onDown);
      renderer.domElement.removeEventListener("wheel", onWheel);
      renderer.domElement.removeEventListener("click", onClick);
      scene.traverse((o) => {
        const a = o as unknown as { geometry?: THREE.BufferGeometry; material?: THREE.Material };
        a.geometry?.dispose();
        a.material?.dispose();
      });
      glowTex.dispose();
      renderer.dispose();
      mount.removeChild(renderer.domElement);
    };
  }, [side]);

  return <div ref={mountRef} style={{ position: "absolute", inset: 0 }} />;
}