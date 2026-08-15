// HOLO-DECK shaders — fresnel rim + noise displacement core (§4)
export const coreVertex = /* glsl */ `
uniform float uTime;
uniform float uAudio;      // 0-1 audio_level
uniform float uBreath;     // breathing phase 0-1
uniform float uModeSpin;   // ring-speed-style multiplier for displacement energy
varying vec3 vNormal;
varying vec3 vViewDir;
varying float vNoise;
varying float vWorldY;

// cheap 3D noise (iq-style hash noise, 1 octave — GPU budget §0.3)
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
  vec3 pos = position;
  float n = noise(normal * 2.6 + uTime * (0.25 + 0.5 * uModeSpin));
  vNoise = n;
  vWorldY = position.y;
  // displacement: gentle idle breathing + audio punch
  float disp = 0.045 * n * (0.6 + 0.8 * uModeSpin) + 0.10 * uAudio * n;
  pos += normal * disp;
  vec4 mv = modelViewMatrix * vec4(pos, 1.0);
  vNormal = normalize(normalMatrix * normal);
  vViewDir = normalize(-mv.xyz);
  gl_Position = projectionMatrix * mv;
}
`;

export const coreFragment = /* glsl */ `
uniform vec3 uColor;       // persona primary
uniform vec3 uColorHi;     // persona highlight
uniform float uAudio;
uniform float uDim;        // 1.0 normal, lower when ASCII-pending / dimmed
uniform float uTime;
varying vec3 vNormal;
varying vec3 vViewDir;
varying float vNoise;
varying float vWorldY;

void main() {
  // fresnel rim — the fake-glow core trick (no bloom pass, §0.2)
  float fres = pow(1.0 - max(dot(vNormal, vViewDir), 0.0), 2.2);
  vec3 base = mix(uColor * 0.16, uColor, fres);
  base += uColorHi * vNoise * 0.22;
  base += uColor * uAudio * 0.55;          // pulse with voice

  // holographic scan band — bright latitude line sweeping upward (classic
  // projection-read effect, GMUNK/Westworld). Cheap: 1 smoothstep on vWorldY.
  float scanPos = mod(uTime * 0.45, 2.6) - 1.3;   // -1.3 → 1.3 loop
  float band = 1.0 - smoothstep(0.0, 0.14, abs(vWorldY - scanPos));
  base += uColorHi * band * 0.5;

  float alpha = (0.28 + 0.72 * fres + band * 0.25) * uDim;
  gl_FragColor = vec4(base * uDim, alpha);
}
`;
