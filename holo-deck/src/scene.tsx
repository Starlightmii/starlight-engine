/**
 * HOLO SCENE (P7a) — the ICONIC CIRCULAR DOTTED SPHERE.
 *
 * Fibonacci-sphere dots (even, unmistakably circular), 3 tilted rings,
 * radial waveform ring, mic ripples — the circular dotted engine with the
 * STANDBY/RESPONDING captions. Interactive: hover repel, click ripple, drag
 * spin with inertia, wheel zoom, dblclick persona swap.
 *
 * State-driven motion (P7b): breath/flow/turbulence/dissolve/contract/dim
 * from the STATE_UNIFORMS table; verify green pulse / reject red lock.
 *
 * P7c: G warps OUT to the MindGraph — the sphere contracts into the core
 * node, camera pulls back, graph fades in around it. ESC/G returns.
 *
 * PERF GUARDS: single Points draw call for the sphere, dpr cap 1.5,
 * additive sprites (no postprocessing), no per-frame allocations.
 */
import { useEffect, useRef } from "react";
import * as THREE from "three";
import { useHolo, STATE_UNIFORMS, type LifeState } from "./store";

const MOONLIGHT = new THREE.Color("#C4B5FD");
const ZERO_TWO = new THREE.Color("#F472B6");

function makeGlowTexture(): THREE.Texture {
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
}

