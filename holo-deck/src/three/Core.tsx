/**
 * Core — ~3000-point sphere, fresnel point shader (§1) + P1 INTERACTION.
 * States: idle = breathing · listening = contract · thinking = spin-up+swirl ·
 * talking = voice pulse. Persona morph: implode→explode ~600ms (§4).
 * moonlight = calm slow sphere #C4B5FD · zero_two = faster + spiky #F472B6.
 *
 * P1 interactive (pointer events on an invisible proxy sphere — R3F raycasts,
 * no manual raycaster, no per-frame allocations):
 *   hover  → dots repel from the cursor (u_pointer + u_hover)
 *   click  → ripple wave across the dots (u_rippleStart/u_rippleOrigin)
 *   drag   → spin the core with velocity inertia (damping 0.95/frame)
 *   wheel  → zoom core scale 0.8–1.3
 *   dblclick / double-tap → persona swap (u_morph + /admin/switch_voice)
 *   barge-in → red shockwave ripple (u_rippleColor #EF4444)
 * 1 draw call for the dots.
 */
import { useEffect, useMemo, useRef } from "react";
import { useFrame, useThree, type ThreeEvent } from "@react-three/fiber";
import * as THREE from "three";
import { useEngine, PERSONA_TOKENS, type PersonaId } from "../store/useEngine";
import { sendWsCommand } from "../net/engineSocket";
import { coreVertex, coreFragment } from "./shaders/core";

const POINTS = 3000;
const COLOR_A = new THREE.Color("#C4B5FD"); // moonlight (violet)
const COLOR_B = new THREE.Color("#F472B6"); // zero_two (pink)
const RIPPLE_CLICK = new THREE.Color("#A78BFA");
const RIPPLE_RED = new THREE.Color("#EF4444");

// module-level temps — reused across events, never allocated per frame
const _tmpV = new THREE.Vector3();

