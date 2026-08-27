/**
 * Ambient — depth + the "aura" (LiveKit's headline pattern: a shader-based
 * halo that responds to live audio). Two cheap additive layers, no postprocessing:
 *  - Starfield: 900 static points on a large sphere → parallax depth behind the core
 *  - Aura: a soft radial halo sprite behind the core that swells with the
 *    REAL mouth/audio envelope and breathes with emotion.warmth.
 */
import { useMemo, useRef } from "react";
import { useFrame } from "@react-three/fiber";
import * as THREE from "three";
import { useHolo, QUALITY_SCALE } from "../store/holo";
import { PERSONA_THEME } from "./Core";

// ─── Starfield: 900 points with real lifetime management ────────────────────
// AUDIT §79/§80 — stars no longer "exist forever": each one spawns at the
// outer edge, drifts slowly inward, fades in then out, and recycles. Origin
// = edge, motion = inward fall toward the core. All lifecycle math runs in
// the vertex shader off a per-star seed, so it costs zero CPU per frame.
const STARS = 900;

const starVertex = /* glsl */ `
uniform float uTime;
attribute float aSeed;
varying float vAlpha;

void main() {
  // lifecycle: each star lives LIFE seconds, offset by its seed so the
  // field never pulses in unison.
  float LIFE = 26.0;
  float cycle = fract(uTime / LIFE + aSeed);          // 0 → 1 over a life
  float fadeIn  = smoothstep(0.0, 0.15, cycle);
  float fadeOut = 1.0 - smoothstep(0.75, 1.0, cycle);
  vAlpha = fadeIn * fadeOut;

  // origin = edge: start on the outer shell (r 26), fall inward to r 13
  vec3 dir = normalize(position);
  float r = mix(26.0, 13.0, cycle);
  // slight per-star tangential wobble so paths aren't pure radials
  vec3 p = dir * r;
  p.x += sin(aSeed * 40.0 + uTime * 0.05) * 0.6;
  p.y += cos(aSeed * 31.0 + uTime * 0.04) * 0.6;

  vec4 mv = modelViewMatrix * vec4(p, 1.0);
  gl_Position = projectionMatrix * mv;
  gl_PointSize = (0.5 + 0.9 * fract(aSeed * 7.7)) * (16.0 / -mv.z);
}
`;

const starFragment = /* glsl */ `
uniform vec3 uColor;
varying float vAlpha;
void main() {
  vec2 c = gl_PointCoord - 0.5;
  float d = length(c);
  if (d > 0.5) discard;
  float soft = smoothstep(0.5, 0.05, d);
  gl_FragColor = vec4(uColor, soft * vAlpha * 0.5);
}
`;

export function Starfield() {
  const ref = useRef<THREE.Points>(null);
  const { positions, seeds } = useMemo(() => {
    const pos = new Float32Array(STARS * 3);
    const sd = new Float32Array(STARS);
    for (let i = 0; i < STARS; i++) {
      // direction only — radius is computed per-frame in the shader
      const th = Math.random() * Math.PI * 2;
      const ph = Math.acos(2 * Math.random() - 1);
      pos[i * 3] = Math.sin(ph) * Math.cos(th);
      pos[i * 3 + 1] = Math.sin(ph) * Math.sin(th);
      pos[i * 3 + 2] = Math.cos(ph);
      sd[i] = Math.random();
    }
    return { positions: pos, seeds: sd };
  }, []);

  const uniforms = useMemo(() => ({ uTime: { value: 0 }, uColor: { value: new THREE.Color("#7DD3FC") } }), []);

  useFrame((state) => {
    uniforms.uTime.value = state.clock.elapsedTime;
    if (ref.current) {
      // AUDIT §38/§39 — stars are decorative: first to shrink on low tiers.
      // Draw-range scales the visible count without rebuilding the buffer.
      const scale = QUALITY_SCALE[useHolo.getState().qualityTier].stars;
      ref.current.geometry.setDrawRange(0, Math.floor(STARS * scale));
      // very slow drift for depth
      ref.current.rotation.y = state.clock.elapsedTime * 0.008;
      ref.current.rotation.x = Math.sin(state.clock.elapsedTime * 0.01) * 0.02;
    }
  });

  return (
    <points ref={ref}>
      <bufferGeometry>
        <bufferAttribute attach="attributes-position" args={[positions, 3]} />
        <bufferAttribute attach="attributes-aSeed" args={[seeds, 1]} />
      </bufferGeometry>
      <shaderMaterial
        vertexShader={starVertex}
        fragmentShader={starFragment}
        uniforms={uniforms}
        transparent
        depthWrite={false}
        blending={THREE.AdditiveBlending}
      />
    </points>
  );
}

