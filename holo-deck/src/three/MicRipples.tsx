/**
 * MicRipples — expanding fading circles from bottom emitter while listening (§4).
 * Rate ∝ last_chunk_rms. 1 draw call (instanced ring sprites via line loops
 * would be N calls — use a single instanced mesh of flat rings instead).
 */
import { useMemo, useRef } from "react";
import { useFrame } from "@react-three/fiber";
import * as THREE from "three";
import { useEngine, PERSONA_TOKENS } from "../store/useEngine";

const MAX_RIPPLES = 12;

interface Ripple {
  age: number; // seconds since spawn
  speed: number;
}

export default function MicRipples() {
  const inst = useRef<THREE.InstancedMesh>(null);
  const dummy = useMemo(() => new THREE.Object3D(), []);
  const ripples = useRef<Ripple[]>([]);
  const spawnAcc = useRef(0);
  const colorTarget = useRef(new THREE.Color("#C4B5FD"));

  useFrame((_, delta) => {
    const s = useEngine.getState();
    const tok = PERSONA_TOKENS[s.persona];
    if (!inst.current) return;

    colorTarget.current.set(tok.primary);
    (inst.current.material as THREE.MeshBasicMaterial).color.lerp(
      colorTarget.current,
      Math.min(1, delta * 10)
    );

    // spawn rate ∝ mic RMS while listening (base 0.8/s, up to ~4/s loud)
    if (s.listening || s.mode === "listening") {
      const rate = 0.8 + Math.min(3.2, s.micRms * 40);
      spawnAcc.current += delta * rate;
      while (spawnAcc.current >= 1) {
        spawnAcc.current -= 1;
        if (ripples.current.length < MAX_RIPPLES) {
          ripples.current.push({ age: 0, speed: 1.6 + s.micRms * 8 });
        }
      }
    } else {
      spawnAcc.current = 0;
    }

    // age + cull
    ripples.current.forEach((r) => (r.age += delta));
    ripples.current = ripples.current.filter((r) => r.age < 2.2);

    const mat = inst.current.material as THREE.MeshBasicMaterial;
    const anyActive = ripples.current.length > 0;
    mat.opacity = anyActive ? 0.6 : Math.max(0, mat.opacity - delta * 2);

    for (let i = 0; i < MAX_RIPPLES; i++) {
      const r = ripples.current[i];
      if (!r) {
        dummy.scale.setScalar(0.0001);
        dummy.position.set(0, -100, 0);
      } else {
        const scale = 0.15 + r.age * r.speed;
        const fade = Math.max(0, 1 - r.age / 2.2);
        dummy.position.set(0, -2.2, 0); // bottom emitter
        dummy.scale.set(scale, scale * fade + 0.001, scale);
      }
      dummy.rotation.set(-Math.PI / 2, 0, 0);
      dummy.updateMatrix();
      inst.current.setMatrixAt(i, dummy.matrix);
    }
    inst.current.instanceMatrix.needsUpdate = true;
  });

  return (
    <instancedMesh ref={inst} args={[undefined, undefined, MAX_RIPPLES]}>
      <ringGeometry args={[0.92, 1, 48]} />
      <meshBasicMaterial
        color="#C4B5FD"
        transparent
        opacity={0}
        side={THREE.DoubleSide}
        blending={THREE.AdditiveBlending}
        depthWrite={false}
      />
    </instancedMesh>
  );
}
