/**
 * TWO UNIVERSES ENGINE (P8b — v2 FILM-GRADE) — rebuilt from galaxy-sim math.
 *
 * Reference research (mysimulator.uk/galaxy, codegiz, dgreenheck webgpu-galaxy):
 *  • DENSITY is the look: 10-30k pts/universe, additive blending stacks
 *    overlapping points into white-hot cores — that's the film glow.
 *  • Log-spiral: branchAngle + r·SPIN, power-biased scatter (RAND_POWER 3)
 *    hugs points to arms; bulge = random ball; halo = faint outer scatter.
 *  • Color: warm bright core → cool persona-colored arms (density gradient),
 *    dense arm regions brighter than sparse (sparsityFactor).
 *  • Layering (Territory/Iron-Man): core glow sprites + arms + dust + rings
 *    + bridge + starfield — every layer carries meaning.
 */
import * as THREE from "three";

export const UNIVERSE_COLORS = {
  // P13: OLD LOOK RESTORED — the original P1 Living Field palette.
  // Moonlight = the ambient blue of her ring (#7DD3FC); Zero Two = red of love (#F87171).
  moonlight: new THREE.Color("#7DD3FC"),
  zero_two: new THREE.Color("#F87171"),
} as const;

// P13: cores now persona-TINTED (soft hi), not white-hot — the film v3 wash
// merged both universes into near-white. Soft glow cores read as "her".
export const CORE_COLORS = {
  moonlight: new THREE.Color("#BAE6FD"),
  zero_two: new THREE.Color("#FECACA"),
} as const;

// P13: per-persona life rhythm from the ORIGINAL build (Core.tsx PERSONA_THEME).
export const PERSONA_RHYTHM = {
  moonlight: { motion: 1.0, breathHz: 0.16 },
  zero_two: { motion: 1.5, breathHz: 0.24 },
} as const;

export type ShapeIdx = 0 | 1 | 2 | 3;
export const SHAPE_NAMES = ["SPHERE", "SPIRAL", "CONSTELLATION", "WAVE"] as const;

export type ShapeFn = (i: number, n: number, seed: number) => [number, number, number];

const hash = (x: number) => {
  const s = Math.sin(x * 127.1 + 311.7) * 43758.5453;
  return s - Math.floor(s);
};

// ── aPos0 SPHERE — fibonacci (restored core) ────────────────────────────────
const fibSphere: ShapeFn = (i, n) => {
  const y = 1 - (i / (n - 1)) * 2;
  const rad = Math.sqrt(Math.max(0, 1 - y * y));
  const th = Math.PI * (3 - Math.sqrt(5)) * i;
  return [Math.cos(th) * rad, y, Math.sin(th) * rad];
};

// ── aPos1 SPIRAL — proper log-spiral galaxy (research formula) ─────────────
// arm structure: branchAngle + r·SPIN; scatter power-biased toward the arm
// (RAND_POWER=3); 18% bulge (random ball), 12% halo (faint far scatter).
const spiralGalaxy = (arms: number, wild: boolean): ShapeFn => (i, n, seed) => {
  const SPIN = wild ? 2.6 : 2.1;
  const RANDOMNESS = wild ? 0.42 : 0.24;
  const RADIUS = 1.35;
  const RAND_POWER = wild ? 2 : 3;
  if (i < n * 0.18) {
    // central bulge — dense random ball (smaller y for a lens shape)
    const u = hash(i * 3.7);
    const v = hash(i * 7.1);
    const w = hash(i * 11.3);
    const r = Math.pow(u, 0.6) * 0.22;
    const th = v * Math.PI * 2;
    const ph = Math.acos(2 * w - 1);
    return [r * Math.sin(ph) * Math.cos(th), r * Math.cos(ph) * 0.55, r * Math.sin(ph) * Math.sin(th)];
  }
  const j = i - n * 0.18;
  const m = n * 0.82;
  const r = Math.sqrt(hash(j * 5.3 + seed * 91)) * RADIUS; // sqrt for even area
  const branchAngle = ((j % arms) / arms) * Math.PI * 2;
  const spinAngle = r * SPIN;
  // power-biased scatter: hugs the arm, grows with radius
  const scatter = () => Math.pow(hash(j * 13.7 + Math.floor(Math.random() * 0) + i), RAND_POWER) * (hash(j * 3.1) < 0.5 ? 1 : -1) * RANDOMNESS * r;
  return [
    Math.cos(branchAngle + spinAngle) * r + scatter(),
    scatter() * (wild ? 0.55 : 0.4),
    Math.sin(branchAngle + spinAngle) * r + scatter(),
  ];
};