// ─── Aura: audio-reactive radial halo behind the core ───────────────────────
const auraVertex = /* glsl */ `
varying vec2 vUv;
void main() {
  vUv = uv;
  gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0);
}
`;

const auraFragment = /* glsl */ `
uniform vec3 uColor;
uniform float uIntensity;   // mouth/audio envelope
uniform float uWarmth;      // emotion.warmth
uniform float uListen;      // user's mic level while LISTENING
uniform float uDim;
varying vec2 vUv;
void main() {
  vec2 c = vUv - 0.5;
  float d = length(c) * 2.0;
  // soft radial falloff, brighter core
  float glow = smoothstep(1.0, 0.0, d);
  glow = pow(glow, 2.2);
  float a = glow * (0.10 + 0.30 * uIntensity + 0.10 * uWarmth + 0.22 * uListen) * uDim;
  vec3 col = uColor * (0.7 + 0.5 * uIntensity + 0.3 * uListen);
  gl_FragColor = vec4(col, a);
}
`;

export function Aura() {
  const mat = useRef<THREE.ShaderMaterial>(null);
  const mesh = useRef<THREE.Mesh>(null);
  const colorTarget = useMemo(() => new THREE.Color(), []);

  const uniforms = useMemo(
    () => ({
      uColor: { value: new THREE.Color(PERSONA_THEME.moonlight.primary) },
      uIntensity: { value: 0 },
      uWarmth: { value: 0 },
      uListen: { value: 0 },
      uDim: { value: 1 },
    }),
    []
  );

  useFrame((state, delta) => {
    const s = useHolo.getState();
    const theme = PERSONA_THEME[s.persona];
    colorTarget.set(theme.primary);
    uniforms.uColor.value.lerp(colorTarget, Math.min(1, delta * 5));
    // swell with the real mouth envelope; breathe with warmth.
    // AUDIT §38/§39 — the halo glow is decorative: dim it on low tiers.
    const auraScale = QUALITY_SCALE[s.qualityTier].aura;
    uniforms.uIntensity.value = THREE.MathUtils.lerp(uniforms.uIntensity.value, s.mouth * auraScale, 0.3);
    uniforms.uWarmth.value = THREE.MathUtils.lerp(uniforms.uWarmth.value, s.emotion.warmth, 0.05);
    // lean in while listening to the user's voice
    const listenTarget = s.phase === "LISTENING" ? Math.min(1, s.wake.rms * 5) : 0;
    uniforms.uListen.value = THREE.MathUtils.lerp(uniforms.uListen.value, listenTarget, 0.15);
    uniforms.uDim.value = THREE.MathUtils.lerp(uniforms.uDim.value, s.online ? 1 : 0.3, 0.05);
    // gentle scale pulse with audio
    if (mesh.current) {
      const sc = 4.6 + s.mouth * 0.7 + 0.12 * Math.sin(state.clock.elapsedTime * 1.4);
      mesh.current.scale.setScalar(sc);
    }
  });

  return (
    <mesh ref={mesh} position={[0, 0, -1.2]}>
      <planeGeometry args={[1, 1]} />
      <shaderMaterial
        ref={mat}
        vertexShader={auraVertex}
        fragmentShader={auraFragment}
        uniforms={uniforms}
        transparent
        depthWrite={false}
        blending={THREE.AdditiveBlending}
      />
    </mesh>
  );
}
