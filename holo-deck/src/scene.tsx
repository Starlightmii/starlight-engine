/**
 * HOLO SCENE (P2) — particle core + 3 tilted rings, plus the P3 waveform and
 * mic ripples in one Canvas.
 *
 * PERF GUARDS (spec):
 *   • ONE Points draw call for the core (single BufferGeometry)
 *   • rings = ONE Line loop draw call each (3 total)
 *   • waveform/ripples reuse their buffers — attribute writes only
 *   • NO bloom/postprocessing — glow via additive sprites
 *   • dpr capped 1.5; renders pause when document.hidden
 *   • uniforms mutated in place; no per-frame allocations
 */
import { useEffect, useMemo, useRef } from "react";
import * as THREE from "three";
import { useHolo } from "./store";

const MOONLIGHT = new THREE.Color("#C4B5FD");
const ZERO_TWO = new THREE.Color("#F472B6");

// ── glow sprite texture (procedural, once) ──────────────────────────────────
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

export function HoloScene() {
  return (
    <Canvas3D />
  );
}

function Canvas3D() {
  const mountRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const mount = mountRef.current;
    if (!mount) return;
    const W = () => mount.clientWidth || 1280;
    const H = () => mount.clientHeight || 800;

    // ── renderer (dpr cap 1.5) ──
    const renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true, powerPreference: "low-power" });
    renderer.setPixelRatio(Math.min(1.5, window.devicePixelRatio));
    renderer.setSize(W(), H());
    mount.appendChild(renderer.domElement);
    const scene = new THREE.Scene();
    const camera = new THREE.PerspectiveCamera(50, W() / H(), 0.1, 200);
    camera.position.set(0, 2.2, 15);
    camera.lookAt(0, 0, 0);

    // ── glow sprite shared by all additive materials ──
    const glowTex = makeGlowTexture();

    // ── CORE: single Points draw call, ~2400 particles in a fuzzy sphere ──
    const N = 2400;
    const pos = new Float32Array(N * 3);
    const seeds = new Float32Array(N);
    for (let i = 0; i < N; i++) {
      // volume ball with denser center (r = cbrt(u) * shell jitter)
      const u = Math.random();
      const r = Math.cbrt(u) * (2.4 + Math.random() * 0.7);
      const th = Math.random() * Math.PI * 2;
      const ph = Math.acos(2 * Math.random() - 1);
      pos[i * 3] = r * Math.sin(ph) * Math.cos(th);
      pos[i * 3 + 1] = r * Math.sin(ph) * Math.sin(th) * 0.92;
      pos[i * 3 + 2] = r * Math.cos(ph);
      seeds[i] = Math.random();
    }
    const coreGeo = new THREE.BufferGeometry();
    coreGeo.setAttribute("position", new THREE.BufferAttribute(pos, 3));
    const coreMat = new THREE.PointsMaterial({
      size: 0.16,
      map: glowTex,
      color: MOONLIGHT.clone(),
      transparent: true,
      opacity: 0.85,
      depthWrite: false,
      blending: THREE.AdditiveBlending,
      sizeAttenuation: true,
    });
    const core = new THREE.Points(coreGeo, coreMat);
    scene.add(core);

    // ── RINGS: 3 tilted orbits (dotted points look, one draw call each) ──
    interface Ring { points: THREE.Points; mat: THREE.PointsMaterial; tilt: THREE.Euler; speed: number; }
    const rings: Ring[] = [];
    const ringDefs = [
      { r: 4.1, tilt: [0.45, 0, 0.35], dots: 90, speed: 0.12 },
      { r: 5.3, tilt: [-0.3, 0.2, -0.5], dots: 120, speed: -0.08 },
      { r: 6.6, tilt: [0.2, -0.55, 0.15], dots: 150, speed: 0.05 },
    ] as Array<{ r: number; tilt: number[]; dots: number; speed: number }>;
    for (const def of ringDefs) {
      const rp = new Float32Array(def.dots * 3);
      for (let i = 0; i < def.dots; i++) {
        const a = (i / def.dots) * Math.PI * 2;
        rp[i * 3] = Math.cos(a) * def.r;
        rp[i * 3 + 1] = 0;
        rp[i * 3 + 2] = Math.sin(a) * def.r;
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
      rings.push({ points: pts, mat, tilt: pts.rotation.clone(), speed: def.speed });
    }

    // ── P3: RADIAL WAVEFORM — ring of bars driven by the mouth envelope ──
    const WAVE_N = 64;
    const waveGeo = new THREE.BufferGeometry();
    const wavePos = new Float32Array(WAVE_N * 6); // line segments (pairs)
    const waveAmp = new Float32Array(WAVE_N);     // per-bar target amplitude
    waveGeo.setAttribute("position", new THREE.BufferAttribute(wavePos, 3));
    const waveMat = new THREE.LineBasicMaterial({
      color: MOONLIGHT.clone(), transparent: true, opacity: 0.55, depthWrite: false, blending: THREE.AdditiveBlending,
    });
    const wave = new THREE.LineSegments(waveGeo, waveMat);
    wave.rotation.x = -Math.PI / 2; // flat around the core, seen edge-on
    scene.add(wave);

    // ── P3: MIC RIPPLES — expanding rings from wake RMS spikes ──
    const RIPPLES = 5;
    const rippleMeshes: Array<{ mesh: THREE.Line; t: number; active: boolean; mat: THREE.LineBasicMaterial }> = [];
    const rippleGeoProto = (() => {
      const RPTS = 96;
      const p = new Float32Array(RPTS * 3);
      for (let i = 0; i < RPTS; i++) {
        const a = (i / RPTS) * Math.PI * 2;
        p[i * 3] = Math.cos(a);
        p[i * 3 + 1] = 0;
        p[i * 3 + 2] = Math.sin(a);
      }
      const g = new THREE.BufferGeometry();
      g.setAttribute("position", new THREE.BufferAttribute(p, 3));
      return g;
    })();
    for (let i = 0; i < RIPPLES; i++) {
      const mat = new THREE.LineBasicMaterial({
        color: ZERO_TWO.clone(), transparent: true, opacity: 0, depthWrite: false, blending: THREE.AdditiveBlending,
      });
      const mesh = new THREE.LineLoop(rippleGeoProto, mat);
      mesh.rotation.x = -Math.PI / 2;
      mesh.visible = false;
      scene.add(mesh);
      rippleMeshes.push({ mesh, t: 0, active: false, mat });
    }

    // ── shockwave (UserInterrupted) — one expanding red ring ──
    const shockMat = new THREE.LineBasicMaterial({
      color: new THREE.Color("#EF4444"), transparent: true, opacity: 0, depthWrite: false, blending: THREE.AdditiveBlending,
    });
    const shock = new THREE.LineLoop(rippleGeoProto, shockMat);
    shock.rotation.x = -Math.PI / 2;
    shock.visible = false;
    scene.add(shock);
    let shockT = 0;

    // ── color crossfade state ──
    const curColor = MOONLIGHT.clone();
    let targetColor = MOONLIGHT.clone();

    // ── event watchers (monotonic counters) ──
    let lastWakeFlash = 0;
    let lastShock = 0;
    let flashT = 0; // wake flash envelope

    // ── animation loop ──
    let raf = 0;
    let hidden = false;
    const onVis = () => { hidden = document.hidden; };
    document.addEventListener("visibilitychange", onVis);

    let ringT = 0;
    const tick = (nowMs: number) => {
      raf = requestAnimationFrame(tick);
      if (hidden) return; // pause when tab hidden
      const t = nowMs / 1000;
      const dt = Math.min(0.05, 1 / 60);
      const st = useHolo.getState();

      // persona color crossfade (0.8s)
      targetColor.set(st.persona === "zero_two" ? ZERO_TWO : MOONLIGHT);
      curColor.lerp(targetColor, Math.min(1, dt * 2.5));
      coreMat.color.copy(curColor);
      waveMat.color.copy(curColor);
      for (const r of rings) r.mat.color.copy(curColor);

      // core breathing + speaking swell (mouth envelope)
      const breathe = 1 + 0.045 * Math.sin(t * 1.4);
      const swell = 1 + st.mouth * 0.16;
      core.scale.setScalar(breathe * swell);

      // wake flash: brief brighten + scale pop
      if (st.wakeFlash !== lastWakeFlash) { lastWakeFlash = st.wakeFlash; flashT = 0.45; }
      if (flashT > 0) {
        flashT -= dt;
        const k = Math.max(0, flashT / 0.45);
        coreMat.opacity = 0.85 + 0.15 * k;
        core.scale.multiplyScalar(1 + 0.12 * k);
      } else {
        coreMat.opacity = 0.85;
      }

      // rings slow orbit
      ringT += dt;
      for (const r of rings) r.points.rotation.y = r.tilt.y + ringT * r.speed;

      // radial waveform: bars around a circle, amplitude = mouth (P3)
      const waveR = 3.2;
      for (let i = 0; i < WAVE_N; i++) {
        const a = (i / WAVE_N) * Math.PI * 2;
        // harmonic mix per bar so it looks like audio, not a fence
        waveAmp[i] = st.mouth * (0.35 + 0.65 * Math.abs(Math.sin(a * 3 + t * 9))) * 1.5;
        const inner = waveR;
        const outer = waveR + waveAmp[i];
        wavePos[i * 6] = Math.cos(a) * inner;
        wavePos[i * 6 + 1] = 0;
        wavePos[i * 6 + 2] = Math.sin(a) * inner;
        wavePos[i * 6 + 3] = Math.cos(a) * outer;
        wavePos[i * 6 + 4] = 0;
        wavePos[i * 6 + 5] = Math.sin(a) * outer;
      }
      (waveGeo.getAttribute("position") as THREE.BufferAttribute).needsUpdate = true;
      waveMat.opacity = 0.18 + st.mouth * 0.5;

      // mic ripples: spawn on RMS spikes (P3)
      const rms = st.wake.rms;
      if (rms > 0.14) {
        const free = rippleMeshes.find((r) => !r.active);
        if (free) { free.active = true; free.t = 0; free.mesh.visible = true; }
      }
      for (const r of rippleMeshes) {
        if (!r.active) continue;
        r.t += dt;
        const k = r.t / 1.4; // 1.4s life
        if (k >= 1) { r.active = false; r.mesh.visible = false; r.mat.opacity = 0; continue; }
        const rad = 2.5 + k * 6;
        r.mesh.scale.setScalar(rad);
        r.mat.opacity = 0.4 * (1 - k);
        r.mat.color.copy(curColor).lerp(ZERO_TWO, 0.5);
      }

      // shockwave (red) on UserInterrupted
      if (st.shockwave !== lastShock) { lastShock = st.shockwave; shockT = 0; shock.visible = true; }
      if (shock.visible) {
        shockT += dt;
        const k = shockT / 0.9;
        if (k >= 1) { shock.visible = false; shockMat.opacity = 0; }
        else {
          shock.scale.setScalar(2.5 + k * 9);
          shockMat.opacity = 0.85 * (1 - k);
        }
      }

      renderer.render(scene, camera);
    };
    raf = requestAnimationFrame(tick);

    const resize = () => {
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
      scene.traverse((o) => {
        const a = o as unknown as { geometry?: THREE.BufferGeometry; material?: THREE.Material };
        a.geometry?.dispose();
        a.material?.dispose();
      });
      glowTex.dispose();
      renderer.dispose();
      mount.removeChild(renderer.domElement);
    };
  }, []);

  return <div ref={mountRef} style={{ position: "absolute", inset: 0 }} />;
}