/**
 * Rings — 3 tilted DOTTED orbital rings (P55 rebuild).
 * Each ring is a Points cloud of soft glowing dots with:
 *   • per-dot twinkle (seed-driven)
 *   • a traveling "comet" arc — one bright segment sweeps the orbit
 *   • phase-reactive spin (idle .2 / listening .6 / thinking 1.6 / speaking 1.0)
 *   • audio-reactive dot size (mouth envelope) + warmth-reactive brightness
 *   • wake flare — WakeDetected → bright flash + brief expansion
 *   • boot assemble — rings scale/fade in over 1.2s ("assembling rings…")
 *   • prefers-reduced-motion → near-still, no twinkle/comet racing
 * WaveformRing — 64 radial bars from mouth envelope history.
 * MicRipples — expanding circles while LISTENING, rate ∝ wake RMS.
 * All additive, no postprocessing.
 */
import { useMemo, useRef } from "react";
import { useFrame } from "@react-three/fiber";
import * as THREE from "three";
import { useHolo, QUALITY_SCALE, type PersonaId } from "../store/holo";
import { PERSONA_THEME } from "./Core";

// ─── reduced-motion (shared) ────────────────────────────────────────────────
function prefersReducedMotion(): boolean {
  // P103: calmMode (user toggle, persisted) OR the OS media query
  if (useHolo.getState().calmMode) return true;
  return typeof window !== "undefined"
    && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
}

// ─── dot-ring shaders ───────────────────────────────────────────────────────
const dotVertex = /* glsl */ `
uniform float uTime;
uniform float uMouth;     // 0-1 mouth envelope → dots swell with her voice
uniform float uEnergy;    // emotion.energy → dots swell with her liveliness
uniform float uFlash;     // wake flare 0-1
uniform float uMoment;    // P63: emotional-moment flare → gentle swell
uniform float uSize;      // base dot size
attribute float aSeed;
varying float vSeed;
varying float vAng;
void main() {
  vAng = atan(position.y, position.x);
  vSeed = aSeed;
  vec4 mv = modelViewMatrix * vec4(position, 1.0);
  // gentle per-dot twinkle — each dot breathes on its own clock
  float twinkle = 0.72 + 0.28 * sin(uTime * (1.4 + aSeed * 2.2) + aSeed * 43.7);
  gl_PointSize = uSize * twinkle * (1.0 + uMouth * 0.9 + uEnergy * 0.55 + uFlash * 1.3 + uMoment * 0.5) * (5.7 / -mv.z);
  gl_Position = projectionMatrix * mv;
}
`;

const dotFragment = /* glsl */ `
uniform vec3 uColor;      // persona primary
uniform vec3 uColorHi;    // persona highlight
uniform float uTime;
uniform float uWarmth;    // emotion.warmth → brightness lift
uniform float uEnergy;    // emotion.energy → brightness lift + comet glow
uniform float uFlash;     // wake flare
uniform float uMoment;    // P63: emotional-moment flare (gentler, longer than wake)
uniform float uDim;       // offline / projected dimming
uniform float uCometSpeed;
uniform float uDir;       // +1 / -1 — normalizes comet sweep direction
varying float vSeed;
varying float vAng;
void main() {
  vec2 c = gl_PointCoord - 0.5;
  float d = length(c);
  if (d > 0.5) discard;
  // soft round dot with a hot center — fake glow, no postprocessing
  float soft = smoothstep(0.5, 0.06, d);
  float core = smoothstep(0.22, 0.0, d);
  // traveling comet arc — one bright segment sweeping the orbit
  float ang = vAng * uDir;
  float comet = smoothstep(0.35, 1.0, sin(ang - uTime * uCometSpeed));
  comet = pow(comet, 3.0);
  vec3 col = mix(uColor * 0.5, uColorHi, comet);
  col += uColorHi * core * 0.35;            // hot dot center
  col *= 1.0 + uWarmth * 0.35 + uEnergy * 0.3 + uFlash * 1.1 + uMoment * 0.7;
  float alpha = soft * (0.30 + 0.70 * comet) * uDim;
  alpha += core * 0.12 * uDim;              // centers stay visible in the dark arc
  gl_FragColor = vec4(col, alpha);
}
`;

