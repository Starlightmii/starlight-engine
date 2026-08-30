/**
 * HOLO SCENE (P7a + SHAPES) — the ICONIC CIRCULAR DOTTED SPHERE.
 *
 * NEW: the sphere MORPHS through many shapes — sphere → torus → double
 * helix → rounded cube → galaxy spiral → wave disc — each dot springing to
 * new homes with fluid lerp. Shape cycle: 7s dwell + 2.2s morph.
 *
 * GEOMETRY FIX: the radial waveform and rings now live OUTSIDE the sphere's
 * maximum breathing extent (sphere max ≈ 4.0; wave at 4.9; rings 6.6/7.7/8.8),
 * and ripples/shockwaves SPAWN outside the sphere — no more lines crossing
 * through it.
 *
 * Interactive: hover repel, click ripple, drag spin w/ inertia, wheel zoom,
 * dblclick persona swap. State-driven motion via STATE_UNIFORMS; verify
 * green pulse / reject red lock.
 *
 * PERF: single Points draw call, dpr cap 1.5, additive sprites, no
 * per-frame allocations beyond the tiny morph scratch (reused).
 */
import { useEffect, useRef } from "react";
import * as THREE from "three";
import { useHolo, STATE_UNIFORMS } from "./store";

const MOONLIGHT = new THREE.Color("#C4B5FD");
const ZERO_TWO = new THREE.Color("#F472B6");

// ── layout constants (spacing audit) ────────────────────────────────────────
// sphere base R=3.0; breath ×1.045 + speak swell ×1.27 + turbulence jitter
// → max visual extent ≈ 4.0. Everything else spawns OUTSIDE that:
const R = 3.0;
const WAVE_R = 4.9;          // waveform ring (inner edge — 0.9 clear of sphere)
const WAVE_AMP_MAX = 1.05;   // outer edge ≈ 5.95, inside ring 1 (6.6)
const RING_RADII = [6.6, 7.7, 8.8];
const RIPPLE_START = 4.15;   // ripples spawn outside the sphere
const CAM_Z = 17;

// ── deterministic hash ──────────────────────────────────────────────────────
const hash = (x: number) => {
  const s = Math.sin(x * 127.1 + 311.7) * 43758.5453;
  return s - Math.floor(s);
};

// ── SHAPES (unit-space homes; scaled by R at draw time) ────────────────────
type Vec3 = [number, number, number];
export const SHAPES: Array<{ name: string; fn: (i: number, n: number) => Vec3 }> = [
  {
    name: "sphere",
    fn: (i, n) => {
      const y = 1 - (i / (n - 1)) * 2;
      const rad = Math.sqrt(Math.max(0, 1 - y * y));
      const th = Math.PI * (3 - Math.sqrt(5)) * i;
      return [Math.cos(th) * rad, y, Math.sin(th) * rad];
    },
  },
  {
    name: "torus",
    fn: (i, n) => {
      const a = Math.PI * 2 * (i * 0.6180339887 % 1);      // main ring
      const b = Math.PI * 2 * (i * 0.7548776662 % 1);       // around the tube
      const R1 = 0.72, r = 0.3;
      return [(R1 + r * Math.cos(b)) * Math.cos(a), r * Math.sin(b), (R1 + r * Math.cos(b)) * Math.sin(a)];
    },
  },
  {
    name: "helix",
    fn: (i, n) => {
      // double helix + rungs — a strand of DNA
      const rung = i % 46 < 2; // ~every 23rd pair draws the rung dots
      const t = (i / n) * Math.PI * 4; // two turns
      const strand = i % 2;
      if (rung) {
        // connector dots across the two strands
        const tt = Math.floor((i / n) * 40) / 40 * Math.PI * 4;
        const k = hash(i);
        const xA = Math.cos(tt) * 0.5, zA = Math.sin(tt) * 0.5;
        const xB = Math.cos(tt + Math.PI) * 0.5, zB = Math.sin(tt + Math.PI) * 0.5;
        return [xA + (xB - xA) * k, (i / n - 0.5) * 2 * 1.15, zA + (zB - zA) * k];
      }
      const ang = t + strand * Math.PI;
      return [Math.cos(ang) * 0.52, (i / n - 0.5) * 2 * 1.15, Math.sin(ang) * 0.52];
    },
  },
  {
    name: "cube",
    fn: (i, n) => {
      // fibonacci direction projected onto the cube surface
      const y = 1 - (i / (n - 1)) * 2;
      const rad = Math.sqrt(Math.max(0, 1 - y * y));
      const th = Math.PI * (3 - Math.sqrt(5)) * i;
      let x = Math.cos(th) * rad, yy = y, z = Math.sin(th) * rad;
      const m = Math.max(Math.abs(x), Math.abs(yy), Math.abs(z));
      return [x / m, yy / m, z / m];
    },
  },
  {
    name: "galaxy",
    fn: (i, n) => {
      // 3-arm spiral + core bulge
      if (i < n * 0.16) {
        const u = i / (n * 0.16);
        const y2 = 1 - u * 2;
        const rr = Math.sqrt(Math.max(0, 1 - y2 * y2));
        const th2 = Math.PI * (3 - Math.sqrt(5)) * i;
        return [Math.cos(th2) * rr * 0.34, y2 * 0.3, Math.sin(th2) * rr * 0.34]; // bulge
      }
      const j = i - n * 0.16;
      const m = n * 0.84;
      const arm = j % 3;
      const r = 0.18 + (j / m) * 0.95;
      const a = (arm / 3) * Math.PI * 2 + r * 4.6 + hash(i * 3.1) * 0.22;
      const y3 = (hash(i * 7.7) - 0.5) * 0.16 * (1.2 - r);
      return [Math.cos(a) * r, y3, Math.sin(a) * r];
    },
  },
  {
    name: "wave",
    fn: (i, n) => {
      // flat disc with a radial ripple surface
      const r = Math.sqrt(i / n) * 1.15;
      const a = Math.PI * 2 * (i * 0.6180339887 % 1);
      const y4 = Math.sin(r * Math.PI * 3) * 0.22 * (0.3 + r);
      return [Math.cos(a) * r, y4, Math.sin(a) * r];
    },
  },
];

