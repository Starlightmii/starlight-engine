/**
 * MoodBackdrop — the sky itself feels what she feels.
 *
 * A full-screen shader plane far behind the core. Persona sets the palette;
 * emotion + working style set the MOTION and PATTERN:
 *
 *   calm      — slow drifting nebula (her resting breath)
 *   warm      — rose bloom, gentle heartbeat pulse
 *   playful   — faster swirls + sparkle twinkles (zero_two's natural state)
 *   energetic — quick waves, flickering brightness
 *   sad       — desaturated, dim, drifting DOWN (heavy air)
 *   working   — faint scanlines + drifting data bands (THINKING / tools)
 *
 * One quad, one cheap value-noise shader, additive, depthWrite off.
 * No postprocessing, no extra render targets — same perf budget as before.
 */
import { useMemo } from "react";
import { useFrame } from "@react-three/fiber";
import * as THREE from "three";
import { useHolo } from "../store/holo";
import { PERSONA_THEME } from "./Core";

const vertex = /* glsl */ `
varying vec2 vUv;
void main() {
  vUv = uv;
  gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0);
}
`;

const fragment = /* glsl */ `
uniform vec3 uColA;      // persona primary
uniform vec3 uColB;      // persona secondary
uniform float uTime;
uniform float uCalm;
uniform float uWarm;
uniform float uPlayful;
uniform float uEnergy;
uniform float uSad;
uniform float uWork;
uniform float uDim;
uniform float uPersona;  // 0 = moonlight (aurora/peace), 1 = zero_two (embers/love)
uniform float uNight;    // P65: circadian 0-1 — night stars + aurora lift after dark
varying vec2 vUv;

float hash(vec2 p) {
  return fract(sin(dot(p, vec2(127.1, 311.7))) * 43758.5453123);
}
float noise(vec2 p) {
  vec2 i = floor(p);
  vec2 f = fract(p);
  f = f * f * (3.0 - 2.0 * f);
  float a = hash(i);
  float b = hash(i + vec2(1.0, 0.0));
  float c = hash(i + vec2(0.0, 1.0));
  float d = hash(i + vec2(1.0, 1.0));
  return mix(mix(a, b, f.x), mix(c, d, f.x), f.y);
}
float fbm(vec2 p) {
  float v = 0.0;
  float amp = 0.55;
  for (int i = 0; i < 3; i++) {
    v += amp * noise(p);
    p = p * 2.15 + vec2(3.7, 1.3);
    amp *= 0.5;
  }
  return v;
}

void main() {
  vec2 uv = vUv;
  vec2 c = uv - 0.5;
  float r = length(c);

  // mood-weighted time speed: sad crawls, energetic rushes
  float speed = 0.05 + 0.10 * uCalm + 0.16 * uPlayful + 0.30 * uEnergy + 0.02 * uSad + 0.08 * uWork;
  float t = uTime * speed;

  // sad drifts DOWN (heavy air); everything else drifts up/across
  vec2 drift = vec2(t * 0.6, t * (0.35 - 0.75 * uSad));

  // swirling nebula — playful/energy add rotation
  float ang = (uPlayful * 0.5 + uEnergy * 0.35) * t;
  float ca = cos(ang), sa = sin(ang);
  vec2 sp = mat2(ca, -sa, sa, ca) * c;
  float n = fbm(sp * 3.0 + drift);
  float n2 = fbm(sp * 6.0 - drift * 1.6 + 4.2);

  // base nebula color: primary deep, secondary in the folds
  vec3 col = mix(uColA * 0.5, uColB, n2 * 0.7);
  float nebula = smoothstep(0.35, 0.85, n);

  // warm heartbeat bloom from the center
  float pulse = 0.5 + 0.5 * sin(uTime * (1.2 + uEnergy * 2.5));
  float bloom = smoothstep(0.75, 0.0, r) * uWarm * (0.35 + 0.25 * pulse);

  // playful sparkle twinkles
  float tw = step(0.985, hash(floor(uv * 90.0) + floor(uTime * 2.0)));
  float sparkle = tw * uPlayful * (0.5 + 0.5 * sin(uTime * 6.0 + hash(floor(uv * 90.0)) * 20.0));

  // P65: night stars — faint, slow-twinkling, only after dark. Denser grid
  // than the playful sparkles and much slower, so they read as a real sky.
  float starCell = hash(floor(uv * 140.0));
  float starTw = 0.55 + 0.45 * sin(uTime * 1.4 + starCell * 41.0);
  float stars = step(0.988, starCell) * starTw * uNight * 0.5;

  // working: faint scanlines + drifting data bands
  float scan = (0.5 + 0.5 * sin(uv.y * 220.0)) * 0.05 * uWork;
  float bands = smoothstep(0.4, 0.9, noise(vec2(uv.y * 8.0, uTime * 0.5))) * 0.12 * uWork;

  // ── persona signature patterns ─────────────────────────────────────────
  // MOONLIGHT — aurora curtains of peace: soft vertical ribbons swaying.
  // P65: the aurora lifts after dark — night is her element.
  float aurora = 0.0;
  {
    float sway = sin(uv.x * 6.0 + uTime * 0.35 + fbm(vec2(uv.x * 3.0, uTime * 0.1)) * 4.0);
    float curtain = smoothstep(0.55, 0.95, 0.5 + 0.5 * sway);
    float height = smoothstep(0.15, 0.75, uv.y) * smoothstep(1.0, 0.7, uv.y);
    aurora = curtain * height * (0.14 + 0.10 * uNight) * (1.0 - uPersona);
  }
  // ZERO TWO — rising embers of love: warm sparks drifting up, flickering
  float embers = 0.0;
  {
    vec2 ep = vec2(uv.x * 24.0, uv.y * 14.0 - uTime * (0.8 + uEnergy * 1.2));
    vec2 cell = floor(ep);
    float h = hash(cell);
    vec2 local = fract(ep) - 0.5;
    float d = length(local - (vec2(h, fract(h * 7.3)) - 0.5) * 0.6);
    float spark = smoothstep(0.16, 0.02, d) * step(0.72, h);
    float flicker = 0.6 + 0.4 * sin(uTime * 5.0 + h * 40.0);
    embers = spark * flicker * 0.5 * uPersona;
  }

  // vignette — keep the edges dark, focus on her
  float vig = smoothstep(0.95, 0.25, r);

  float a = (nebula * 0.16 + bloom * 0.20 + sparkle * 0.35 + stars + scan + bands + aurora + embers) * vig * uDim;

  // sad desaturates the whole sky
  float g = dot(col, vec3(0.299, 0.587, 0.114));
  col = mix(col, vec3(g) * vec3(0.75, 0.85, 1.05), uSad * 0.65);
  // P65: night cools + deepens the sky slightly (her sky knows the hour)
  col = mix(col, col * vec3(0.82, 0.90, 1.12), uNight * 0.5);
  col += vec3(1.0, 0.55, 0.7) * bloom * 0.5;   // warm rose bloom
  col += vec3(0.5, 0.9, 1.0) * (scan + bands);  // cool work light
  col += uColB * aurora * 1.2;                  // aurora in her own light
  col += vec3(1.0, 0.45, 0.35) * embers;        // ember glow
  col += vec3(0.85, 0.92, 1.0) * stars;         // starlight, cool white

  gl_FragColor = vec4(col, a);
}
`;