// ─── ring configs: radius, dot count, tilt, spin direction, comet speed ─────
// P66: each persona gets her own ring CHARACTER, not just her own color.
// moonlight — queen of peace: calm, balanced orbits, gentle comets.
// zero_two — red of love: bolder tilts, denser inner ring, faster comets,
// reversed spin directions — her rings feel as daring as she is.
type RingDef = {
  radius: number;
  dots: number;
  tilt: readonly [number, number, number];
  dir: 1 | -1;
  comet: number;
  size: number;
};

const RING_DEFS: Record<PersonaId, RingDef[]> = {
  moonlight: [
    { radius: 1.52, dots: 84,  tilt: [Math.PI / 2.4, 0, 0.3],      dir: 1,  comet: 0.9,  size: 3.4 },
    { radius: 1.76, dots: 110, tilt: [Math.PI / 1.9, 0.5, -0.2],   dir: -1, comet: 0.6,  size: 3.0 },
    { radius: 2.0,  dots: 140, tilt: [Math.PI / 3.1, -0.4, 0.6],   dir: 1,  comet: 0.45, size: 2.7 },
  ],
  zero_two: [
    { radius: 1.48, dots: 96,  tilt: [Math.PI / 2.1, 0.2, 0.85],   dir: -1, comet: 1.3,  size: 3.6 },
    { radius: 1.74, dots: 120, tilt: [Math.PI / 2.6, -0.7, -0.5],  dir: 1,  comet: 0.95, size: 3.1 },
    { radius: 2.02, dots: 132, tilt: [Math.PI / 3.4, 0.55, 0.25],  dir: -1, comet: 0.7,  size: 2.8 },
  ],
};

function makeDotGeometry(radius: number, dots: number) {
  const pos = new Float32Array(dots * 3);
  const seeds = new Float32Array(dots);
  for (let i = 0; i < dots; i++) {
    const a = (i / dots) * Math.PI * 2;
    pos[i * 3] = Math.cos(a) * radius;
    pos[i * 3 + 1] = Math.sin(a) * radius;
    pos[i * 3 + 2] = 0;
    seeds[i] = Math.random();
  }
  const geo = new THREE.BufferGeometry();
  geo.setAttribute("position", new THREE.BufferAttribute(pos, 3));
  geo.setAttribute("aSeed", new THREE.BufferAttribute(seeds, 1));
  return geo;
}

function easeOutCubic(x: number) {
  return 1 - Math.pow(1 - x, 3);
}

