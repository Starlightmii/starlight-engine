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
import { useHolo, STATE_UNIFORMS } from "./store";
import {
  buildShapeTargets, makeUniverseUniforms, shapeWeightsMorph,
  GALAXY_VERT, GALAXY_FRAG, UNIVERSE_COLORS, type ShapeIdx,
} from "./universe";
import { buildLoreCatalog, layoutConstellation, loreWeight } from "./lore";
import { GestureBus } from "./gesture";

const MOONLIGHT = UNIVERSE_COLORS.moonlight;
const ZERO_TWO = UNIVERSE_COLORS.zero_two;

// layout: binary star — moonlight orbits -3.2 on x, zero two +3.2
const UNIVERSE_OFFSET = { moonlight: -3.2, zero_two: 3.2 } as const;
const UNIVERSE_SCALE = 0.62;
const N_PER = 2600; // per universe (tier draw-range scales the visible count)

// P8f tier budgets — visible dots per universe (drawRange; buffers stay
// allocated, we just render fewer). Edges/rings scale similarly.
const TIER_DOTS: Record<string, number> = { FULL: N_PER, MED: 1500, LOW: 600, TEXT: 0 };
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
    const W = () => mount.clientWidth || 640;
    const H = () => mount.clientHeight || 800;

    const renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true, powerPreference: "low-power" });
    renderer.setPixelRatio(Math.min(1.5, window.devicePixelRatio));
    renderer.setSize(W(), H());
    mount.appendChild(renderer.domElement);
    const scene = new THREE.Scene();
    const camera = new THREE.PerspectiveCamera(50, W() / H(), 0.1, 400);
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
    }
    const universes: Universe[] = [];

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
      for (let i = 0; i < N_PER; i++) {
        phase[i] = Math.random();
        size[i] = 2.2 + Math.random() * 2.6;
        const ck = CLUSTER_KEYS[Math.floor(seeds[i] * CLUSTER_KEYS.length) % CLUSTER_KEYS.length];
        cluster[i] = CLUSTER_KEYS.indexOf(ck);
        const c = CLUSTER_HUES[ck];
        color[i * 3] = c.r; color[i * 3 + 1] = c.g; color[i * 3 + 2] = c.b;
      }
      geo.setAttribute("aPhase", new THREE.BufferAttribute(phase, 1));
      geo.setAttribute("aSize", new THREE.BufferAttribute(size, 1));
      geo.setAttribute("aCluster", new THREE.BufferAttribute(cluster, 1));
      geo.setAttribute("aColor", new THREE.BufferAttribute(color, 3));
      // never cull (morph moves dots far from the origin bbox)
      geo.boundingSphere = new THREE.Sphere(new THREE.Vector3(), 50);

      const uniforms = makeUniverseUniforms(key === "moonlight" ? MOONLIGHT : ZERO_TWO);
      const mat = new THREE.ShaderMaterial({
        vertexShader: GALAXY_VERT, fragmentShader: GALAXY_FRAG,
        transparent: true, depthWrite: false, blending: THREE.AdditiveBlending,
        uniforms: uniforms as unknown as Record<string, THREE.IUniform>,
      });
      const points = new THREE.Points(geo, mat);
      points.frustumCulled = false;
      const group = new THREE.Group();
      group.position.x = UNIVERSE_OFFSET[key];
      group.add(points);
      scene.add(group);

      universes.push({
        key, points, mat, uniforms, seeds,
        weights: new THREE.Vector4(1, 0, 0, 0),
        morphFrom: new THREE.Vector4(1, 0, 0, 0),
        morphTo: 0, morphK: 1,
        spin: key === "moonlight" ? 0.4 : -0.55,
        group,
      });
    };
    buildUniverse("moonlight");
    buildUniverse("zero_two");

    // ── shared-memory edge bundle (joins the two universes) ─────────────
    const BRIDGE_N = 90;
    const bridgeGeo = new THREE.BufferGeometry();
    const bridgePos = new Float32Array(BRIDGE_N * 6);
    const bridgeAlpha = new Float32Array(BRIDGE_N * 2);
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
        const A = universes[0].points.geometry.getAttribute("aPos0") as THREE.BufferAttribute;
        const B = universes[1].points.geometry.getAttribute("aPos0") as THREE.BufferAttribute;
        const ax = (A.array as Float32Array)[ia * 3] * UNIVERSE_SCALE + UNIVERSE_OFFSET.moonlight;
        const ay = (A.array as Float32Array)[ia * 3 + 1] * UNIVERSE_SCALE;
        const az = (A.array as Float32Array)[ia * 3 + 2] * UNIVERSE_SCALE;
        const bx = (B.array as Float32Array)[ib * 3] * UNIVERSE_SCALE + UNIVERSE_OFFSET.zero_two;
        const by = (B.array as Float32Array)[ib * 3 + 1] * UNIVERSE_SCALE;
        const bz = (B.array as Float32Array)[ib * 3 + 2] * UNIVERSE_SCALE;
        bridgePos[bi * 6] = ax; bridgePos[bi * 6 + 1] = ay; bridgePos[bi * 6 + 2] = az;
        bridgePos[bi * 6 + 3] = bx; bridgePos[bi * 6 + 4] = by; bridgePos[bi * 6 + 5] = bz;
        const a = 0.25 + 0.35 * ((i * 0.618) % 1);
        bridgeAlpha[bi * 2] = a; bridgeAlpha[bi * 2 + 1] = a;
        bi++;
      }
      (bridgeGeo.getAttribute("position") as THREE.BufferAttribute).needsUpdate = true;
      (bridgeGeo.getAttribute("aAlpha") as THREE.BufferAttribute).needsUpdate = true;
    };
    rebuildBridge();

    // ── tick rings per universe (video-style orbital ellipse) ──────────
    interface TickRing { pts: THREE.Points; mat: THREE.PointsMaterial; speed: number; group: THREE.Group; }
    const tickRings: TickRing[] = [];
    const mkTickRing = (key: "moonlight" | "zero_two", r: number, tilt: [number, number, number], speed: number) => {
      const DOTS = 110;
      const rp = new Float32Array(DOTS * 3);
      for (let i = 0; i < DOTS; i++) {
        const a = (i / DOTS) * Math.PI * 2;
        rp[i * 3] = Math.cos(a) * r; rp[i * 3 + 1] = 0; rp[i * 3 + 2] = Math.sin(a) * r * 0.86; // ellipse
      }
      const geo = new THREE.BufferGeometry();
      geo.setAttribute("position", new THREE.BufferAttribute(rp, 3));
      const mat = new THREE.PointsMaterial({
        size: 0.1, map: glowTex, color: (key === "moonlight" ? MOONLIGHT : ZERO_TWO).clone(),
        transparent: true, opacity: 0.4, depthWrite: false, blending: THREE.AdditiveBlending,
      });
      const pts = new THREE.Points(geo, mat);
      pts.rotation.set(tilt[0], tilt[1], tilt[2]);
      const group = new THREE.Group();
      group.position.x = UNIVERSE_OFFSET[key];
      group.add(pts);
      scene.add(group);
      tickRings.push({ pts, mat, speed, group });
    };
    mkTickRing("moonlight", 3.0, [0.42, 0, 0.3], 0.16);
    mkTickRing("zero_two", 2.8, [-0.28, 0.25, -0.44], -0.24);
    mkTickRing("moonlight", 3.8, [0.2, -0.5, 0.15], 0.09);
    mkTickRing("zero_two", 3.6, [0.5, 0.1, 0.4], -0.14);

    // ── binary orbit state (the two galaxies circle the shared center) ──
    let binaryAngle = 0;

    // ── interactions (P7 preserved, both universes) ──────────────────────
    let drag: { x: number; y: number } | null = null;
    let zoom = 1;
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
      const now = performance.now();
      if (now - lastClick < 320) { useHolo.getState().togglePersona(); lastClick = 0; return; }
      lastClick = now;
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

    let raf = 0;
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

      // GLOBAL fade (P8a contract — graph takes the stage)
      const gv = st.graphView;
      const globalK = gv === "GLOBAL" ? 1 : gv === "WARP" ? 0.55 : 0;
      globalFade += (globalK - globalFade) * Math.min(1, dt * 3.2);

      // ── P8f: TIER — drawRange trims visible dots; TEXT hides the universes
      // entirely (the ascii hub-list view owns the stage then).
      const tier = st.tier;
      const dotsVisible = TIER_DOTS[tier] ?? N_PER;
      for (const u of universes) {
        u.points.geometry.setDrawRange(0, dotsVisible);
        u.points.visible = tier !== "TEXT";
      }
      for (const tr of tickRings) {
        tr.group.visible = tier !== "TEXT" && st.showRings;
        // shrink ring dot count via size trick: drawRange on the ring geometry
        const geo = tr.pts.geometry;
        const cnt = Math.floor((geo.getAttribute("position") as THREE.BufferAttribute).count * (TIER_RING_DOTS[tier] ?? 1));
        geo.setDrawRange(0, cnt);
      }
      bridge.visible = tier !== "TEXT" && tier !== "LOW" && st.showRings;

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
        u.uniforms.uBreathRate.value = su.breathRate * (u.key === "zero_two" ? 1.25 : 1);
        u.uniforms.uAudio.value = st.mouth * (u.key === st.persona ? 1 : 0.35);
        u.uniforms.uListen.value = su.flowIn;
        u.uniforms.uThink.value = su.turbulence * 1.2;
        u.uniforms.uSpeak.value = su.flowOut;
        u.uniforms.uSrs.value = st.emotion.seriousness;
        u.uniforms.uCur.value = st.emotion.curiosity * (u.key === "zero_two" ? 1.4 : 0.8);
        u.uniforms.uHumor.value = st.emotion.humor;
        u.uniforms.uCnf.value = st.emotion.confidence;
        u.uniforms.uDim.value = Math.min(1, su.dim * 0.85 + globalFade * 0.92);
        u.uniforms.uOpacity.value = 0.9 * (u.key === st.persona ? 1 : 0.72);
        u.uniforms.uScale.value = UNIVERSE_SCALE * (1 - su.contract * 0.18);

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

      // wake flash / verify / reject on the ACTIVE persona's universe
      if (st.wakeFlash !== lastWake) { lastWake = st.wakeFlash; flashT = 0.45; }
      if (flashT > 0) flashT -= dt;
      if (st.verifyPulse !== lastVerify) { lastVerify = st.verifyPulse; verifyT = 0.8; }
      if (verifyT > 0) verifyT -= dt;
      if (st.rejectLock !== lastReject) { lastVerify = 0; lastReject = st.rejectLock; rejectT = 1.2; }
      if (rejectT > 0) rejectT -= dt;
      {
        const u = universes.find((x) => x.key === st.persona)!;
        const cnfBoost = 0.5 + (flashT > 0 ? 0.5 : 0);
        u.uniforms.uOpacity.value *= cnfBoost;
        if (verifyT > 0) {
          u.uniforms.uPersona.value.lerp(new THREE.Color("#34D399"), Math.min(0.85, verifyT / 0.8));
        } else if (rejectT > 0) {
          u.uniforms.uPersona.value.lerp(new THREE.Color("#EF4444"), Math.min(0.9, rejectT / 1.2));
          u.uniforms.uScale.value *= 1 - 0.08 * (rejectT / 1.2);
        } else {
          u.uniforms.uPersona.value.lerp(st.persona === "zero_two" ? ZERO_TWO : MOONLIGHT, Math.min(1, dt * 3));
        }
      }

      // tick rings: speed by LifeState + calm mode; fade with global
      const ringMul = (st.calmMode ? 0.4 : 1) * (st.lifeState === "SPEAKING" ? 1.6 : st.lifeState === "THINKING" ? 1.3 : 1);
      for (const tr of tickRings) {
        tr.pts.rotation.y += tr.speed * ringMul * dt;
        tr.mat.opacity = (1 - globalFade) * (0.3 + st.emotion.energy * 0.18);
        tr.group.visible = st.showRings;
      }

      // shared-memory bridge: gentle shimmer, fades in GLOBAL (graph has its own)
      bridgeMat.uniforms.uDim.value = globalFade;
      bridge.visible = st.showRings;

      // camera: zoom + breathing + global pull-back (never dizzy)
      const camZ = 17 * zoom * (1 + su.dim * 0.1) * (1 + globalFade * 0.5)
        + (st.speaking ? Math.sin(t * 0.9) * 0.25 : 0);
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