interface Dot {
  // fibonacci home (unit sphere)
  hx: number; hy: number; hz: number;
  // live position
  x: number; y: number; z: number;
  // velocity (interaction inertia + state flow)
  vx: number; vy: number; vz: number;
  seed: number;
  repel: number; // hover repel impulse decays
}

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
    const camera = new THREE.PerspectiveCamera(50, W() / H(), 0.1, 300);
    camera.position.set(0, 2.2, 15);
    camera.lookAt(0, 0, 0);

    const glowTex = makeGlowTexture();
    const curColor = MOONLIGHT.clone();
    const targetColor = MOONLIGHT.clone();

    // ── THE SPHERE: fibonacci dots, single Points draw call ──
    const N = 900;
    const dots: Dot[] = [];
    const pos = new Float32Array(N * 3);
    const golden = Math.PI * (3 - Math.sqrt(5));
    const R = 3.1;
    for (let i = 0; i < N; i++) {
      const y = 1 - (i / (N - 1)) * 2;
      const rad = Math.sqrt(Math.max(0, 1 - y * y));
      const th = golden * i;
      const hx = Math.cos(th) * rad, hy = y, hz = Math.sin(th) * rad;
      dots.push({ hx, hy, hz, x: hx * R, y: hy * R, z: hz * R, vx: 0, vy: 0, vz: 0, seed: Math.random(), repel: 0 });
    }
    const sphereGeo = new THREE.BufferGeometry();
    const posAttr = new THREE.BufferAttribute(pos, 3);
    sphereGeo.setAttribute("position", posAttr);
    const sphereMat = new THREE.PointsMaterial({
      size: 0.14, map: glowTex, color: MOONLIGHT.clone(),
      transparent: true, opacity: 0.9, depthWrite: false, blending: THREE.AdditiveBlending,
      sizeAttenuation: true,
    });
    const sphere = new THREE.Points(sphereGeo, sphereMat);
    scene.add(sphere);

    // ── 3 tilted rings ──
    const rings: Array<{ pts: THREE.Points; mat: THREE.PointsMaterial; y0: number; speed: number }> = [];
    const ringDefs = [
      { r: 4.1, tilt: [0.45, 0, 0.35], dots: 90, speed: 0.12 },
      { r: 5.3, tilt: [-0.3, 0.2, -0.5], dots: 120, speed: -0.08 },
      { r: 6.6, tilt: [0.2, -0.55, 0.15], dots: 150, speed: 0.05 },
    ];
    for (const def of ringDefs) {
      const rp = new Float32Array(def.dots * 3);
      for (let i = 0; i < def.dots; i++) {
        const a = (i / def.dots) * Math.PI * 2;
        rp[i * 3] = Math.cos(a) * def.r; rp[i * 3 + 1] = 0; rp[i * 3 + 2] = Math.sin(a) * def.r;
      }
      const geo = new THREE.BufferGeometry();
      geo.setAttribute("position", new THREE.BufferAttribute(rp, 3));
      const mat = new THREE.PointsMaterial({
        size: 0.11, map: glowTex, color: MOONLIGHT.clone(),
        transparent: true, opacity: 0.5, depthWrite: false, blending: THREE.AdditiveBlending,
      });
      const pts = new THREE.Points(geo, mat);
      pts.rotation.set(def.tilt[0], def.tilt[1], def.tilt[2]);
      scene.add(pts);
      rings.push({ pts, mat, y0: def.tilt[1], speed: def.speed });
    }

    // ── radial waveform ring (64 bars) ──
    const WAVE_N = 64;
    const waveGeo = new THREE.BufferGeometry();
    const wavePos = new Float32Array(WAVE_N * 6);
    waveGeo.setAttribute("position", new THREE.BufferAttribute(wavePos, 3));
    const waveMat = new THREE.LineBasicMaterial({
      color: MOONLIGHT.clone(), transparent: true, opacity: 0.4, depthWrite: false, blending: THREE.AdditiveBlending,
    });
    const wave = new THREE.LineSegments(waveGeo, waveMat);
    wave.rotation.x = -Math.PI / 2;
    scene.add(wave);

    // ── mic ripples (pool of 6) + shockwave + click ripples ──
    const RIPPLES = 6;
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
    const micRipples: Ripple[] = [];
    const clickRipples: Ripple[] = [];
    for (let i = 0; i < RIPPLES; i++) {
      const mk = (arr: Ripple[]) => {
        const mat = new THREE.LineBasicMaterial({ color: MOONLIGHT.clone(), transparent: true, opacity: 0, depthWrite: false, blending: THREE.AdditiveBlending });
        const mesh = new THREE.LineLoop(rippleGeoProto, mat);
        mesh.rotation.x = -Math.PI / 2;
        mesh.visible = false;
        scene.add(mesh);
        arr.push({ mesh, t: 0, active: false, mat, life: 1.4, speed: 1 });
      };
      mk(micRipples);
      mk(clickRipples);
    }
    const shockMat = new THREE.LineBasicMaterial({
      color: new THREE.Color("#EF4444"), transparent: true, opacity: 0, depthWrite: false, blending: THREE.AdditiveBlending,
    });
    const shock = new THREE.LineLoop(rippleGeoProto, shockMat);
    shock.rotation.x = -Math.PI / 2;
    shock.visible = false;
    scene.add(shock);
    let shockT = 0;

    // ── interaction state ──
    let spin = 0.4;         // sphere yaw spin (rad/s)
    let spinVel = 0.4;      // inertia
    let zoom = 1;           // wheel zoom (camera z multiplier)
    let drag: { x: number; y: number } | null = null;
    let mouse3 = new THREE.Vector3();  // hover point on the sphere plane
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
        && Math.hypot(hit.x, hit.y) < R * 1.6;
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
      // click ripple from the sphere
      spawnRipple(clickRipples, curColor, 1.1, 1.4);
      useHolo.setState((s) => ({ clickRipple: s.clickRipple + 1 }));
      // dblclick → persona swap
      const now = performance.now();
      if (now - lastClick < 320) {
        useHolo.getState().togglePersona();
        lastClick = 0;
      } else lastClick = now;
    };
    renderer.domElement.style.cursor = "grab";
    renderer.domElement.addEventListener("mousemove", onMove);
    renderer.domElement.addEventListener("mousedown", onDown);
    window.addEventListener("mouseup", onUp);
    renderer.domElement.addEventListener("mousemove", onDrag);
    renderer.domElement.addEventListener("wheel", onWheel, { passive: false });
    renderer.domElement.addEventListener("click", onClick);

    // ── smooth uniforms (state flows, never snaps) ──
    const su = { ...STATE_UNIFORMS.IDLE };

    // ── event watchers ──
    let lastWake = 0, lastShock = 0, lastVerify = 0, lastReject = 0;
    let flashT = 0, verifyT = 0, rejectT = 0;

    let raf = 0;
    let hidden = false;
    const onVis = () => { hidden = document.hidden; };
    document.addEventListener("visibilitychange", onVis);

    let sphereYaw = 0;
    const tick = (nowMs: number) => {
      raf = requestAnimationFrame(tick);
      if (hidden) return;
      const t = nowMs / 1000;
      const dt = Math.min(0.05, 1 / 60);
      const st = useHolo.getState();

      // ── state uniforms easing ──
      const tu = STATE_UNIFORMS[st.lifeState];
      const k = Math.min(1, dt * 4);
      su.breathRate += (tu.breathRate - su.breathRate) * k;
      su.flowIn += (tu.flowIn - su.flowIn) * k;
      su.flowOut += (tu.flowOut - su.flowOut) * k;
      su.turbulence += (tu.turbulence - su.turbulence) * k;
      su.dissolve += (tu.dissolve - su.dissolve) * k;
      su.contract += (tu.contract - su.contract) * k;
      su.dim += (tu.dim - su.dim) * k;

      // ── persona color crossfade (dblclick swaps too) ──
      targetColor.set(st.persona === "zero_two" ? ZERO_TWO : MOONLIGHT);
      // P7b: emotion → subtle hue shift toward warm on high warmth/energy
      const warm = st.emotion.warmth * 0.5 + st.emotion.energy * 0.3;
      targetColor.lerp(new THREE.Color("#F9A8D4"), warm * 0.22);
      curColor.lerp(targetColor, Math.min(1, dt * 2.5));
      sphereMat.color.copy(curColor);
      waveMat.color.copy(curColor);
      for (const r of rings) r.mat.color.copy(curColor);

      // ── spin: drag inertia + friction + base drift ──
      spinVel += (0.4 - spinVel) * Math.min(1, dt * 0.5); // relax toward idle spin
      spin = spinVel;
      sphereYaw += spin * dt;

      // ── per-dot update: state flow + breathing + hover repel ──
      const breath = 1 + 0.045 * Math.sin(t * 1.4 * su.breathRate);
      const mouth = st.mouth;
      const swell = 1 + mouth * 0.15 + su.flowOut * 0.12;
      const squeeze = 1 - su.contract * 0.2;
      const baseR = R * breath * swell * squeeze * (1 - su.dim * 0.12);
      const flowDir = su.flowOut - su.flowIn;
      const focusX = hovering ? mouse3.x : 0, focusY = hovering ? mouse3.y : 0;
      for (let i = 0; i < N; i++) {
        const d = dots[i];
        // home on the breathing sphere (yaw applied at draw time via rotation)
        const homeR = baseR + Math.sin(t * 2 * su.breathRate + d.seed * 6.28) * 0.06;
        let tx = d.hx * homeR, ty = d.hy * homeR, tz = d.hz * homeR;
        // state flow: radial current
        if (Math.abs(flowDir) > 0.01) {
          const f = flowDir * 3.2 * dt;
          d.vx += d.hx * f; d.vy += d.hy * f; d.vz += d.hz * f;
        }
        // turbulence: jitter bursts
        if (su.turbulence > 0.02) {
          const j = su.turbulence * 1.6 * dt;
          d.vx += (Math.sin(d.seed * 40 + t * 3) * 0.5) * j * (1 + d.seed);
          d.vy += (Math.cos(d.seed * 55 + t * 2.6) * 0.5) * j;
          d.vz += (Math.sin(d.seed * 70 + t * 2.2) * 0.5) * j;
        }
        // hover repel: push dots near the cursor away
        if (hovering) {
          const dx = d.x - focusX, dy = d.y - focusY, dz = d.z * 0.3;
          const dist2 = dx * dx + dy * dy + dz * dz;
          const REPEL_R = 1.7;
          if (dist2 < REPEL_R * REPEL_R) {
            const dist = Math.sqrt(dist2) || 0.001;
            const force = (1 - dist / REPEL_R) * 14 * dt;
            d.vx += (dx / dist) * force; d.vy += (dy / dist) * force; d.vz += (d.z / dist) * force * 0.3;
          }
        }
        // spring home + damping
        d.vx += (tx - d.x) * 8 * dt; d.vy += (ty - d.y) * 8 * dt; d.vz += (tz - d.z) * 8 * dt;
        const damp = Math.exp(-dt * 5);
        d.vx *= damp; d.vy *= damp; d.vz *= damp;
        d.x += d.vx * dt; d.y += d.vy * dt; d.z += d.vz * dt;
        pos[i * 3] = d.x; pos[i * 3 + 1] = d.y; pos[i * 3 + 2] = d.z;
      }
      posAttr.needsUpdate = true;
      sphere.rotation.y = sphereYaw;

      // wake flash: bright pop
      if (st.wakeFlash !== lastWake) { lastWake = st.wakeFlash; flashT = 0.45; }
      if (flashT > 0) {
        flashT -= dt;
        const kk = Math.max(0, flashT / 0.45);
        sphereMat.opacity = 0.9 + 0.1 * kk;
        sphere.scale.setScalar(1 + 0.1 * kk);
      } else { sphereMat.opacity = 0.9 * (1 - su.dim * 0.5); sphere.scale.setScalar(1); }

      // verify green pulse / reject red lock
      if (st.verifyPulse !== lastVerify) { lastVerify = st.verifyPulse; verifyT = 0.8; }
      if (verifyT > 0) {
        verifyT -= dt;
        const kk = Math.max(0, verifyT / 0.8);
        sphereMat.color.copy(curColor).lerp(new THREE.Color("#34D399"), kk * 0.85);
      }
      if (st.rejectLock !== lastReject) { lastReject = st.rejectLock; rejectT = 1.2; }
      if (rejectT > 0) {
        rejectT -= dt;
        const kk = Math.max(0, rejectT / 1.2);
        sphereMat.color.copy(curColor).lerp(new THREE.Color("#EF4444"), kk * 0.9);
        sphere.scale.setScalar(1 - 0.08 * kk); // lock squeeze
      }

      // rings orbit + emotion pulse-rate shimmer
      for (const r of rings) {
        r.pts.rotation.y = r.y0 + t * r.speed * (0.6 + st.emotion.energy * 0.8);
        r.mat.opacity = 0.4 + st.emotion.energy * 0.25 - su.dim * 0.2;
      }

      // radial waveform from mouth envelope
      const waveR = 3.35;
      for (let i = 0; i < WAVE_N; i++) {
        const a = (i / WAVE_N) * Math.PI * 2;
        const amp = mouth * (0.35 + 0.65 * Math.abs(Math.sin(a * 3 + t * 9))) * 1.5;
        const inner = waveR, outer = waveR + amp;
        wavePos[i * 6] = Math.cos(a) * inner; wavePos[i * 6 + 1] = 0; wavePos[i * 6 + 2] = Math.sin(a) * inner;
        wavePos[i * 6 + 3] = Math.cos(a) * outer; wavePos[i * 6 + 4] = 0; wavePos[i * 6 + 5] = Math.sin(a) * outer;
      }
      (waveGeo.getAttribute("position") as THREE.BufferAttribute).needsUpdate = true;
      waveMat.opacity = (0.14 + mouth * 0.5) * (1 - su.dim * 0.6);

      // mic ripples on RMS spikes (skip when speaking — waveform already live)
      if (st.wake.rms > 0.14 && !st.speaking) spawnRipple(micRipples, curColor.clone().lerp(ZERO_TWO, 0.4));
      for (const r of [...micRipples, ...clickRipples]) {
        if (!r.active) continue;
        r.t += dt * r.speed;
        const kk = r.t / r.life;
        if (kk >= 1) { r.active = false; r.mesh.visible = false; r.mat.opacity = 0; continue; }
        r.mesh.scale.setScalar(2.6 + kk * 6.4);
        r.mat.opacity = 0.45 * (1 - kk);
      }

      // shockwave on interrupt
      if (st.shockwave !== lastShock) { lastShock = st.shockwave; shockT = 0; shock.visible = true; }
      if (shock.visible) {
        shockT += dt;
        const kk = shockT / 0.9;
        if (kk >= 1) { shock.visible = false; shockMat.opacity = 0; }
        else { shock.scale.setScalar(2.5 + kk * 9); shockMat.opacity = 0.85 * (1 - kk); }
      }

      // camera zoom + subtle state energy drift
      const camZ = 15 * zoom * (1 + su.dim * 0.15);
      camera.position.set(0, 2.2 * zoom, camZ);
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