function DottedRing({ def }: { def: RingDef }) {
  const points = useRef<THREE.Points>(null);
  const mountT = useRef<number | null>(null);
  const flashUntil = useRef(0);
  const lastWakeFlash = useRef(0);
  const momentUntil = useRef(0);   // P63: emotional-moment flare window
  const lastMomentFlare = useRef(0);
  const reduced = useMemo(prefersReducedMotion, []);

  const geo = useMemo(() => makeDotGeometry(def.radius, def.dots), [def]);
  const uniforms = useMemo(
    () => ({
      uTime: { value: 0 },
      uMouth: { value: 0 },
      uFlash: { value: 0 },
      uSize: { value: def.size },
      uColor: { value: new THREE.Color(PERSONA_THEME.moonlight.primary) },
      uColorHi: { value: new THREE.Color(PERSONA_THEME.moonlight.hi) },
      uWarmth: { value: 0 },
      uEnergy: { value: 0 },
      uMoment: { value: 0 },
      uDim: { value: 1 },
      uCometSpeed: { value: def.comet },
      uDir: { value: def.dir },
    }),
    [def]
  );

  useFrame((state, delta) => {
    const s = useHolo.getState();
    const theme = PERSONA_THEME[s.persona];
    const t = state.clock.elapsedTime;
    if (mountT.current === null) mountT.current = t;

    // wake flare — bright + expand for ~350ms
    if (s.wakeFlash !== lastWakeFlash.current) {
      lastWakeFlash.current = s.wakeFlash;
      flashUntil.current = t + 0.35;
    }
    const flashing = t < flashUntil.current;
    uniforms.uFlash.value = flashing
      ? 1
      : Math.max(0, uniforms.uFlash.value - delta * 4);

    // P63: emotional-moment flare — gentler + longer than the wake flash.
    // noticeCreation / noticeReturn / projectObject bump momentFlare; the
    // rings bloom softly for ~1.2s (ease-out), so her delight is visible.
    if (s.momentFlare !== lastMomentFlare.current) {
      lastMomentFlare.current = s.momentFlare;
      momentUntil.current = t + 1.2;
    }
    if (t < momentUntil.current) {
      // ease-out envelope: 1 at trigger → 0 at the window's end
      uniforms.uMoment.value = Math.pow((momentUntil.current - t) / 1.2, 1.6);
    } else {
      uniforms.uMoment.value = Math.max(0, uniforms.uMoment.value - delta * 3);
    }

    uniforms.uTime.value = t;
    uniforms.uMouth.value = THREE.MathUtils.lerp(uniforms.uMouth.value, s.mouth, 0.3);
    uniforms.uWarmth.value = THREE.MathUtils.lerp(uniforms.uWarmth.value, s.emotion.warmth, 0.05);
    uniforms.uEnergy.value = THREE.MathUtils.lerp(uniforms.uEnergy.value, s.emotion.energy, 0.05);
    uniforms.uColor.value.lerp(new THREE.Color(theme.primary), Math.min(1, delta * 5));
    uniforms.uColorHi.value.lerp(new THREE.Color(theme.hi), Math.min(1, delta * 5));

    // offline → dim; object projection → rings step back with the core
    const dimTarget = s.online ? (s.projected ? 0.35 : 1) : 0.3;
    uniforms.uDim.value = THREE.MathUtils.lerp(uniforms.uDim.value, dimTarget, 0.05);

    // reduced motion → near-still: slow drift, gentle comet
    const motionScale = reduced ? 0.12 : 1;
    // P61: curiosity drives the comet sweep — a curious mind's spark races
    // around the orbit; a settled mind's drifts slowly.
    const curiosityBoost = 1 + s.emotion.curiosity * 1.4;
    uniforms.uCometSpeed.value = THREE.MathUtils.lerp(
      uniforms.uCometSpeed.value,
      def.comet * curiosityBoost * motionScale,
      0.1
    );

    // phase-reactive spin — P61: energy adds liveliness on top of phase
    const phaseSpin = { IDLE: 0.2, LISTENING: 0.6, THINKING: 1.6, SPEAKING: 1.0 }[s.phase];
    const energySpin = s.emotion.energy * 0.5;
    const spin = delta * def.dir * (0.1 + (phaseSpin + energySpin) * 0.35) * theme.motion * motionScale;
    if (points.current) {
      points.current.rotation.z += spin;
      // boot assemble — scale/fade in over 1.2s; wake flare briefly expands;
      // P63 moment flare expands a touch more, softer, over its longer window
      const assemble = Math.min(1, (t - mountT.current) / 1.2);
      const flare = flashing ? 0.05 * (1 - (flashUntil.current - t) / 0.35) : 0;
      const momentScale = uniforms.uMoment.value * 0.04;
      const sc = (0.7 + 0.3 * easeOutCubic(assemble)) * (1 + flare + momentScale);
      points.current.scale.setScalar(sc);
      uniforms.uDim.value *= easeOutCubic(assemble);
    }
  });

  return (
    <points ref={points} geometry={geo} rotation={[def.tilt[0], def.tilt[1], def.tilt[2]]}>
      <shaderMaterial
        vertexShader={dotVertex}
        fragmentShader={dotFragment}
        uniforms={uniforms}
        transparent
        depthWrite={false}
        blending={THREE.AdditiveBlending}
      />
    </points>
  );
}