// ── aPos3 WAVE — flowing field ──────────────────────────────────────────────
const waveField: ShapeFn = (i, n, seed) => {
  const r = Math.sqrt(i / n) * 1.3;
  const a = Math.PI * 2 * seed;
  const y = Math.sin(r * Math.PI * 3) * 0.2 * (0.3 + r);
  return [Math.cos(a) * r, y, Math.sin(a) * r];
};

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

// ─── the morph shader — v2: radial color gradient + density glow ─────────────
// Color in-vertex: warm core → cool edge (r-based mix), brightened by density
// (distance from the arm center approximated by aSize — dense dots are bigger).
export const GALAXY_VERT = `
attribute vec3 aPos0; attribute vec3 aPos1; attribute vec3 aPos2; attribute vec3 aPos3;
attribute float aPhase; attribute float aSize; attribute float aCluster;
attribute vec3 aColor;          // cluster hue (§2.1)
attribute float aDensity;       // 0 sparse..1 dense (arm-center closeness)
uniform vec4 uShapeW;
uniform float uTime;
uniform float uBreath;
uniform float uBreathRate;
uniform float uAudio;
uniform vec2 uPointer;
uniform float uHover;
uniform float uListen;
uniform float uThink;
uniform float uSpeak;
uniform float uRipple;
uniform vec3 uRippleOrigin;
uniform float uSrs;
uniform float uCur;
uniform float uScale;
uniform float uSleep;   // 0..1 — dissolve into a resting constellation
uniform float uCnf;      // confidence → core brightness
uniform float uEnergy;   // P11c: energy → breathing intensity (speed of life)
uniform float uWarmth;   // P11c: warmth → hue shift toward gold
uniform float uLegacy;    // P13: 1 = ORIGINAL v1 look — v1 point size (no core/density inflation)
uniform vec3 uPersona;          // arm hue
uniform vec3 uCore;             // hot core color
uniform float uHalo;            // 0..1 — constellation/sphere bias to cluster hues
varying vec3 vColor; varying float vTwinkle; varying float vGlow; varying float vFres; varying float vDepth;

void main() {
  vec3 p = aPos0 * uShapeW.x + aPos1 * uShapeW.y + aPos2 * uShapeW.z + aPos3 * uShapeW.w;
  p *= mix(1.0, 0.82, uSrs * 0.5);
  p.x += uCur * 0.12 * p.z;
  p.y -= uCur * 0.06 * abs(p.x);
  // P11c: energy scales the breathing amplitude — she breathes faster and
  // deeper when energized, faint and slow when drained (DREAM: EMOTION).
  float breathAmp = uBreath * (0.35 + 0.65 * uEnergy);
  float br = 1.0 + breathAmp * sin(uTime * uBreathRate * (0.6 + 0.4 * uEnergy) + aPhase * 6.28318);
  p *= br;
  p *= 1.0 + uAudio * 0.14 * (0.6 + 0.4 * sin(aPhase * 6.28318 + uTime * 18.0));
  if (uListen > 0.01) {
    vec2 toC = uPointer - p.xy;
    p.xy += toC * uListen * 0.18;
    p *= mix(1.0, 0.88, uListen);
  }
  if (uThink > 0.01) {
    float ang = uThink * (uTime * 0.8 + aPhase * 4.0);
    float c = cos(ang), s = sin(ang);
    p.xz = mat2(c, -s, s, c) * p.xz;
  }
  if (uSpeak > 0.01) {
    // cheap voice pulse: one sin per dot, phase-offset — reads as rolling
    // waves without the radial sin(d*4) cost
    p *= 1.0 + uSpeak * 0.05 * sin(aPhase * 6.28318 - uTime * 6.0);
  }
  if (uRipple > 0.001) {
    float d = distance(p, uRippleOrigin);
    float shell = 1.0 - smoothstep(0.0, 0.55, abs(d - uRipple * 2.2));
    p += normalize(p - uRippleOrigin + 0.0001) * shell * 0.35;
  }
  if (uHover > 0.01) {
    vec2 d2 = p.xy - uPointer;
    float dist = length(d2);
    float repel = (1.0 - smoothstep(0.0, 1.6, dist)) * uHover;
    p.xy += normalize(d2 + 0.0001) * repel * 0.9;
  }
  // THE DREAM — SLEEP: dissolve toward the constellation homes (a sky at
  // rest), staggered per-dot, still breathing faintly. WAKE = reverse.
  if (uSleep > 0.001) {
    vec3 sky = aPos2;                        // constellation graph home
    float settle = uSleep * (0.55 + 0.45 * aPhase); // staggered drift
    p = mix(p, sky * 1.15, settle);
  }

  p *= uScale;

  // ── P13: FRESNEL RIM (from the original P1 core shader) — view-facing
  // factor: front dots bright, edge-of-sphere dots glow (the soft halo rim
  // of a living field in a dark void), back dots dim. No postprocessing.
  vec3 nrm = normalize(p + 0.0001);
  vec4 mvP = modelViewMatrix * vec4(p, 1.0);
  vec3 viewDir = normalize(-mvP.xyz);
  // approximate normal in view space: rotate the object normal by the model
  // rotation (spin is around Y; this is cheap and reads correctly)
  vec3 nView = normalize((modelViewMatrix * vec4(nrm, 0.0)).xyz);
  vFres = 1.0 - abs(dot(nView, viewDir));          // 0 center .. 1 rim
  vFres = pow(vFres, 1.6);                          // tighten the rim band

  // ── COLOR: radial gradient — soft persona core → persona arms; dense = brighter
  float r = length(p);
  float coreMix = smoothstep(0.55, 0.0, r);        // 1 at center, 0 at edge
  vec3 armCol = mix(uPersona, aColor, uHalo);      // cluster hues in graph modes
  // P11c: warmth leans the whole field toward gold — the color of comfort
  // (DREAM: "the color of comfort"). Lerp inside the ramp, not a flat tint.
  armCol = mix(armCol, armCol * vec3(1.0, 0.88, 0.62) + vec3(0.05, 0.03, 0.0) * uWarmth, uWarmth * 0.5);
  // P13: core tint mix capped — keep the PERSONA hue dominant (old look),
  // never wash to white. Confidence brightens, it does not bleach.
  vec3 colFilm = mix(armCol, uCore, min(0.62, coreMix * (0.55 + uCnf * 0.35)));
  // P13: rim adds the persona's hi tone — soft glow halo at the silhouette
  colFilm = mix(colFilm, uCore, vFres * 0.35);
  // P13 LEGACY: the ORIGINAL v1 had NO uCore — dot color was purely
  // uPersona mixed with cluster hues (45%). uCore is the film's near-white
  // heart; mixing it 62% into core dots is what pins legacy centers to 255.
  vec3 colLegacy = mix(uPersona, aColor, 0.45);
  vColor = mix(colFilm, colLegacy, uLegacy);

  float plen = max(0.0001, length(p));
  vGlow = aDensity * (0.35 + 0.65 * coreMix) + coreMix * (0.4 + uCnf * 0.6) + vFres * 0.30;
  vec4 mv = modelViewMatrix * vec4(p, 1.0);
  vDepth = -mv.z;  // P13: v1's depth for the legacy coreBoost
  vTwinkle = 0.5 + 0.5 * sin(uTime * 2.0 + aPhase * 6.28318);
  // P13: LEGACY uses v1's plain size — the film's coreMix/density inflation is
  // what stacks 30+ fat sprites per center pixel and pins the cores white.
  float sizeMul = mix(1.0 + aDensity * 0.9 + coreMix * 1.2 + vFres * 0.6, 1.0, uLegacy); // P13: v1 point sizes verbatim
  gl_PointSize = aSize * sizeMul * (300.0 / max(0.1, -mv.z));
  gl_Position = projectionMatrix * mv;
}`;

