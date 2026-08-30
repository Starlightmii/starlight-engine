/**
 * TWO UNIVERSES ENGINE (P8b) — Moonlight + Zero Two as living dot-galaxies.
 *
 * One THREE.Points per persona (1 draw call each), morphing between FOUR
 * shape targets via a single vertex shader: pos = Σ aPosI * uShapeW[I].
 *   aPos0 SPHERE  — the restored fibonacci dotted core (P2 math)
 *   aPos1 SPIRAL  — log-spiral galaxy (3 symmetric arms / 2 wild arms)
 *   aPos2 CONSTEL — force-layout knowledge graph (computed once, §8 data)
 *   aPos3 WAVE    — flowing horizontal field
 *
 * All motion in the shader (breath/audio/repel/ripple/listen-contract/think-
 * swirl) — zero per-frame CPU per particle, zero allocations. CPU only
 * writes small uniforms + the morph weight vector.
 *
 * Binary-star layout: Moonlight orbits left of center, Zero Two right,
 * joined by a shared-memory edge bundle. GLOBAL view = both visible.
 */
import * as THREE from "three";

export const UNIVERSE_COLORS = {
  moonlight: new THREE.Color("#C4B5FD"),
  zero_two: new THREE.Color("#F472B6"),
} as const;

export type ShapeIdx = 0 | 1 | 2 | 3;
export const SHAPE_NAMES = ["SPHERE", "SPIRAL", "CONSTELLATION", "WAVE"] as const;

// ─── shape target generators (unit-ish space; engine scales/offsets) ────────
export type ShapeFn = (i: number, n: number, seed: number) => [number, number, number];

const fibSphere: ShapeFn = (i, n) => {
  const y = 1 - (i / (n - 1)) * 2;
  const rad = Math.sqrt(Math.max(0, 1 - y * y));
  const th = Math.PI * (3 - Math.sqrt(5)) * i;
  return [Math.cos(th) * rad, y, Math.sin(th) * rad];
};

const spiralGalaxy = (arms: number, wild: boolean): ShapeFn => (i, n, seed) => {
  if (i < n * 0.18) {
    // central bulge
    const u = i / (n * 0.18);
    const y = 1 - u * 2;
    const r = Math.sqrt(Math.max(0, 1 - y * y));
    const th = seed * Math.PI * 2 + i * 0.618;
    return [Math.cos(th) * r * 0.32, y * 0.26, Math.sin(th) * r * 0.32];
  }
  const j = i - n * 0.18;
  const m = n * 0.82;
  const arm = j % arms;
  const t = j / m; // 0..1 along the arm
  const r = 0.2 + t * 1.05;
  const a = (arm / arms) * Math.PI * 2 + r * (wild ? 4.2 : 3.6) + (wild ? (seed - 0.5) * 0.5 : seed * 0.18);
  const jitterR = (seed - 0.5) * (wild ? 0.22 : 0.1);
  const y = (Math.sin(seed * 91.7) - 0.5) * (wild ? 0.2 : 0.13) * (1.15 - r);
  return [Math.cos(a) * (r + jitterR), y, Math.sin(a) * (r + jitterR)];
};

const waveField: ShapeFn = (i, n, seed) => {
  const r = Math.sqrt(i / n) * 1.15;
  const a = Math.PI * 2 * seed;
  const y = Math.sin(r * Math.PI * 3) * 0.22 * (0.3 + r);
  return [Math.cos(a) * r, y, Math.sin(a) * r];
};

// constellation target is data-driven; filled at build from the graph layout
export const constellationShape = (layout: Float32Array): ShapeFn => (i, n) => {
  const i3 = (i % (layout.length / 3)) * 3;
  return [layout[i3], layout[i3 + 1], layout[i3 + 2]];
};