const SHAPE_DWELL = 7.0;
const SHAPE_MORPH = 2.2;

export function HoloScene({ side = "full" }: { side?: "full" | "left" | "right" }) {
  const mountRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const mount = mountRef.current;
    if (!mount) return;
    const W = () => mount.clientWidth || 640;
    const H = () => mount.clientHeight || 800;

    const renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true, powerPreference: "low-power" });
    renderer.setPixelRatio(Math.min(1.5, window.devicePixelRatio));
    renderer.setSize(W(), H());
    mount.appendChild(renderer.domElement);
    const scene = new THREE.Scene();
    const camera = new THREE.PerspectiveCamera(50, W() / H(), 0.1, 400);
    camera.position.set(0, 2.6, CAM_Z);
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
    const curColor = MOONLIGHT.clone();
    const targetColor = MOONLIGHT.clone();

    // ── the dot cloud (single Points draw call) ──
    const N = 900;
    const dots = new Float64Array(N * 3);   // live positions
    const vel = new Float64Array(N * 3);
    const seeds = new Float32Array(N);
    for (let i = 0; i < N; i++) seeds[i] = Math.random();

    // shape morph state
    let shapeIdx = 0;
    let nextIdx = 1 % SHAPES.length;
    let morphT = SHAPE_DWELL; // counts down dwell, then morph
    let homesA = new Float64Array(N * 3);
    let homesB = new Float64Array(N * 3);
    const computeHomes = (idx: number, out: Float64Array) => {
      const fn = SHAPES[idx].fn;
      for (let i = 0; i < N; i++) {
        const [x, y, z] = fn(i, N);
        out[i * 3] = x; out[i * 3 + 1] = y; out[i * 3 + 2] = z;
      }
    };
    computeHomes(shapeIdx, homesA);
    computeHomes(nextIdx, homesB);

    const pos = new Float32Array(N * 3);
    for (let i = 0; i < N; i++) {
      dots[i * 3] = homesA[i * 3] * R;
      dots[i * 3 + 1] = homesA[i * 3 + 1] * R;
      dots[i * 3 + 2] = homesA[i * 3 + 2] * R;
    }
    const sphereGeo = new THREE.BufferGeometry();
    const posAttr = new THREE.BufferAttribute(pos, 3);
    sphereGeo.setAttribute("position", posAttr);
    // P8: per-dot color attribute (emotion→color engine paints per-dot)
    const dotColors = new Float32Array(N * 3);
    const colorAttr = new THREE.BufferAttribute(dotColors, 3);
    sphereGeo.setAttribute("color", colorAttr);
    const sphereMat = new THREE.PointsMaterial({
      size: 0.14, map: glowTex, color: MOONLIGHT.clone(),
      vertexColors: true,
      transparent: true, opacity: 0.9, depthWrite: false, blending: THREE.AdditiveBlending,
      sizeAttenuation: true,
    });
    const sphere = new THREE.Points(sphereGeo, sphereMat);
    scene.add(sphere);

    // ── P8: DOT-CONNECTION WEB — dots link to near neighbors into a living
    // network (think constellation plexus). One LineSegments draw call;
    // positions updated per frame; connection density is a slider (0=off).
    const MAX_CONN = 2100; // pairs — slider trims the draw range
    const connPos = new Float32Array(MAX_CONN * 6);
    const connAlpha = new Float32Array(MAX_CONN * 2);
    const connGeo = new THREE.BufferGeometry();
    const connPosAttr = new THREE.BufferAttribute(connPos, 3);
    const connAlphaAttr = new THREE.BufferAttribute(connAlpha, 1);
    connGeo.setAttribute("position", connPosAttr);
    connGeo.setAttribute("aAlpha", connAlphaAttr);
    const connMat = new THREE.ShaderMaterial({
      transparent: true, depthWrite: false, blending: THREE.AdditiveBlending,
      uniforms: { uDim: { value: 1 }, uColor: { value: new THREE.Color("#C4B5FD") } },
      vertexShader: `
        attribute float aAlpha; varying float vA;
        void main() { vA = aAlpha; gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0); }`,
      fragmentShader: `
        varying float vA; uniform vec3 uColor; uniform float uDim;
        void main() { gl_FragColor = vec4(uColor, vA * 0.32 * (1.0 - uDim)); }`,
    });
    const connections = new THREE.LineSegments(connGeo, connMat);
    connections.frustumCulled = false;
    scene.add(connections);

    // ── P8: EMOTION→COLOR ENGINE ──────────────────────────────────────────
    // Each emotion axis owns a hue; the live vector mixes them. High axes
    // paint their dots brighter, breathing life into the surface.
    const EMOTION_HUES: Record<string, THREE.Color> = {
      energy: new THREE.Color("#FDE68A"),   // alert gold
      warmth: new THREE.Color("#F9A8D4"),   // warm pink
      humor: new THREE.Color("#86EFAC"),    // playful green
      confidence: new THREE.Color("#93C5FD"), // assured blue
      curiosity: new THREE.Color("#C4B5FD"),  // curious violet
      seriousness: new THREE.Color("#94A3B8"), // focused slate
    };
    const scratchColor = new THREE.Color();
    const scratch2 = new THREE.Color();

    // ── 3 tilted rings (outside the sphere + wave) ──
    const rings: Array<{ pts: THREE.Points; mat: THREE.PointsMaterial; y0: number; speed: number }> = [];
    const ringTilts: Array<[number, number, number]> = [[0.45, 0, 0.35], [-0.3, 0.2, -0.5], [0.2, -0.55, 0.15]];
    const ringSpeeds = [0.12, -0.08, 0.05];
    const ringDots = [100, 130, 160];
    RING_RADII.forEach((rr, ri) => {
      const rp = new Float32Array(ringDots[ri] * 3);
      for (let i = 0; i < ringDots[ri]; i++) {
        const a = (i / ringDots[ri]) * Math.PI * 2;
        rp[i * 3] = Math.cos(a) * rr; rp[i * 3 + 1] = 0; rp[i * 3 + 2] = Math.sin(a) * rr;
      }
      const geo = new THREE.BufferGeometry();
      geo.setAttribute("position", new THREE.BufferAttribute(rp, 3));
      const mat = new THREE.PointsMaterial({
        size: 0.1, map: glowTex, color: MOONLIGHT.clone(),
        transparent: true, opacity: 0.42, depthWrite: false, blending: THREE.AdditiveBlending,
      });
      const pts = new THREE.Points(geo, mat);
      const t = ringTilts[ri];
      pts.rotation.set(t[0], t[1], t[2]);
      scene.add(pts);
      rings.push({ pts, mat, y0: t[1], speed: ringSpeeds[ri] });
    });

    // ── radial waveform ring (OUTSIDE the sphere: 4.9 → ≤5.95) ──
    const WAVE_N = 72;
    const waveGeo = new THREE.BufferGeometry();
    const wavePos = new Float32Array(WAVE_N * 6);
    waveGeo.setAttribute("position", new THREE.BufferAttribute(wavePos, 3));
    const waveMat = new THREE.LineBasicMaterial({
      color: MOONLIGHT.clone(), transparent: true, opacity: 0.4, depthWrite: false, blending: THREE.AdditiveBlending,
    });
    const wave = new THREE.LineSegments(waveGeo, waveMat);
    wave.rotation.x = -Math.PI / 2;
    scene.add(wave);

    // ── ripple pool (mic + click) — ALL spawn at RIPPLE_START, outside ──
    const rippleGeoProto = (() => {
      const RPTS = 96;
      const p = new Float32Array(RPTS * 3);
      for (let i = 0; i < RPTS; i++) {
        const a = (i / RPTS) * Math.PI * 2;
        p[i * 3] = Math.cos(a); p[i * 3 + 1] = 0; p[i * 3 + 2] = Math.sin(a);
      }
      const g = new THREE.BufferGeometry();
      g.setAttribute("position", new THREE.BufferAttribute(p, 3));
      return g;
    })();
    interface Ripple { mesh: THREE.Line; t: number; active: boolean; mat: THREE.LineBasicMaterial; life: number; speed: number; }
    const spawnRipple = (pool: Ripple[], color: THREE.Color, life = 1.4, speed = 1): Ripple | null => {
      const free = pool.find((r) => !r.active);
      if (!free) return null;
      free.active = true; free.t = 0; free.mesh.visible = true; free.life = life; free.speed = speed;
      free.mat.color.copy(color);
      return free;
    };
    const mkRipple = (): Ripple => {
      const mat = new THREE.LineBasicMaterial({ color: MOONLIGHT.clone(), transparent: true, opacity: 0, depthWrite: false, blending: THREE.AdditiveBlending });
      const mesh = new THREE.LineLoop(rippleGeoProto, mat);
      mesh.rotation.x = -Math.PI / 2;
      mesh.visible = false;
      scene.add(mesh);
      return { mesh, t: 0, active: false, mat, life: 1.4, speed: 1 };
    };
    const micRipples: Ripple[] = Array.from({ length: 6 }, mkRipple);
    const clickRipples: Ripple[] = Array.from({ length: 4 }, mkRipple);
    const shockMat = new THREE.LineBasicMaterial({
      color: new THREE.Color("#EF4444"), transparent: true, opacity: 0, depthWrite: false, blending: THREE.AdditiveBlending,
    });
    const shock = new THREE.LineLoop(rippleGeoProto, shockMat);
    shock.rotation.x = -Math.PI / 2;
    shock.visible = false;
    scene.add(shock);
    let shockT = 0;

    // ── interaction ──
    let spinVel = 0.4;
    let zoom = 1;
    let drag: { x: number; y: number } | null = null;
    let mouse3 = new THREE.Vector3();
    let hovering = false;
    const raycaster = new THREE.Raycaster();
    const spherePlane = new THREE.Plane(new THREE.Vector3(0, 0, 1), 0);
    const onMove = (e: MouseEvent) => {
      const rect = renderer.domElement.getBoundingClientRect();
      const nx = ((e.clientX - rect.left) / rect.width) * 2 - 1;
      const ny = -((e.clientY - rect.top) / rect.height) * 2 + 1;
      raycaster.setFromCamera(new THREE.Vector2(nx, ny), camera);
      const hit = new THREE.Vector3();
      hovering = raycaster.ray.intersectPlane(spherePlane, hit) !== null
        && Math.hypot(hit.x, hit.y) < R * 1.55;
      if (hovering) mouse3.copy(hit);
    };
    const onDown = (e: MouseEvent) => { drag = { x: e.clientX, y: e.clientY }; };
    const onUp = () => { drag = null; };
    const onDrag = (e: MouseEvent) => {
      if (!drag) return;
      spinVel = THREE.MathUtils.clamp(spinVel + (e.clientX - drag.x) * 0.02, -6, 6);
      drag = { x: e.clientX, y: e.clientY };
    };
    const onWheel = (e: WheelEvent) => {
      zoom = THREE.MathUtils.clamp(zoom + e.deltaY * 0.0009, 0.55, 2.4);
      e.preventDefault();
    };
    let lastClick = 0;
    const onClick = () => {
      spawnRipple(clickRipples, curColor, 1.1, 1.5);
      useHolo.setState((s) => ({ clickRipple: s.clickRipple + 1 }));
      const now = performance.now();
      if (now - lastClick < 320) { useHolo.getState().togglePersona(); lastClick = 0; }
      else lastClick = now;
    };
    renderer.domElement.style.cursor = "grab";
    renderer.domElement.addEventListener("mousemove", onMove);
    renderer.domElement.addEventListener("mousedown", onDown);
    window.addEventListener("mouseup", onUp);
    renderer.domElement.addEventListener("mousemove", onDrag);
    renderer.domElement.addEventListener("wheel", onWheel, { passive: false });
    renderer.domElement.addEventListener("click", onClick);

    // ── smooth state uniforms ──
    const su = { ...STATE_UNIFORMS.IDLE };
    let lastWake = 0, lastShock = 0, lastVerify = 0, lastReject = 0;
    let flashT = 0, verifyT = 0, rejectT = 0;

    let raf = 0;
    let hidden = false;
    const onVis = () => { hidden = document.hidden; };
    document.addEventListener("visibilitychange", onVis);
    let sphereYaw = 0;
    let colorTick = 0; // P8: emotion recolor throttle (~10Hz)
    let connTick = 0;  // P8: connection web rebuild throttle (~6Hz)
    let globalFade = 0; // P8a: sphere-scene fade during GLOBAL view
    // P8: preallocated spatial-hash scratch for the connection web
    let cellCounts: Int32Array | null = null;
    let cellItems: Int32Array | null = null;
    let cellStart: Int32Array | null = null;
    let cellFill: Int32Array | null = null;
    let cellFillPos: Int32Array | null = null;

    const tick = (nowMs: number) => {
      raf = requestAnimationFrame(tick);
      if (hidden) return;
      const t = nowMs / 1000;
      const dt = Math.min(0.05, 1 / 60);
      const st = useHolo.getState();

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

      // ── SHAPE MORPH TIMELINE (respect shapeLock + calmMode) ──
      const st0 = st;
      let mixK = 0; // 0 = homesA, 1 = homesB
      if (st0.shapeLock !== null) {
        // locked shape: force homesA to the locked shape, no morph
        if (shapeIdx !== st0.shapeLock || nextIdx !== st0.shapeLock) {
          shapeIdx = st0.shapeLock;
          nextIdx = st0.shapeLock;
          computeHomes(shapeIdx, homesA);
          computeHomes(nextIdx, homesB);
          mixK = 0;
        }
        morphT = 1; // hold
      } else {
        const dwell = st0.calmMode ? SHAPE_DWELL * 2 : SHAPE_DWELL;
        morphT -= dt;
        if (morphT <= 0) {
          const prog = -morphT / SHAPE_MORPH;
          if (prog >= 1) {
            shapeIdx = nextIdx;
            nextIdx = (nextIdx + 1) % SHAPES.length;
            computeHomes(nextIdx, homesB);
            morphT = dwell;
            mixK = 0;
          } else {
            mixK = prog * prog * (3 - 2 * prog);
          }
        }
      }

      // persona color + emotion hue (colorIntensity slider blends)
      targetColor.set(st.persona === "zero_two" ? ZERO_TWO : MOONLIGHT);
      const warm = st.emotion.warmth * 0.5 + st.emotion.energy * 0.3;
      targetColor.lerp(new THREE.Color("#F9A8D4"), warm * 0.22 * st.colorIntensity);
      curColor.lerp(targetColor, Math.min(1, dt * 2.5));
      sphereMat.color.copy(curColor);
      waveMat.color.copy(curColor);
      for (const r of rings) r.mat.color.copy(curColor);
      connMat.uniforms.uColor.value.copy(curColor);

      // spin inertia (calm mode slows the drift)
      const spinBase = st.calmMode ? 0.12 : 0.4;
      spinVel += (spinBase - spinVel) * Math.min(1, dt * 0.5);
      sphereYaw += spinVel * dt;

      // ── per-dot physics: morph home + breath + state flow + hover repel ──
      const breath = 1 + 0.045 * Math.sin(t * 1.4 * su.breathRate);
      const swell = 1 + st.mouth * 0.15 + su.flowOut * 0.12;
      const squeeze = 1 - su.contract * 0.2;
      const baseR = R * breath * swell * squeeze * (1 - su.dim * 0.12);
      const flowDir = su.flowOut - su.flowIn;
      const focusX = hovering ? mouse3.x : 0, focusY = hovering ? mouse3.y : 0;
      const REPEL_R = 1.7;
      for (let i = 0; i < N; i++) {
        const i3 = i * 3;
        const hx = homesA[i3] + (homesB[i3] - homesA[i3]) * mixK;
        const hy = homesA[i3 + 1] + (homesB[i3 + 1] - homesA[i3 + 1]) * mixK;
        const hz = homesA[i3 + 2] + (homesB[i3 + 2] - homesA[i3 + 2]) * mixK;
        const vlen = Math.max(0.001, Math.hypot(hx, hy, hz));
        const homeR = baseR + Math.sin(t * 2 * su.breathRate + seeds[i] * 6.28) * 0.06;
        // scale the unit home to the live radius (keeps the SHAPE silhouette)
        const s = homeR / vlen;
        const tx = hx * s, ty = hy * s, tz = hz * s;
        // radial state flow
        if (Math.abs(flowDir) > 0.01) {
          const f = flowDir * 3.2 * dt;
          vel[i3] += (hx / vlen) * f; vel[i3 + 1] += (hy / vlen) * f; vel[i3 + 2] += (hz / vlen) * f;
        }
        // turbulence jitter
        if (su.turbulence > 0.02) {
          const j = su.turbulence * 1.6 * dt;
          vel[i3] += Math.sin(seeds[i] * 40 + t * 3) * 0.5 * j * (1 + seeds[i]);
          vel[i3 + 1] += Math.cos(seeds[i] * 55 + t * 2.6) * 0.5 * j;
          vel[i3 + 2] += Math.sin(seeds[i] * 70 + t * 2.2) * 0.5 * j;
        }
        // hover repel (in the camera-facing plane)
        if (hovering) {
          const dx = dots[i3] - focusX, dy = dots[i3 + 1] - focusY, dz = dots[i3 + 2] * 0.3;
          const dist2 = dx * dx + dy * dy + dz * dz;
          if (dist2 < REPEL_R * REPEL_R) {
            const dist = Math.sqrt(dist2) || 0.001;
            const force = (1 - dist / REPEL_R) * 14 * dt;
            vel[i3] += (dx / dist) * force; vel[i3 + 1] += (dy / dist) * force; vel[i3 + 2] += (dz / dist) * force * 0.3;
          }
        }
        // spring home + damping + integrate
        vel[i3] += (tx - dots[i3]) * 8 * dt;
        vel[i3 + 1] += (ty - dots[i3 + 1]) * 8 * dt;
        vel[i3 + 2] += (tz - dots[i3 + 2]) * 8 * dt;
        const damp = Math.exp(-dt * 5);
        vel[i3] *= damp; vel[i3 + 1] *= damp; vel[i3 + 2] *= damp;
        dots[i3] += vel[i3] * dt; dots[i3 + 1] += vel[i3 + 1] * dt; dots[i3 + 2] += vel[i3 + 2] * dt;
        pos[i3] = dots[i3]; pos[i3 + 1] = dots[i3 + 1]; pos[i3 + 2] = dots[i3 + 2];
      }
      posAttr.needsUpdate = true;
      sphere.rotation.y = sphereYaw;

      // ── P8: EMOTION→COLOR ENGINE — paint each dot by its dominant emotion
      // region (seed-banded, smoothly mixed with the persona base color).
      // Runs at ~10Hz (cheap), not per frame.
      colorTick += dt;
      if (colorTick > 0.1) {
        colorTick = 0;
        const ci = st.colorIntensity;
        const e = st.emotion;
        // weighted emotion mix → one blend color per axis band
        const axes = Object.keys(EMOTION_HUES);
        for (let i = 0; i < N; i++) {
          // each dot owns an emotion axis (stable, from its seed)
          const ax = axes[Math.floor(seeds[i] * axes.length) % axes.length];
          const strength = (e[ax as keyof typeof e] ?? 0.3) * ci;
          scratchColor.copy(curColor);
          if (strength > 0.05) {
            scratch2.copy(EMOTION_HUES[ax]);
            scratchColor.lerp(scratch2, Math.min(0.85, strength * 0.9));
          }
          dotColors[i * 3] = scratchColor.r;
          dotColors[i * 3 + 1] = scratchColor.g;
          dotColors[i * 3 + 2] = scratchColor.b;
        }
        colorAttr.needsUpdate = true;
      }

      // ── P8: DOT-CONNECTION WEB — scan near neighbors @~6Hz, rebuild line
      // segments between them; density slider sets how many pairs draw.
      // The spatial hash is PREALLOCATED (cells array reused; no per-scan
      // Map churn — heap stays flat).
      connTick += dt;
      if (connTick > 0.16) {
        connTick = 0;
        const density = st.connDensity;
        const budget = Math.floor(MAX_CONN * density);
        if (budget > 0) {
          const CELL = 1.05;
          // grid bounds: dot cloud spans ~±6.5 → ±7 cells at CELL=1.05
          const GX = 14, GY = 14, GZ = 14;
          if (!cellCounts) cellCounts = new Int32Array(GX * GY * GZ);
          if (!cellItems) cellItems = new Int32Array(N);
          if (!cellStart) cellStart = new Int32Array(GX * GY * GZ + 1);
          cellCounts.fill(0);
          const off = (CELL * GX) / 2;
          const gkey = (x: number, y: number, z: number) => {
            const gx = Math.min(GX - 1, Math.max(0, Math.floor((x + off) / CELL)));
            const gy = Math.min(GY - 1, Math.max(0, Math.floor((y + off) / CELL)));
            const gz = Math.min(GZ - 1, Math.max(0, Math.floor((z + off) / CELL)));
            return (gx * GY + gy) * GZ + gz;
          };
          for (let i = 0; i < N; i++) {
            cellItems[i] = gkey(dots[i * 3], dots[i * 3 + 1], dots[i * 3 + 2]);
            cellCounts[cellItems[i]]++;
          }
          // prefix-sum starts
          let acc = 0;
          for (let c = 0; c < cellCounts.length; c++) {
            cellStart[c] = acc;
            acc += cellCounts[c];
          }
          cellStart[cellCounts.length] = acc;
          // fill: reuse a scratch list per cell via counting sort
          if (!cellFill) cellFill = new Int32Array(N);
          if (!cellFillPos) cellFillPos = new Int32Array(cellCounts.length);
          cellFillPos.fill(0);
          for (let i = 0; i < N; i++) {
            const c = cellItems[i];
            cellFill[cellStart[c] + cellFillPos[c]++] = i;
          }
          // link pairs within each cell
          let ci2 = 0;
          const maxD2 = CELL * CELL * 1.44;
          for (let c = 0; c < cellCounts.length && ci2 < budget; c++) {
            const s0 = cellStart[c], e0 = cellStart[c] + cellCounts[c];
            const cnt = e0 - s0;
            if (cnt < 2) continue;
            for (let a = s0; a < e0 && ci2 < budget; a++) {
              for (let b = a + 1; b < e0 && ci2 < budget; b++) {
                const iA = cellFill[a] * 3, iB = cellFill[b] * 3;
                const dx = dots[iA] - dots[iB], dy = dots[iA + 1] - dots[iB + 1], dz = dots[iA + 2] - dots[iB + 2];
                const d2 = dx * dx + dy * dy + dz * dz;
                if (d2 > maxD2) continue;
                const alpha = Math.max(0, 1 - d2 / maxD2) * (0.35 + 0.65 * (0.5 + 0.5 * Math.sin(t * 0.7 + seeds[cellFill[a]] * 6.28)));
                connPos[ci2 * 6] = dots[iA]; connPos[ci2 * 6 + 1] = dots[iA + 1]; connPos[ci2 * 6 + 2] = dots[iA + 2];
                connPos[ci2 * 6 + 3] = dots[iB]; connPos[ci2 * 6 + 4] = dots[iB + 1]; connPos[ci2 * 6 + 5] = dots[iB + 2];
                connAlpha[ci2 * 2] = alpha; connAlpha[ci2 * 2 + 1] = alpha;
                ci2++;
              }
            }
          }
          connGeo.setDrawRange(0, ci2 * 2);
        } else {
          connGeo.setDrawRange(0, 0);
        }
        connPosAttr.needsUpdate = true;
        connAlphaAttr.needsUpdate = true;
      }
      connMat.uniforms.uDim.value = su.dim * 0.55; // web dims with state, stays visible

      // option toggles: rings / wave visibility
      for (const r of rings) r.pts.visible = st.showRings;
      wave.visible = st.showWave;

      // wake flash / verify / reject
      if (st.wakeFlash !== lastWake) { lastWake = st.wakeFlash; flashT = 0.45; }
      if (flashT > 0) {
        flashT -= dt;
        const kk = Math.max(0, flashT / 0.45);
        sphereMat.opacity = 0.9 + 0.1 * kk;
        sphere.scale.setScalar(1 + 0.1 * kk);
      } else { sphereMat.opacity = 0.9 * (1 - su.dim * 0.5); sphere.scale.setScalar(1); }
      if (st.verifyPulse !== lastVerify) { lastVerify = st.verifyPulse; verifyT = 0.8; }
      if (verifyT > 0) {
        verifyT -= dt;
        sphereMat.color.copy(curColor).lerp(new THREE.Color("#34D399"), Math.max(0, verifyT / 0.8) * 0.85);
      }
      if (st.rejectLock !== lastReject) { lastReject = st.rejectLock; rejectT = 1.2; }
      if (rejectT > 0) {
        rejectT -= dt;
        const kk = Math.max(0, rejectT / 1.2);
        sphereMat.color.copy(curColor).lerp(new THREE.Color("#EF4444"), kk * 0.9);
        sphere.scale.setScalar(1 - 0.08 * kk);
      }

      // rings orbit (hidden when showRings off; slower in calm mode)
      const ringMul = st.calmMode ? 0.4 : 1;
      for (const r of rings) {
        r.pts.rotation.y = r.y0 + t * r.speed * (0.6 + st.emotion.energy * 0.8) * ringMul;
        r.mat.opacity = 0.34 + st.emotion.energy * 0.22 - su.dim * 0.2;
      }

      // radial waveform (mouth envelope) — ring at 4.9, outside the sphere
      for (let i = 0; i < WAVE_N; i++) {
        const a = (i / WAVE_N) * Math.PI * 2;
        const amp = st.mouth * (0.35 + 0.65 * Math.abs(Math.sin(a * 3 + t * 9))) * WAVE_AMP_MAX;
        wavePos[i * 6] = Math.cos(a) * WAVE_R; wavePos[i * 6 + 1] = 0; wavePos[i * 6 + 2] = Math.sin(a) * WAVE_R;
        wavePos[i * 6 + 3] = Math.cos(a) * (WAVE_R + amp); wavePos[i * 6 + 4] = 0; wavePos[i * 6 + 5] = Math.sin(a) * (WAVE_R + amp);
      }
      (waveGeo.getAttribute("position") as THREE.BufferAttribute).needsUpdate = true;
      waveMat.opacity = (0.14 + st.mouth * 0.5) * (1 - su.dim * 0.6);

      // mic ripples (spawn OUTSIDE the sphere at 4.15)
      if (st.wake.rms > 0.14 && !st.speaking) spawnRipple(micRipples, curColor.clone().lerp(ZERO_TWO, 0.4));
      for (const r of [...micRipples, ...clickRipples]) {
        if (!r.active) continue;
        r.t += dt * r.speed;
        const kk = r.t / r.life;
        if (kk >= 1) { r.active = false; r.mesh.visible = false; r.mat.opacity = 0; continue; }
        r.mesh.scale.setScalar(RIPPLE_START + kk * 6.5);
        r.mat.opacity = 0.45 * (1 - kk);
      }

      // shockwave on interrupt (spawns outside too)
      if (st.shockwave !== lastShock) { lastShock = st.shockwave; shockT = 0; shock.visible = true; }
      if (shock.visible) {
        shockT += dt;
        const kk = shockT / 0.9;
        if (kk >= 1) { shock.visible = false; shockMat.opacity = 0; }
        else { shock.scale.setScalar(RIPPLE_START + kk * 8.5); shockMat.opacity = 0.85 * (1 - kk); }
      }

      // ── P8a: fade OUT during GLOBAL — the graph is the star then.
      // Global opacity ramps toward 0 as graphView leaves PERSONA.
      const gv = st.graphView;
      const globalK = gv === "GLOBAL" ? 1 : gv === "WARP" ? 0.55 : 0;
      globalFade += (globalK - globalFade) * Math.min(1, dt * 3.2);
      const fadeOut = 1 - globalFade;
      sphereMat.opacity = fadeOut * (flashT > 0 ? 1.0 : 0.9) * (1 - su.dim * 0.5);
      connMat.uniforms.uDim.value = Math.min(1, su.dim * 0.55 + globalFade);
      for (const r of rings) r.mat.opacity = fadeOut * (0.34 + st.emotion.energy * 0.22 - su.dim * 0.2);
      waveMat.opacity = fadeOut * (0.14 + st.mouth * 0.5) * (1 - su.dim * 0.6);
      for (const rp of [...micRipples, ...clickRipples]) if (rp.active) rp.mat.opacity *= 0.96; // fade faster
      sphere.scale.setScalar(fadeOut > 0.5 ? 1 : 1 - (0.5 - fadeOut) * 0.2);

      // camera
      const camZ = CAM_Z * zoom * (1 + su.dim * 0.15) * (1 + globalFade * 0.35);
      camera.position.set(0, 2.6 * zoom, camZ);
      camera.lookAt(0, 0, 0);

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
