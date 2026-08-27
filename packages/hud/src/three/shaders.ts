// HOLO-DECK core shaders — 4000-point fibonacci sphere, fresnel rim (§3).
// No bloom/postprocessing: additive points + fresnel = fake glow.
export const coreVertex = /* glsl */ `
uniform float uTime;
uniform float uMouth;     // 0-1 mouth envelope (derived)
uniform float uSpin;      // phase speed multiplier
uniform float uBreath;    // idle breathing scale
uniform float uSize;      // base point size
uniform float uFlash;     // wake flash 0-1 (100ms)
uniform float uEnergy;    // emotion.energy 0-1 → turbulence agitation
uniform float uListen;    // user's mic level while LISTENING → core leans in
uniform float uMorph;     // BLUEPRINT #6/#61 — persona morph envelope 0-1
// BLUEPRINT #7 — meaningful particles: each phase gets a distinct gesture.
uniform float uVoice;       // SPEAKING → outward voice pulse (mouth-gated) 0-1
uniform float uDraw;        // LISTENING → inward draw (she leans in) 0-1
uniform float uOrbitAngle;  // THINKING → accumulated swirl angle (radians)
attribute float aSeed;
varying float vFres;
varying float vSeed;
varying float vOcc;     // AUDIT §82 — view-facing factor: +1 front, -1 back
varying float vSizeVar; // AUDIT §81 — per-point size/brightness variation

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

  // BLUEPRINT #7 — THINKING → orbit. Differential swirl around Y: equatorial
  // bands rotate fastest, so the field reads as structured processing instead
  // of a uniform spin. uOrbitAngle accumulates only while THINKING (the JS
  // side ramps the velocity in/out), so the swirl spools up and winds down.
  float band = 0.6 + 0.8 * (1.0 - abs(n.y));
  float swirl = uOrbitAngle * band * (0.8 + 0.4 * aSeed);
  float cs = cos(swirl), sn = sin(swirl);
  n = vec3(n.x * cs - n.z * sn, n.y, n.x * sn + n.z * cs);

  float t = uTime * (0.25 + 0.5 * uSpin);

  float nz = noise(n * 2.6 + t);
  // emotion.energy agitates the surface — excited = more turbulence
  float disp = 0.05 * nz * (0.6 + 0.8 * uSpin + 0.9 * uEnergy)
             + uMouth * 0.14 * nz;

  // listening — the core ripples toward your voice (mic RMS)
  disp += uListen * 0.10 * nz * sin(uTime * 7.0 + aSeed * 6.2831);

  // voice pulse — breathes with the mouth envelope
  disp *= 1.0 + uMouth * 0.12 * sin(uTime * 10.0 + aSeed * 6.2831);

  float r = 1.0 + disp;
  r *= uBreath;
  r *= 1.0 + uFlash * 0.12;   // wake flash expansion

  // BLUEPRINT #7 — VOICE → outward pulse. While SPEAKING, the field pushes
  // OUT in mouth-gated waves — her voice visibly radiates from the core.
  // Traveling wave: each seed-band pulses at a slightly different phase so
  // the expansion reads as emission, not inflation.
  r *= 1.0 + uVoice * (0.10 + 0.10 * sin(uTime * 9.0 + aSeed * 6.2831));

  // BLUEPRINT #7 — LISTENING → inward draw. While she listens, the field
  // contracts and tightens toward the center — she leans in to hear you.
  // Higher-seed (outer) points draw in farther so the silhouette visibly
  // gathers. Composes with the existing uListen mic-ripple (which adds
  // surface shimmer on top of the contraction).
  r *= 1.0 - uDraw * (0.06 + 0.10 * smoothstep(0.4, 1.0, aSeed));

  // AUDIT §81 — break the uniform shell: per-point radial jitter + curvature
  // bias so the field stops reading as a perfect dotted sphere.
  r *= 1.0 + 0.035 * (aSeed - 0.5) * 2.0;
  r *= 1.0 + 0.02 * sin(n.y * 9.0 + aSeed * 6.2831);

  // BLUEPRINT #6/#61 — persona MORPH: the outer particles dissolve outward
  // (scatter) while the identity field reforms. uMorph envelope 1→0 over the
  // morph window; higher-seed points scatter farther so the silhouette
  // loosens first, then re-tightens.
  float morphScatter = uMorph * smoothstep(0.3, 0.95, aSeed);
  r *= 1.0 + morphScatter * 0.6;

  vec3 pos = n * r;

  vec4 mv = modelViewMatrix * vec4(pos, 1.0);
  vec3 viewDir = normalize(-mv.xyz);
  vec3 nrm = normalize(normalMatrix * n);
  vFres = pow(1.0 - max(dot(nrm, viewDir), 0.0), 1.7);
  vSeed = aSeed;
  // AUDIT §82 — occlusion cue: view-space normal z (+1 facing you, -1 away)
  vOcc = nrm.z;
  // AUDIT §81 — per-point size variation (deterministic from seed)
  vSizeVar = 0.7 + 0.6 * fract(aSeed * 7.13);

  gl_Position = projectionMatrix * mv;
  gl_PointSize = uSize * (1.0 + vFres * 1.6 + uMouth * 1.2 + uFlash * 1.4) * vSizeVar * (5.7 / -mv.z);
}
`;