export const GALAXY_FRAG = `
uniform float uHumor;
uniform float uCnf;
uniform float uDim;
uniform float uOpacity;
uniform float uLegacy;
varying vec3 vColor; varying float vTwinkle; varying float vGlow; varying float vFres; varying float vDepth;

void main() {
  vec2 uv = gl_PointCoord - 0.5;
  float d = length(uv);
  if (d > 0.5) discard;
  float glow = pow(smoothstep(0.5, 0.0, d), 2.2);
  float tw = mix(0.72, 1.0, step(1.0 - uHumor, vTwinkle));
  // P13: LEGACY restores the v1 alpha + color gain. v1's coreBoost keyed on
  // DEPTH (smoothstep(28,8) ≈ 0.66 at our camera → boost ~1.12); today's
  // vGlow clamp pushed it to 1.25 and bleached the cores. Use v1's formula.
  float coreBoostV1 = mix(1.0, 1.35, uCnf * smoothstep(28.0, 8.0, vDepth));
  float coreBoostFilm = mix(1.0, 1.35, uCnf * clamp(vGlow, 0.0, 1.0));
  float coreBoost = mix(coreBoostFilm, coreBoostV1, uLegacy);
  float aV1 = glow * (0.32 + 0.5 * tw) * uOpacity * (1.0 - uDim) * coreBoost;
  float aFilm = glow * (0.30 + 0.62 * tw) * uOpacity * (1.0 - uDim) * (0.55 + vGlow * 0.75) * (0.75 + vFres * 0.45);
  float a = mix(aFilm, aV1, uLegacy);
  vec3 col = mix(vColor * (0.55 + glow * 1.05 + vFres * 0.25), vColor * (0.5 + glow * 0.9), uLegacy);
  gl_FragColor = vec4(col, a);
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
  uEnergy: { value: number };   // P11c
  uWarmth: { value: number };   // P11c
  uScale: { value: number };
  uPersona: { value: THREE.Color };
  uCore: { value: THREE.Color };
  uHalo: { value: number };
  uSleep: { value: number };
  uHumor: { value: number };
  uCnf: { value: number };
  uDim: { value: number };
  uOpacity: { value: number };
  uLegacy: { value: number };
}

export function makeUniverseUniforms(personaColor: THREE.Color, coreColor: THREE.Color): UniverseUniforms {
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
    uEnergy: { value: 0.5 },   // P11c
    uWarmth: { value: 0.6 },   // P11c
    uScale: { value: 1 },
    uPersona: { value: personaColor.clone() },
    uCore: { value: coreColor.clone() },
    uHalo: { value: 0 },
    uSleep: { value: 0 },
    uHumor: { value: 0.2 },
    uCnf: { value: 0.5 },
    uDim: { value: 0 },
    uOpacity: { value: 0.9 },
    uLegacy: { value: 0 },   // P13: 0 = film look, 1 = ORIGINAL v1 look
  };
}

export function shapeWeightsMorph(
  from: THREE.Vector4,
  to: ShapeIdx,
  k: number,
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
