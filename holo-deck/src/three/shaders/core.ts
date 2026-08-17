// HOLO-DECK core shaders v3 — POINTS sphere + fresnel + INTERACTION (§P1).
// ~3000 additive points; per-point fresnel rim from the sphere normal.
//
// Existing:
//   uSpike   = zero_two spiky displacement
//   uImplode = persona-switch implode→explode envelope (0→1→0 over 600ms)
//   uContract= listening contraction
//
// P1 interactive additions:
//   uPointer      (vec3)  local-space hit point under the cursor
//   uHover        (0-1)   hover repel strength (lerped in JS)
//   uRippleStart  (float) uTime when the ripple fired; -1 = idle
//   uRippleOrigin (vec3)  ripple epicentre (unit direction)
//   uRippleColor  (vec3)  ripple tint (cyan click / red barge-in)
//   uThink        (0-1)   thinking swirl strength
//   uColorA/uColorB (vec3) persona morph endpoints (violet ↔ pink)
//   uMorph        (0-1)   persona morph blend
export const coreVertex = /* glsl */ `
uniform float uTime;
uniform float uAudio;     // 0-1 audio_level
uniform float uSpin;      // mode speed multiplier
uniform float uSpike;     // persona spikiness (zero_two)
uniform float uImplode;   // persona morph envelope 0-1
uniform float uContract;  // listening contraction (0.9..1)
uniform float uBreath;    // idle breathing scale
uniform float uSize;      // base point size
// P1 interaction
uniform vec3  uPointer;
uniform float uHover;
uniform float uRippleStart;
uniform vec3  uRippleOrigin;
uniform float uThink;
attribute float aSeed;
varying float vFres;
varying float vSeed;
varying float vRipple;    // ripple wave intensity → fragment tint

// cheap 3D hash noise (1 octave — GPU budget)
float hash(vec3 p) {
  p = fract(p * 0.3183099 + 0.1);
  p *= 17.0;
  return fract(p.x * p.y * p.z * (p.x + p.y + p.z));
}
float noise(vec3 x) {
  vec3 i = floor(x);
  vec3 f = fract(x);
  f = f * f * (3.0 - 2.0 * f);
  return mix(
    mix(mix(hash(i), hash(i + vec3(1,0,0)), f.x),
        mix(hash(i + vec3(0,1,0)), hash(i + vec3(1,1,0)), f.x), f.y),
    mix(mix(hash(i + vec3(0,0,1)), hash(i + vec3(1,0,1)), f.x),
        mix(hash(i + vec3(0,1,1)), hash(i + vec3(1,1,1)), f.x), f.y),
    f.z);
}

void main() {
  vec3 n = normalize(position);
  float t = uTime * (0.25 + 0.5 * uSpin);

  // organic displacement + audio punch
  float nz = noise(n * 2.6 + t);
  // spiky persona layer — sharper, higher frequency, squared for spikes
  float sp = noise(n * 5.2 + t * 1.4);
  float disp = 0.05 * nz * (0.6 + 0.8 * uSpin)
             + uSpike * 0.17 * sp * sp
             + uAudio * 0.13 * nz;

  // P1: hover repel — push dots away from the cursor hit point
  float hd = distance(n, normalize(uPointer));
  disp += uHover * smoothstep(0.45, 0.0, hd) * 0.18;

  // P1: click / barge-in ripple — a wave radiating from the origin
  vRipple = 0.0;
  float rt = uTime - uRippleStart;
  if (uRippleStart >= 0.0 && rt > 0.0 && rt < 2.0) {
    float rd = acos(clamp(dot(n, normalize(uRippleOrigin)), -1.0, 1.0));
    float wave = exp(-pow(rd - rt * 1.2, 2.0) * 60.0);
    float env = 1.0 - rt / 2.0;
    disp += wave * 0.22 * env;
    vRipple = wave * env;
  }

  // P1: voice pulse — she breathes when she talks
  disp *= 1.0 + uAudio * 0.10 * sin(uTime * 10.0 + aSeed * 6.2831);

  float r = 1.0 + disp;
  r *= uBreath;
  r *= mix(1.0, 1.0 - 0.05, uContract);   // listening contraction
  r *= mix(1.0, 0.04, uImplode);          // implode→explode on persona switch

  vec3 pos = n * r;

  // P1: thinking swirl — differential Y-rotation (twist) scaled by uThink
  float swirl = uThink * (uTime * 1.8 + n.y * 2.0);
  float ca = cos(swirl), sa = sin(swirl);
  pos = vec3(pos.x * ca + pos.z * sa, pos.y, -pos.x * sa + pos.z * ca);

  vec4 mv = modelViewMatrix * vec4(pos, 1.0);
  vec3 viewDir = normalize(-mv.xyz);
  vec3 nrm = normalize(normalMatrix * n);
  vFres = pow(1.0 - max(dot(nrm, viewDir), 0.0), 1.7);
  vSeed = aSeed;

  gl_Position = projectionMatrix * mv;
  gl_PointSize = uSize * (1.0 + vFres * 1.6 + uAudio * 1.2 + vRipple * 1.5) * (5.7 / -mv.z);
}
`;

export const coreFragment = /* glsl */ `
uniform vec3 uColor;      // persona primary (legacy)
uniform vec3 uColorHi;    // persona highlight
uniform vec3 uColorA;     // P1 morph endpoint A (violet)
uniform vec3 uColorB;     // P1 morph endpoint B (pink)
uniform float uMorph;     // P1 persona morph blend 0-1
uniform vec3 uRippleColor;// P1 ripple tint
uniform float uHueShift;  // P5 emotion hue rotation (radians, ±~2.2)
uniform float uGlow;      // P5 emotion brightness boost (0-1)
uniform float uAudio;
uniform float uDim;
varying float vFres;
varying float vSeed;
varying float vRipple;

// Rodrigues hue rotation around the grey axis — cheap, no HSV round-trip
vec3 hueShift(vec3 color, float a) {
  const vec3 k = vec3(0.57735);
  float c = cos(a), s = sin(a);
  return color * c + cross(k, color) * s + k * dot(k, color) * (1.0 - c);
}

void main() {
  vec2 c = gl_PointCoord - 0.5;
  float d = length(c);
  if (d > 0.5) discard;
  float soft = smoothstep(0.5, 0.1, d);

  // P1: persona morph drives the base colour (violet ↔ pink)
  vec3 base = mix(uColorA, uColorB, uMorph);
  // P5: emotion rotates the hue around the persona base
  base = hueShift(base, uHueShift);

  // fresnel rim = fake glow (no bloom pass)
  vec3 col = mix(base * 0.4, uColorHi, vFres);
  col += base * uAudio * 0.5;
  col += base * uGlow * 0.35;          // P5: emotion brightness
  col += uRippleColor * vRipple;   // click / barge-in shockwave tint

  float alpha = soft * (0.22 + 0.78 * vFres) * uDim;
  gl_FragColor = vec4(col, alpha);
}
`;