// mood weights from phase + emotion (mirrors GlyphParticles' logic so the
// sky and the particles always agree about how she feels)
function moodOf(s: ReturnType<typeof useHolo.getState>) {
  const e = s.emotion;
  const thinking = s.phase === "THINKING";
  const sad = e.seriousness >= 0.6 && e.warmth < 0.45;
  const playful = e.humor >= 0.55 || (s.persona === "zero_two" && e.warmth >= 0.5);
  return {
    calm: !thinking && !sad && e.energy < 0.5 ? 1 : 0,
    warm: e.warmth >= 0.6 ? 1 : 0,
    playful: playful && !thinking ? 1 : 0,
    energy: e.energy >= 0.65 ? 1 : 0,
    sad: sad ? 1 : 0,
    work: thinking ? 1 : 0,
  };
}

// P65: circadian night amount — 1 between 22:00 and 04:00, smooth ramps
// 20:00→22:00 (dusk) and 04:00→06:00 (dawn), 0 during the day. Her sky knows
// the hour — she is Moonlight, after all.
function nightAmount(hour: number): number {
  if (hour >= 22 || hour < 4) return 1;
  if (hour >= 20) return (hour - 20) / 2;
  if (hour >= 4 && hour < 6) return 1 - (hour - 4) / 2;
  return 0;
}

export default function MoodBackdrop() {
  const uniforms = useMemo(
    () => ({
      uColA: { value: new THREE.Color(PERSONA_THEME.moonlight.primary) },
      uColB: { value: new THREE.Color(PERSONA_THEME.moonlight.hi) },
      uTime: { value: 0 },
      uCalm: { value: 1 },
      uWarm: { value: 0 },
      uPlayful: { value: 0 },
      uEnergy: { value: 0 },
      uSad: { value: 0 },
      uWork: { value: 0 },
      uDim: { value: 1 },
      uPersona: { value: 0 },
      uNight: { value: 0 },
    }),
    []
  );

  const colA = useMemo(() => new THREE.Color(), []);
  const colB = useMemo(() => new THREE.Color(), []);

  useFrame((state, delta) => {
    const s = useHolo.getState();
    const theme = PERSONA_THEME[s.persona];
    colA.set(theme.primary);
    colB.set(theme.hi);
    const k = Math.min(1, delta * 3); // slow persona cross-fade
    uniforms.uColA.value.lerp(colA, k);
    uniforms.uColB.value.lerp(colB, k);

    uniforms.uTime.value = state.clock.elapsedTime;

    const m = moodOf(s);
    const mk = Math.min(1, delta * 1.5); // mood cross-fade ~0.7s
    uniforms.uCalm.value += (m.calm - uniforms.uCalm.value) * mk;
    uniforms.uWarm.value += (m.warm - uniforms.uWarm.value) * mk;
    uniforms.uPlayful.value += (m.playful - uniforms.uPlayful.value) * mk;
    uniforms.uEnergy.value += (m.energy - uniforms.uEnergy.value) * mk;
    uniforms.uSad.value += (m.sad - uniforms.uSad.value) * mk;
    uniforms.uWork.value += (m.work - uniforms.uWork.value) * mk;
    const pTarget = s.persona === "zero_two" ? 1 : 0;
    uniforms.uPersona.value += (pTarget - uniforms.uPersona.value) * mk;

    uniforms.uDim.value += ((s.online ? 1 : 0.3) - uniforms.uDim.value) * Math.min(1, delta * 2);

    // P65: circadian night — slow cross-fade toward the current hour's target
    const now = new Date();
    const hour = now.getHours() + now.getMinutes() / 60;
    const nightTarget = nightAmount(hour);
    uniforms.uNight.value += (nightTarget - uniforms.uNight.value) * Math.min(1, delta * 0.8);
  });

  return (
    <mesh position={[0, 0, -12]}>
      <planeGeometry args={[46, 28]} />
      <shaderMaterial
        vertexShader={vertex}
        fragmentShader={fragment}
        uniforms={uniforms}
        transparent
        depthWrite={false}
        blending={THREE.AdditiveBlending}
      />
    </mesh>
  );
}