export const coreFragment = /* glsl */ `
uniform vec3 uColor;      // persona primary
uniform vec3 uColorHi;    // persona highlight
uniform float uMouth;
uniform float uFlash;
uniform float uDim;
uniform float uHueShift;  // emotion-driven hue rotation (radians)
uniform float uGlow;      // emotion.warmth → overall brightness lift
uniform float uListen;    // user's mic level while LISTENING
uniform float uMorph;     // BLUEPRINT #6/#61 — persona morph envelope 0-1
uniform float uVoice;     // BLUEPRINT #7 — SPEAKING outward pulse 0-1
uniform float uDraw;      // BLUEPRINT #7 — LISTENING inward draw 0-1
varying float vFres;
varying float vSeed;
varying float vOcc;
varying float vSizeVar;

vec3 hueShift(vec3 col, float a) {
  const vec3 k = vec3(0.57735);
  float c = cos(a), s = sin(a);
  return col * c + cross(k, col) * s + k * dot(k, col) * (1.0 - c);
}

void main() {
  vec2 c = gl_PointCoord - 0.5;
  float d = length(c);
  if (d > 0.5) discard;
  float soft = smoothstep(0.5, 0.1, d);

  // AUDIT §82 — fake depth: front points bright, side points dimmer,
  // back points sparse (deterministically culled by seed so the thinning
  // is stable frame-to-frame, not flicker). Keep-probability ramps from
  // ~25% at the far back to ~65% near the silhouette so the back
  // hemisphere reads as thin, not empty.
  float facing = clamp(vOcc * 0.5 + 0.5, 0.0, 1.0);   // 0 back → 1 front
  float keepProb = mix(0.25, 0.65, clamp(facing / 0.28, 0.0, 1.0));
  // soft band (not a hard cut) so points fade, not pop, as the core spins
  float backCull = facing < 0.28 ? 1.0 - smoothstep(keepProb - 0.1, keepProb, vSeed) : 1.0;
  float depthDim = 0.35 + 0.65 * facing;

  vec3 col = mix(uColor * 0.4, uColorHi, vFres);
  col += uColor * uMouth * 0.5;
  col += uColorHi * uFlash * 0.8;   // wake flash brightens
  col += uColor * uListen * 0.35;   // listening glow — she hears you
  // BLUEPRINT #7 — the outward voice pulse carries light with it: the
  // radiating points brighten as they push out (emission, not just motion).
  col += uColorHi * uVoice * 0.30;
  // BLUEPRINT #7 — the inward draw concentrates the glow: gathered points
  // read as attention focusing, so the core brightens slightly as it leans in.
  col *= 1.0 + uDraw * 0.18;
  col = hueShift(col, uHueShift);   // emotion tints the whole core
  col *= 1.0 + uGlow * 0.35;        // warmth lifts brightness
  // BLUEPRINT #6/#61 — morph flare: the field brightens while it reforms,
  // and the scattered outer points (high seed) thin out so the silhouette
  // visibly loosens then re-tightens.
  col *= 1.0 + uMorph * 0.5;
  float morphThin = 1.0 - uMorph * 0.7 * smoothstep(0.3, 0.95, vSeed);
  col *= depthDim;

  float alpha = soft * (0.22 + 0.78 * vFres) * uDim * backCull * morphThin;
  gl_FragColor = vec4(col, alpha);
}
`;

// ring shaders moved to Rings.tsx (P55: dotted orbital rings with their own
// dot shaders — the old traveling-segment line shader was never wired up)