export function buildShapeTargets(
  n: number,
  layout: Float32Array,
  seeds: Float32Array,
  persona: "moonlight" | "zero_two",
): Float32Array[] {
  const spiral = persona === "moonlight" ? spiralGalaxy(3, false) : spiralGalaxy(2, true);
  const targets: ShapeFn[] = [fibSphere, spiral, constellationShape(layout), waveField];
  return targets.map((fn) => {
    const arr = new Float32Array(n * 3);
    for (let i = 0; i < n; i++) {
      const [x, y, z] = fn(i, n, seeds[i]);
      arr[i * 3] = x; arr[i * 3 + 1] = y; arr[i * 3 + 2] = z;
    }
    return arr;
  });
}

// ─── the morph shader (all motion on the GPU) ───────────────────────────────
export const GALAXY_VERT = `
attribute vec3 aPos0; attribute vec3 aPos1; attribute vec3 aPos2; attribute vec3 aPos3;
attribute float aPhase; attribute float aSize; attribute float aCluster; attribute vec3 aColor;
uniform vec4 uShapeW;      // morph weights (sum ≈ 1)
uniform float uTime;
uniform float uBreath;     // breath amplitude
uniform float uBreathRate;
uniform float uAudio;       // 0..1 voice pulse
uniform vec2 uPointer;     // hover point (universe space, XY)
uniform float uHover;       // 0..1 hover strength
uniform float uListen;     // LISTENING inward contract 0..1
uniform float uThink;      // THINKING swirl 0..1
uniform float uSpeak;       // SPEAKING outward pulse 0..1
uniform float uRipple;      // ripple progress 0..1 (0 = off)
uniform vec3 uRippleOrigin;
uniform float uSrs;         // seriousness → topology tightness
uniform float uCur;         // curiosity → asymmetric tilt
uniform float uScale;       // universe scale
varying vec3 vColor; varying float vTwinkle; varying float vDepth;

void main() {
  // ── morph: weighted blend of the four targets ──
  vec3 p = aPos0 * uShapeW.x + aPos1 * uShapeW.y + aPos2 * uShapeW.z + aPos3 * uShapeW.w;

  // topology tightness (seriousness pulls everything toward the shell)
  p *= mix(1.0, 0.82, uSrs * 0.5);

  // asymmetric curiosity tilt (she leans toward what interests her)
  p.x += uCur * 0.12 * p.z;
  p.y -= uCur * 0.06 * abs(p.x);

  // ── breath (global, phase-offset per dot) ──
  float br = 1.0 + uBreath * sin(uTime * uBreathRate + aPhase * 6.28318);
  p *= br;

  // ── audio pulse (speaking): radial push synced to voice ──
  float plen = length(p) + 0.0001;
  p *= 1.0 + uAudio * 0.14 * (0.6 + 0.4 * sin(aPhase * 6.28318 + uTime * 18.0));

  // ── LISTENING inward contract (focus region around the pointer) ──
  if (uListen > 0.01) {
    vec2 toC = uPointer - p.xy;
    p.xy += toC * uListen * 0.18;
    p *= mix(1.0, 0.88, uListen);
  }

  // ── THINKING swirl (orbits around the Y axis) ──
  if (uThink > 0.01) {
    float ang = uThink * (0.6 + 0.4 * sin(aPhase * 12.0)) * (uTime * 0.8 + aPhase * 4.0);
    float c = cos(ang), s = sin(ang);
    p.xz = mat2(c, -s, s, c) * p.xz;
  }

  // ── SPEAKING outward wave pulses ──
  if (uSpeak > 0.01) {
    float d = length(p);
    float w = sin(d * 4.0 - uTime * 6.0);
    p *= 1.0 + uSpeak * 0.05 * w;
  }

  // ── click ripple (expanding shell from uRippleOrigin) ──
  if (uRipple > 0.001) {
    float d = distance(p, uRippleOrigin);
    float shell = 1.0 - smoothstep(0.0, 0.55, abs(d - uRipple * 2.2));
    p += normalize(p - uRippleOrigin + 0.0001) * shell * 0.35;
  }

  // ── hover repel ──
  if (uHover > 0.01) {
    vec2 d2 = p.xy - uPointer;
    float dist = length(d2);
    float repel = (1.0 - smoothstep(0.0, 1.6, dist)) * uHover;
    p.xy += normalize(d2 + 0.0001) * repel * 0.9;
  }

  p *= uScale;
  vec4 mv = modelViewMatrix * vec4(p, 1.0);
  vDepth = -mv.z;
  vColor = aColor;
  vTwinkle = 0.5 + 0.5 * sin(uTime * 2.0 + aPhase * 6.28318);
  gl_PointSize = aSize * (300.0 / max(0.1, vDepth));
  gl_Position = projectionMatrix * mv;
}`;

