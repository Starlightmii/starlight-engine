/**
 * Core — ~3000-point sphere, fresnel point shader (§1).
 * States: idle = breathing · listening = contract · thinking = spin-up ·
 * talking = voice pulse. Persona morph: implode→explode ~600ms (§4).
 * moonlight = calm slow sphere #C4B5FD · zero_two = faster + spiky #F472B6.
 * 1 draw call.
 */
import { useMemo, useRef } from "react";
import { useFrame } from "@react-three/fiber";
import * as THREE from "three";
import { useEngine, PERSONA_TOKENS } from "../store/useEngine";
import { coreVertex, coreFragment } from "./shaders/core";

const POINTS = 3000;

export default function Core() {
  const pts = useRef<THREE.Points>(null);
  const colorTarget = useRef(new THREE.Color("#C4B5FD"));
  const colorHiTarget = useRef(new THREE.Color("#E9D5FF"));
  const prevPersona = useRef<string>("moonlight");
  const morphT = useRef(1); // 1 = morph complete

  const { positions, seeds } = useMemo(() => {
    // fibonacci sphere — even distribution
    const pos = new Float32Array(POINTS * 3);
    const sd = new Float32Array(POINTS);
    const golden = Math.PI * (3 - Math.sqrt(5));
    for (let i = 0; i < POINTS; i++) {
      const y = 1 - (i / (POINTS - 1)) * 2;
      const r = Math.sqrt(1 - y * y);
      const th = golden * i;
      pos[i * 3] = Math.cos(th) * r;
      pos[i * 3 + 1] = y;
      pos[i * 3 + 2] = Math.sin(th) * r;
      sd[i] = Math.random();
    }
    return { positions: pos, seeds: sd };
  }, []);

  const uniforms = useMemo(
    () => ({
      uTime: { value: 0 },
      uAudio: { value: 0 },
      uSpin: { value: 0.2 },
      uSpike: { value: 0 },
      uImplode: { value: 0 },
      uContract: { value: 1 },
      uBreath: { value: 1 },
      uSize: { value: 3.1 },
      uColor: { value: new THREE.Color("#C4B5FD") },
      uColorHi: { value: new THREE.Color("#E9D5FF") },
      uDim: { value: 1.0 },
    }),
    []
  );

  useFrame((state, delta) => {
    const s = useEngine.getState();
    const tok = PERSONA_TOKENS[s.persona];
    const t = state.clock.elapsedTime;

    // persona change → start implode→explode morph (~600ms, §4)
    if (s.persona !== prevPersona.current) {
      prevPersona.current = s.persona;
      morphT.current = 0;
    }
    if (morphT.current < 1) {
      morphT.current = Math.min(1, morphT.current + delta / 0.6);
      uniforms.uImplode.value = Math.sin(Math.PI * morphT.current); // 0→1→0
    } else {
      uniforms.uImplode.value = 0;
    }

    // persona color crossfade (<300ms feel)
    colorTarget.current.set(tok.primary);
    colorHiTarget.current.set(tok.highlight);
    uniforms.uColor.value.lerp(colorTarget.current, Math.min(1, delta * 10));
    uniforms.uColorHi.value.lerp(colorHiTarget.current, Math.min(1, delta * 10));

    // persona personality: zero_two = spiky + faster
    const spikeTarget = s.persona === "zero_two" ? 1 : 0;
    uniforms.uSpike.value = THREE.MathUtils.lerp(uniforms.uSpike.value, spikeTarget, 0.08);

    uniforms.uTime.value = t;
    uniforms.uAudio.value = THREE.MathUtils.lerp(uniforms.uAudio.value, s.audioLevel, 0.35);

    // mode spin: idle .2 / listening .6 / thinking 1.6 / talking 1.0 (§2)
    const modeSpin = { idle: 0.2, listening: 0.6, thinking: 1.6, talking: 1.0 }[s.mode];
    uniforms.uSpin.value = THREE.MathUtils.lerp(
      uniforms.uSpin.value,
      modeSpin * tok.motionScale,
      0.08
    );

    // listening = contract (§1)
    const contractTarget = s.mode === "listening" ? 0.9 : 1;
    uniforms.uContract.value = THREE.MathUtils.lerp(uniforms.uContract.value, contractTarget, 0.1);

    // idle breathing
    const breathTarget =
      s.mode === "idle" ? 1 + 0.035 * Math.sin(t * Math.PI * 2 * tok.breathHz) : 1;
    uniforms.uBreath.value = THREE.MathUtils.lerp(uniforms.uBreath.value, breathTarget, 0.2);

    if (pts.current) {
      // rotation — faster when thinking, persona motion scale
      pts.current.rotation.y += delta * 0.14 * (1 + uniforms.uSpin.value) * tok.motionScale;
    }
  });

  return (
    <points ref={pts}>
      <bufferGeometry>
        <bufferAttribute attach="attributes-position" args={[positions, 3]} />
        <bufferAttribute attach="attributes-aSeed" args={[seeds, 1]} />
      </bufferGeometry>
      <shaderMaterial
        vertexShader={coreVertex}
        fragmentShader={coreFragment}
        uniforms={uniforms}
        transparent
        depthWrite={false}
        blending={THREE.AdditiveBlending}
      />
    </points>
  );
}