export function Rings() {
  // P66: ring structure follows the persona — switching persona remounts the
  // rings (key includes persona) so her own orbital character assembles in.
  const persona = useHolo((s) => s.persona);
  return (
    <group>
      {RING_DEFS[persona].map((def, i) => (
        <DottedRing key={`${persona}-${i}`} def={def} />
      ))}
    </group>
  );
}

// ─── Waveform ring: 64 radial bars from mouth envelope history (P56) ────────
// Tilted into the orbital plane like the dotted rings, slow orbital drift,
// bars glow brighter with amplitude, and the whole ring dims to near-nothing
// when she's silent (no idle noise).
const BARS = 64;

export function WaveformRing() {
  const group = useRef<THREE.Group>(null);
  const mesh = useRef<THREE.InstancedMesh>(null);
  const history = useRef<number[]>(new Array(BARS).fill(0));
  const dummy = useMemo(() => new THREE.Object3D(), []);
  const color = useMemo(() => new THREE.Color(), []);
  const colorTarget = useMemo(() => new THREE.Color(), []);
  const hiTarget = useMemo(() => new THREE.Color(), []);

  useFrame((state, delta) => {
    const s = useHolo.getState();
    const theme = PERSONA_THEME[s.persona];
    // push current mouth into history ring buffer
    history.current.push(s.mouth);
    if (history.current.length > BARS) history.current.shift();

    // recent energy — how much she's been speaking lately (drives visibility)
    const recent = history.current.reduce((a, b) => a + b, 0) / BARS;

    // bars tint from primary toward highlight with amplitude
    colorTarget.set(theme.primary);
    hiTarget.set(theme.hi);
    color.lerp(colorTarget, Math.min(1, delta * 5));

    const m = mesh.current;
    if (!m) return;
    for (let i = 0; i < BARS; i++) {
      const a = (i / BARS) * Math.PI * 2;
      const v = history.current[i] ?? 0;
      const len = 0.05 + v * 0.42;
      const r = 2.28;
      dummy.position.set(Math.cos(a) * r, Math.sin(a) * r, 0);
      dummy.rotation.set(0, 0, a + Math.PI / 2);
      dummy.scale.set(1, len * 10, 1);
      dummy.updateMatrix();
      m.setMatrixAt(i, dummy.matrix);
    }
    m.instanceMatrix.needsUpdate = true;

    const mat = m.material as THREE.MeshBasicMaterial;
    mat.color.copy(color).lerp(hiTarget, Math.min(1, recent * 1.6));
    // silent → nearly invisible; speaking → up to 0.55; offline/projected dim
    const visTarget = s.online ? (s.projected ? 0.12 : 0.08 + Math.min(0.47, recent * 2.2)) : 0.05;
    mat.opacity = THREE.MathUtils.lerp(mat.opacity, visTarget, 0.12);

    // tilt into the orbital system + slow drift (opposite the inner ring)
    if (group.current) {
      group.current.rotation.z -= delta * 0.05 * theme.motion;
    }
  });

  return (
    <group ref={group} rotation={[Math.PI / 2.7, 0.12, 0]}>
      <instancedMesh ref={mesh} args={[undefined, undefined, BARS]}>
        <boxGeometry args={[0.016, 0.1, 0.016]} />
        <meshBasicMaterial
          color="#6EE7A0"
          transparent
          opacity={0.1}
          blending={THREE.AdditiveBlending}
          depthWrite={false}
        />
      </instancedMesh>
    </group>
  );
}

// ─── Mic ripples: expanding DOTTED circles while LISTENING (P56) ────────────
// Rate ∝ wake RMS. Dotted to match the orbital rings — soft glowing dots that
// spread outward and dissolve, instead of flat hairline circles.
const MAX_RIPPLES = 6;
const RIPPLE_DOTS = 56;

