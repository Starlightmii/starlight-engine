/**
 * DataOrbiters — small glowing dots orbiting on ring paths (FUI "data in
 * motion"). 6 dots on 2 orbits, persona-colored, speed tied to mode.
 * 2 draw calls (Points).
 */
import { useMemo, useRef } from "react";
import { useFrame } from "@react-three/fiber";
import * as THREE from "three";
import { useEngine, PERSONA_TOKENS } from "../store/useEngine";

const ORBITS = [
  { radius: 1.7, count: 3, tilt: new THREE.Euler(1.35, 0, 0.3), speed: 0.55, size: 5 },
  { radius: 2.3, count: 3, tilt: new THREE.Euler(0.5, 0.5, 1.1), speed: -0.38, size: 4 },
];

export default function DataOrbiters() {
  const points = useRef<(THREE.Points<THREE.BufferGeometry, THREE.PointsMaterial> | null)[]>([]);
  const colorTarget = useRef(new THREE.Color("#C4B5FD"));
  const phase = useRef(0);

  const geoms = useMemo(
    () =>
      ORBITS.map((o) => {
        const g = new THREE.BufferGeometry();
        g.setAttribute(
          "position",
          new THREE.Float32BufferAttribute(new Float32Array(o.count * 3), 3)
        );
        return g;
      }),
    []
  );

  useFrame((_, delta) => {
    const s = useEngine.getState();
    const tok = PERSONA_TOKENS[s.persona];
    const modeMul = { idle: 0.3, listening: 0.8, thinking: 1.8, talking: 1.1 }[s.mode];
    phase.current += delta * modeMul * tok.motionScale;
    colorTarget.current.set(tok.primary);

    ORBITS.forEach((o, oi) => {
      const p = points.current[oi];
      if (!p) return;
      const pos = geoms[oi].attributes.position as THREE.BufferAttribute;
      for (let i = 0; i < o.count; i++) {
        const a = phase.current * o.speed + (i / o.count) * Math.PI * 2;
        pos.setXYZ(i, Math.cos(a) * o.radius, 0, Math.sin(a) * o.radius);
      }
      pos.needsUpdate = true;
      const m = p.material as THREE.PointsMaterial;
      m.color.lerp(colorTarget.current, Math.min(1, delta * 10));
      m.size = o.size * (1 + s.audioLevel * 0.8);
    });
  });

  return (
    <>
      {ORBITS.map((o, i) => (
        <group key={i} rotation={o.tilt}>
          <points
            geometry={geoms[i]}
            ref={(el) => {
              points.current[i] = el as THREE.Points<THREE.BufferGeometry, THREE.PointsMaterial> | null;
            }}
          >
            <pointsMaterial
              color="#C4B5FD"
              size={o.size}
              sizeAttenuation
              transparent
              opacity={0.9}
              blending={THREE.AdditiveBlending}
              depthWrite={false}
            />
          </points>
        </group>
      ))}
    </>
  );
}
