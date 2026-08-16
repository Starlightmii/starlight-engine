// HOLO-DECK core shaders v2 — POINTS sphere + fresnel (§1).
// ~3000 additive points; per-point fresnel rim from the sphere normal.
// uSpike  = zero_two spiky displacement
// uImplode = persona-switch implode→explode envelope (0→1→0 over 600ms)
// uContract = listening contraction
export const coreVertex = /* glsl */ `
uniform float uTime;
uniform float uAudio;     // 0-1 audio_level
uniform float uSpin;      // mode speed multiplier
uniform float uSpike;     // persona spikiness (zero_two)
uniform float uImplode;   // persona morph envelope 0-1
uniform float uContract;  // listening contraction (0.9..1)
uniform float uBreath;    // idle breathing scale
uniform float uSize;      // base point size
attribute float aSeed;
varying float vFres;
varying float vSeed;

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

  float r = 1.0 + disp;
  r *= uBreath;
  r *= uContract;
  r *= mix(1.0, 0.04, uImplode);   // implode→explode on persona switch

  vec3 pos = n * r;
  vec4 mv = modelViewMatrix * vec4(pos, 1.0);
  vec3 viewDir = normalize(-mv.xyz);
  vec3 nrm = normalize(normalMatrix * n);
  vFres = pow(1.0 - max(dot(nrm, viewDir), 0.0), 1.7);
  vSeed = aSeed;

  gl_Position = projectionMatrix * mv;
  gl_PointSize = uSize * (1.0 + vFres * 1.6 + uAudio * 1.2) * (5.7 / -mv.z);
}
`;

export const coreFragment = /* glsl */ `
uniform vec3 uColor;      // persona primary
uniform vec3 uColorHi;    // persona highlight
uniform float uAudio;
uniform float uDim;
varying float vFres;
varying float vSeed;

void main() {
  vec2 c = gl_PointCoord - 0.5;
  float d = length(c);
  if (d > 0.5) discard;
  float soft = smoothstep(0.5, 0.1, d);

  // fresnel rim = fake glow (no bloom pass)
  vec3 col = mix(uColor * 0.4, uColorHi, vFres);
  col += uColor * uAudio * 0.5;

  float alpha = soft * (0.22 + 0.78 * vFres) * uDim;
  gl_FragColor = vec4(col, alpha);
}
`;
