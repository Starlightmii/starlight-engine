/**
 * ArcSegments — partial-arc "technical" rings (FUI linework: segmented, not
 * continuous). 4 arcs at varied radii/axes, each a broken circle with gaps.
 * 4 draw calls.
 */
import { useMemo, useRef } from "react";
import { useFrame } from "@react-three/fiber";
import * as THREE from "three";
import { useEngine, PERSONA_TOKENS } from "../store/useEngine";

function makeArcGeometry(
  radius: number,
  startAngle: number,
  arcLength: number,
  segments = 48
): THREE.BufferGeometry {
  const pts: THREE.Vector3[] = [];
  for (let i = 0; i <= segments; i++) {
    const a = startAngle + (i / segments) * arcLength;
    pts.push(new THREE.Vector3(Math.cos(a) * radius, 0, Math.sin(a) * radius));
  }
  return new THREE.BufferGeometry().setFromPoints(pts);
}

const ARC_DEFS = [
  { radius: 1.42, start: 0.3, len: 2.2, axis: new THREE.Euler(1.5, 0, 0.2), speed: 0.7, opacity: 0.55 },
  { radius: 1.42, start: 3.6, len: 1.6, axis: new THREE.Euler(1.5, 0, 0.2), speed: 0.7, opacity: 0.4 },
  { radius: 2.0, start: 1.1, len: 2.8, axis: new THREE.Euler(0.9, 0.4, 1.0), speed: -0.45, opacity: 0.4 },
  { radius: 2.45, start: 4.4, len: 1.9, axis: new THREE.Euler(1.7, 0.1, 0.6), speed: 0.3, opacity: 0.3 },
];

export default function ArcSegments() {
  const groups = useRef<(THREE.Group | null)[]>([]);
  const colorTarget = useRef(new THREE.Color("#C4B5FD"));

  // build THREE.Line objects directly — <line> JSX collides with SVG types
  const lines = useMemo(
    () =>
      ARC_DEFS.map((d) => {
        const geom = makeArcGeometry(d.radius, d.start, d.len);
        const mat = new THREE.LineBasicMaterial({
          color: "#C4B5FD",
          transparent: true,
          opacity: d.opacity,
          blending: THREE.AdditiveBlending,
          depthWrite: false,
        });
        return new THREE.Line(geom, mat);
      }),
    []
  );

  useFrame((_, delta) => {
    const s = useEngine.getState();
    const tok = PERSONA_TOKENS[s.persona];
    const modeMul = { idle: 0.25, listening: 0.7, thinking: 1.7, talking: 1.0 }[s.mode];
    colorTarget.current.set(tok.primary);

    lines.forEach((line, i) => {
      const g = groups.current[i];
      const m = line.material as THREE.LineBasicMaterial;
      if (g) g.rotation.y += delta * ARC_DEFS[i].speed * modeMul * tok.motionScale * 1.6;
      m.color.lerp(colorTarget.current, Math.min(1, delta * 10));
      const targetOp = ARC_DEFS[i].opacity * (s.mode === "idle" ? 0.6 : 1.0);
      m.opacity = THREE.MathUtils.lerp(m.opacity, targetOp, 0.1);
    });
  });

  return (
    <>
      {ARC_DEFS.map((d, i) => (
        <group
          key={i}
          rotation={d.axis}
          ref={(el) => {
            groups.current[i] = el;
          }}
        >
          <primitive object={lines[i]} />
        </group>
      ))}
    </>
  );
}