export default function Core() {
  const group = useRef<THREE.Group>(null);
  const pts = useRef<THREE.Points>(null);
  const colorHiTarget = useRef(new THREE.Color("#E9D5FF"));
  const prevPersona = useRef<string>("moonlight");
  const morphT = useRef(1); // 1 = morph complete

  // ── interaction state (refs, not React state — no re-renders) ─────────────
  const hoverTarget = useRef(0); // u_hover lerp target (0/1)
  const drag = useRef({
    active: false,
    moved: false,
    startX: 0,
    startY: 0,
    startT: 0,
    lastX: 0,
    lastY: 0,
    velX: 0, // angular velocity for inertia
    velY: 0,
  });
  const zoomTarget = useRef(1); // wheel zoom 0.8–1.3
  const lastInterruptTs = useRef(0);
  const lastWakeTs = useRef(0);

  const { gl } = useThree();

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
      // P1 interaction
      uPointer: { value: new THREE.Vector3(0, 0, 1) },
      uHover: { value: 0 },
      uRippleStart: { value: -1 },
      uRippleOrigin: { value: new THREE.Vector3(0, 0, 1) },
      uRippleColor: { value: RIPPLE_CLICK.clone() },
      uThink: { value: 0 },
      uColorA: { value: COLOR_A.clone() },
      uColorB: { value: COLOR_B.clone() },
      uMorph: { value: 0 },
      // P5 emotion
      uHueShift: { value: 0 },
      uGlow: { value: 0 },
    }),
    []
  );

  // ── fire a ripple from a local-space origin ───────────────────────────────
  const fireRipple = (origin: THREE.Vector3, color: THREE.Color) => {
    uniforms.uRippleStart.value = uniforms.uTime.value;
    uniforms.uRippleOrigin.value.copy(origin).normalize();
    uniforms.uRippleColor.value.copy(color);
  };

  // ── persona swap (dblclick / double-tap) ──────────────────────────────────
  const swapPersona = () => {
    const s = useEngine.getState();
    const next: PersonaId = s.persona === "moonlight" ? "zero_two" : "moonlight";
    // engine does the real voice switch + authoritative persona broadcast
    sendWsCommand({ type: "force_persona", persona: next });
    // optimistic store update so the morph starts immediately
    useEngine.setState({ persona: next });
  };

  // ── pointer handlers on the invisible proxy sphere ────────────────────────
  const toLocal = (e: ThreeEvent<PointerEvent>) => {
    // world hit → core-local direction (reuses _tmpV, no alloc)
    _tmpV.copy(e.point);
    group.current?.worldToLocal(_tmpV);
    return _tmpV;
  };

  const onPointerMove = (e: ThreeEvent<PointerEvent>) => {
    const d = drag.current;
    if (d.active) {
      const dx = e.clientX - d.lastX;
      const dy = e.clientY - d.lastY;
      d.lastX = e.clientX;
      d.lastY = e.clientY;
      if (Math.abs(e.clientX - d.startX) + Math.abs(e.clientY - d.startY) > 6) {
        d.moved = true;
      }
      if (d.moved && group.current) {
        // DRAG: spin the core
        group.current.rotation.y += dx * 0.005;
        group.current.rotation.x += dy * 0.005;
        group.current.rotation.x = THREE.MathUtils.clamp(group.current.rotation.x, -1.2, 1.2);
        d.velX = dy * 0.005;
        d.velY = dx * 0.005;
        gl.domElement.style.cursor = "grabbing";
      }
      return;
    }
    // HOVER (not dragging): repel target = local hit
    uniforms.uPointer.value.copy(toLocal(e)).normalize();
    hoverTarget.current = 1;
    gl.domElement.style.cursor = "pointer";
  };

  const onPointerOver = () => {
    if (!drag.current.active) hoverTarget.current = 1;
  };
  const onPointerOut = () => {
    if (!drag.current.active) {
      hoverTarget.current = 0;
      gl.domElement.style.cursor = "";
    }
  };

  const onPointerDown = (e: ThreeEvent<PointerEvent>) => {
    const d = drag.current;
    d.active = true;
    d.moved = false;
    d.startX = d.lastX = e.clientX;
    d.startY = d.lastY = e.clientY;
    d.startT = performance.now();
    d.velX = d.velY = 0;
    (e.target as Element)?.setPointerCapture?.(e.pointerId);
  };

  const onPointerUp = (e: ThreeEvent<PointerEvent>) => {
    const d = drag.current;
    const dt = performance.now() - d.startT;
    const dist = Math.abs(e.clientX - d.startX) + Math.abs(e.clientY - d.startY);
    const wasDrag = d.moved;
    d.active = false;
    (e.target as Element)?.releasePointerCapture?.(e.pointerId);
    gl.domElement.style.cursor = "pointer";
    // CLICK (not a drag, quick) → ripple from the hit point
    if (!wasDrag && dist < 6 && dt < 300) {
      fireRipple(toLocal(e), RIPPLE_CLICK);
    }
  };

  const onDoubleClick = (e: ThreeEvent<MouseEvent>) => {
    fireRipple(toLocal(e as unknown as ThreeEvent<PointerEvent>), RIPPLE_CLICK);
    swapPersona();
  };

  // ── wheel zoom (core scale 0.8–1.3) ───────────────────────────────────────
  useEffect(() => {
    const el = gl.domElement;
    const onWheel = (e: WheelEvent) => {
      e.preventDefault();
      zoomTarget.current = THREE.MathUtils.clamp(
        zoomTarget.current - e.deltaY * 0.0008,
        0.8,
        1.3
      );
    };
    el.addEventListener("wheel", onWheel, { passive: false });
    return () => el.removeEventListener("wheel", onWheel);
  }, [gl]);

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

    // P1: persona morph blend (violet ↔ pink) + highlight crossfade
    const morphTarget = s.persona === "zero_two" ? 1 : 0;
    uniforms.uMorph.value = THREE.MathUtils.lerp(uniforms.uMorph.value, morphTarget, 0.12);
    colorHiTarget.current.set(tok.highlight);
    uniforms.uColorHi.value.lerp(colorHiTarget.current, Math.min(1, delta * 10));

    // persona personality: zero_two = spiky + faster
    const spikeTarget = s.persona === "zero_two" ? 1 : 0;
    uniforms.uSpike.value = THREE.MathUtils.lerp(uniforms.uSpike.value, spikeTarget, 0.08);

    uniforms.uTime.value = t;
    uniforms.uAudio.value = THREE.MathUtils.lerp(uniforms.uAudio.value, s.audioLevel, 0.35);

    // P1: hover lerp toward target
    uniforms.uHover.value = THREE.MathUtils.lerp(uniforms.uHover.value, hoverTarget.current, 0.15);

    // P1: thinking swirl ramp (thinking=1, decay otherwise)
    const thinkTarget = s.mode === "thinking" ? 1 : 0;
    uniforms.uThink.value = THREE.MathUtils.lerp(uniforms.uThink.value, thinkTarget, 0.08);

    // mode spin: idle .2 / listening .6 / thinking 1.6 / talking 1.0 (§2)
    // P5: emotion.energy modulates speed (calm 0.7× … excited 1.3×)
    const emo = s.avatar.emotion;
    const energyScale = 0.7 + 0.6 * THREE.MathUtils.clamp(emo.energy, 0, 1);
    const modeSpin = { idle: 0.2, listening: 0.6, thinking: 1.6, talking: 1.0 }[s.mode];
    uniforms.uSpin.value = THREE.MathUtils.lerp(
      uniforms.uSpin.value,
      modeSpin * tok.motionScale * energyScale,
      0.08
    );

    // P5: emotion → hue + glow (smoothed, ±~50° hue, no jumps)
    //   warm/humorous → shift toward red/orange (+), serious/curious → cool (−)
    const hueTarget = THREE.MathUtils.clamp(
      (emo.warmth + emo.humor - emo.seriousness - emo.curiosity) * 0.45,
      -0.9,
      0.9
    );
    uniforms.uHueShift.value = THREE.MathUtils.lerp(uniforms.uHueShift.value, hueTarget, 0.05);
    const glowTarget = THREE.MathUtils.clamp(emo.energy * 0.6 + emo.confidence * 0.4, 0, 1);
    uniforms.uGlow.value = THREE.MathUtils.lerp(uniforms.uGlow.value, glowTarget, 0.05);

    // listening = contract (§1)
    const contractTarget = s.mode === "listening" ? 0.9 : 1;
    uniforms.uContract.value = THREE.MathUtils.lerp(uniforms.uContract.value, contractTarget, 0.1);

    // idle breathing
    const breathTarget =
      s.mode === "idle" ? 1 + 0.035 * Math.sin(t * Math.PI * 2 * tok.breathHz) : 1;
    uniforms.uBreath.value = THREE.MathUtils.lerp(uniforms.uBreath.value, breathTarget, 0.2);

    // P1: barge-in → red shockwave ripple (one-shot on interruptTs change)
    if (s.interruptTs && s.interruptTs !== lastInterruptTs.current) {
      lastInterruptTs.current = s.interruptTs;
      fireRipple(uniforms.uPointer.value, RIPPLE_RED);
    }
    // P1: wake → ripple + morph already handled by persona change
    if (s.wakeFlash && s.wakeFlash.ts !== lastWakeTs.current) {
      lastWakeTs.current = s.wakeFlash.ts;
      fireRipple(uniforms.uPointer.value, RIPPLE_CLICK);
    }

    if (group.current) {
      // auto-rotation — faster when thinking, persona motion scale
      group.current.rotation.y += delta * 0.14 * (1 + uniforms.uSpin.value) * tok.motionScale;
      // P1: drag inertia — apply residual velocity, damp 0.95/frame
      const d = drag.current;
      if (!d.active && (Math.abs(d.velX) > 1e-4 || Math.abs(d.velY) > 1e-4)) {
        group.current.rotation.y += d.velY;
        group.current.rotation.x = THREE.MathUtils.clamp(
          group.current.rotation.x + d.velX,
          -1.2,
          1.2
        );
        d.velX *= 0.95;
        d.velY *= 0.95;
      }
      // P1: wheel zoom — lerp scale toward target
      const sc = THREE.MathUtils.lerp(group.current.scale.x, zoomTarget.current, 0.12);
      group.current.scale.setScalar(sc);
    }
  });

  return (
    <group ref={group}>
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
      {/* P1: invisible proxy sphere for pointer raycasting (slightly larger
          than the dot shell so hover catches near the dots) */}
      <mesh
        onPointerMove={onPointerMove}
        onPointerOver={onPointerOver}
        onPointerOut={onPointerOut}
        onPointerDown={onPointerDown}
        onPointerUp={onPointerUp}
        onDoubleClick={onDoubleClick}
      >
        <sphereGeometry args={[1.25, 32, 32]} />
        <meshBasicMaterial transparent opacity={0} depthWrite={false} depthTest={false} />
      </mesh>
    </group>
  );
}