export const GALAXY_FRAG = `
uniform vec3 uPersona;     // persona hue
uniform float uHumor;      // twinkle density
uniform float uCnf;        // core brightness
uniform float uDim;        // global dim (offline / warp)
uniform float uOpacity;
varying vec3 vColor; varying float vTwinkle; varying float vDepth;

void main() {
  vec2 uv = gl_PointCoord - 0.5;
  float d = length(uv);
  if (d > 0.5) discard;
  float glow = pow(smoothstep(0.5, 0.0, d), 2.2);
  // per-cluster hue mixed with the persona hue
  vec3 col = mix(uPersona, vColor, 0.45);
  // twinkle: humor raises the density of bright flickers
  float tw = mix(0.75, 1.0, step(1.0 - uHumor, vTwinkle));
  // confidence brightens the core region
  float coreBoost = mix(1.0, 1.35, uCnf * smoothstep(28.0, 8.0, vDepth));
  float a = glow * (0.32 + 0.5 * tw) * uOpacity * (1.0 - uDim) * coreBoost;
  gl_FragColor = vec4(col * (0.5 + glow * 0.9), a);
}`;

export interface UniverseUniforms {
  uShapeW: { value: THREE.Vector4 };
  uTime: { value: number };
  uBreath: { value: number };
  uBreathRate: { value: number };
  uAudio: { value: number };
  uPointer: { value: THREE.Vector2 };
  uHover: { value: number };
  uListen: { value: number };
  uThink: { value: number };
  uSpeak: { value: number };
  uRipple: { value: number };
  uRippleOrigin: { value: THREE.Vector3 };
  uSrs: { value: number };
  uCur: { value: number };
  uScale: { value: number };
  uPersona: { value: THREE.Color };
  uHumor: { value: number };
  uCnf: { value: number };
  uDim: { value: number };
  uOpacity: { value: number };
}

export function makeUniverseUniforms(personaColor: THREE.Color): UniverseUniforms {
  return {
    uShapeW: { value: new THREE.Vector4(1, 0, 0, 0) },
    uTime: { value: 0 },
    uBreath: { value: 0.045 },
    uBreathRate: { value: 1.4 },
    uAudio: { value: 0 },
    uPointer: { value: new THREE.Vector2(999, 999) },
    uHover: { value: 0 },
    uListen: { value: 0 },
    uThink: { value: 0 },
    uSpeak: { value: 0 },
    uRipple: { value: 0 },
    uRippleOrigin: { value: new THREE.Vector3(0, 0, 0) },
    uSrs: { value: 0 },
    uCur: { value: 0 },
    uScale: { value: 1 },
    uPersona: { value: personaColor.clone() },
    uHumor: { value: 0.2 },
    uCnf: { value: 0.5 },
    uDim: { value: 0 },
    uOpacity: { value: 0.9 },
  };
}

// eased shape-weight morph (CPU: 4 numbers, 900ms ease)
export function shapeWeightsMorph(
  from: THREE.Vector4,
  to: ShapeIdx,
  k: number, // 0..1 eased progress
  out: THREE.Vector4,
) {
  const target = [0, 0, 0, 0];
  target[to] = 1;
  out.set(
    from.x + (target[0] - from.x) * k,
    from.y + (target[1] - from.y) * k,
    from.z + (target[2] - from.z) * k,
    from.w + (target[3] - from.w) * k,
  );
  return out;
}
