/**
 * Core — 4000-point sphere, fresnel rim + noise displacement (§4).
 * scale = 1 + 0.15*audio_level; persona primary color; idle breathing.
 * 1 draw call.
 */
import { useMemo, useRef } from "react";
import { useFrame } from "@react-three/fiber";
import * as THREE from "three";
import { useEngine, PERSONA_TOKENS } from "../store/useEngine";
import { coreVertex, coreFragment } from "./shaders/core";

export default function Core() {
  const mesh = useRef<THREE.Mesh>(null);
  const mat = useRef<THREE.ShaderMaterial>(null);
  const colorTarget = useRef(new THREE.Color("#C4B5FD"));
  const colorHiTarget = useRef(new THREE.Color("#E9D5FF"));

  const uniforms = useMemo(
    () => ({
      uTime: { value: 0 },
      uAudio: { value: 0 },
      uBreath: { value: 0 },
      uModeSpin: { value: 0.2 },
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

    // persona color crossfade (<300ms feel — fast lerp)
    colorTarget.current.set(tok.primary);
    colorHiTarget.current.set(tok.highlight);
    uniforms.uColor.value.lerp(colorTarget.current, Math.min(1, delta * 10));
    uniforms.uColorHi.value.lerp(colorHiTarget.current, Math.min(1, delta * 10));

    uniforms.uTime.value = t;
    uniforms.uAudio.value = THREE.MathUtils.lerp(uniforms.uAudio.value, s.audioLevel, 0.35);

    const modeSpin = { idle: 0.2, listening: 0.6, thinking: 1.6, talking: 1.0 }[s.mode];
    uniforms.uModeSpin.value = THREE.MathUtils.lerp(
      uniforms.uModeSpin.value,
      modeSpin * tok.motionScale,
      0.08
    );

    if (mesh.current) {
      // breathing when idle (0.2Hz moonlight) + audio scale
      const breath =
        s.mode === "idle"
          ? 1 + 0.03 * Math.sin(t * Math.PI * 2 * tok.breathHz)
          : 1;
      const target = breath * (1 + 0.15 * s.audioLevel);
      mesh.current.scale.setScalar(
        THREE.MathUtils.lerp(mesh.current.scale.x, target, 0.25)
      );
      // slow rotation; faster when thinking
      mesh.current.rotation.y += delta * 0.12 * (1 + uniforms.uModeSpin.value);
    }
  });

  return (
    <mesh ref={mesh}>
      <icosahedronGeometry args={[1, 5]} />
      <shaderMaterial
        ref={mat}
        vertexShader={coreVertex}
        fragmentShader={coreFragment}
        uniforms={uniforms}
        transparent
        depthWrite={false}
        blending={THREE.AdditiveBlending}
      />
    </mesh>
  );
}