const rippleVertex = /* glsl */ `
uniform float uSize;
attribute float aSeed;
varying float vSeed;
void main() {
  vSeed = aSeed;
  vec4 mv = modelViewMatrix * vec4(position, 1.0);
  gl_PointSize = uSize * (0.8 + 0.4 * sin(aSeed * 43.7)) * (5.7 / -mv.z);
  gl_Position = projectionMatrix * mv;
}
`;

const rippleFragment = /* glsl */ `
uniform vec3 uColor;
uniform float uOpacity;
varying float vSeed;
void main() {
  vec2 c = gl_PointCoord - 0.5;
  float d = length(c);
  if (d > 0.5) discard;
  float soft = smoothstep(0.5, 0.08, d);
  gl_FragColor = vec4(uColor, soft * uOpacity);
}
`;

function makeRippleGeometry() {
  const pos = new Float32Array(RIPPLE_DOTS * 3);
  const seeds = new Float32Array(RIPPLE_DOTS);
  for (let i = 0; i < RIPPLE_DOTS; i++) {
    const a = (i / RIPPLE_DOTS) * Math.PI * 2;
    pos[i * 3] = Math.cos(a);
    pos[i * 3 + 1] = Math.sin(a);
    pos[i * 3 + 2] = 0;
    seeds[i] = Math.random();
  }
  const geo = new THREE.BufferGeometry();
  geo.setAttribute("position", new THREE.BufferAttribute(pos, 3));
  geo.setAttribute("aSeed", new THREE.BufferAttribute(seeds, 1));
  return geo;
}

export function MicRipples() {
  const group = useRef<THREE.Group>(null);
  const ripples = useRef<Array<{ mesh: THREE.Points; age: number }>>([]);
  const lastSpawn = useRef(0);
  const geo = useMemo(makeRippleGeometry, []);

  useFrame((state, delta) => {
    const s = useHolo.getState();
    const g = group.current;
    if (!g) return;

    // AUDIT §38 — ripples thin out on low tiers (ring shape stays legible)
    geo.setDrawRange(0, Math.max(16, Math.floor(RIPPLE_DOTS * QUALITY_SCALE[s.qualityTier].ripples)));

    const listening = s.phase === "LISTENING";
    // spawn rate ∝ wake RMS (faster when louder)
    const interval = listening ? Math.max(0.25, 1.2 - s.wake.rms * 4) : Infinity;
    if (listening && state.clock.elapsedTime - lastSpawn.current > interval && ripples.current.length < MAX_RIPPLES) {
      lastSpawn.current = state.clock.elapsedTime;
      const mat = new THREE.ShaderMaterial({
        vertexShader: rippleVertex,
        fragmentShader: rippleFragment,
        uniforms: {
          uColor: { value: new THREE.Color(PERSONA_THEME[s.persona].primary) },
          uOpacity: { value: 0.65 },
          uSize: { value: 3.2 },
        },
        transparent: true,
        depthWrite: false,
        blending: THREE.AdditiveBlending,
      });
      const points = new THREE.Points(geo, mat);
      points.rotation.x = Math.PI / 2;
      g.add(points);
      ripples.current.push({ mesh: points, age: 0 });
    }

    // advance + cull
    for (let i = ripples.current.length - 1; i >= 0; i--) {
      const r = ripples.current[i];
      r.age += delta;
      const sc = 1.2 + r.age * 2.2;
      r.mesh.scale.setScalar(sc);
      const u = (r.mesh.material as THREE.ShaderMaterial).uniforms;
      u.uOpacity.value = Math.max(0, 0.65 * (1 - r.age / 1.4));
      // dots grow slightly as the ripple spreads — energy dispersing
      u.uSize.value = 3.2 + r.age * 1.6;
      if (r.age > 1.4) {
        g.remove(r.mesh);
        (r.mesh.material as THREE.Material).dispose();
        ripples.current.splice(i, 1);
      }
    }
  });

  return <group ref={group} />;
}
