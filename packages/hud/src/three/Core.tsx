/**
 * Core — ~4000-point fibonacci sphere, fresnel rim shader (§3).
 * Breathes idle, pulses with derived mouth envelope, color = persona.
 * WakeDetected → 100ms flash + spin-up. UserInterrupted → red shockwave.
 * 1 draw call. dpr capped 1.5 in the Canvas; no bloom/postprocessing.
 */
import { useMemo, useRef } from "react";
import { useFrame } from "@react-three/fiber";
import * as THREE from "three";
import { useHolo, type PersonaId } from "../store/holo";
import { coreVertex, coreFragment } from "./shaders";

const POINTS = 4000;

export const PERSONA_THEME: Record<PersonaId, { primary: string; hi: string; motion: number; breathHz: number }> = {
  // moonlight — queen of peace: soft green
  moonlight: { primary: "#6EE7A0", hi: "#BBF7D0", motion: 1.0, breathHz: 0.16 },
  // zero two — red of love
  zero_two: { primary: "#F87171", hi: "#FECACA", motion: 1.5, breathHz: 0.24 },
};

const _colorTarget = new THREE.Color();
const _hiTarget = new THREE.Color();

export default function Core() {
  const group = useRef<THREE.Group>(null);
  const flashUntil = useRef(0);
  const lastWakeFlash = useRef(0);
  const lastShock = useRef(0);
  const shockUntil = useRef(0);

  const { positions, seeds } = useMemo(() => {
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
      uMouth: { value: 0 },
      uSpin: { value: 0.2 },
      uBreath: { value: 1 },
      uSize: { value: 3.0 },
      uFlash: { value: 0 },
      uColor: { value: new THREE.Color(PERSONA_THEME.moonlight.primary) },
      uColorHi: { value: new THREE.Color(PERSONA_THEME.moonlight.hi) },
      uDim: { value: 1 },
      // emotion-driven
      uEnergy: { value: 0 },
      uHueShift: { value: 0 },
      uGlow: { value: 0 },
      // listening — reacts to the user's voice
      uListen: { value: 0 },
      // BLUEPRINT #6/#61 — persona morph envelope
      uMorph: { value: 0 },
      // BLUEPRINT #7 — meaningful particles: phase gestures
      uVoice: { value: 0 },        // SPEAKING → outward pulse
      uDraw: { value: 0 },         // LISTENING → inward draw
      uOrbitAngle: { value: 0 },   // THINKING → accumulated swirl
    }),
    []
  );

  // BLUEPRINT #6/#61 — detect persona switches and run a morph envelope:
  // the field loosens (scatter + thin + brighten) then re-tightens over ~1.2s.
  const lastPersona = useRef<PersonaId>("moonlight");
  const morphUntil = useRef(0);
  // BLUEPRINT #7 — thinking swirl velocity ramps in/out; the angle itself
  // accumulates so the orbit spools up and winds down instead of snapping.
  const orbitVel = useRef(0);
  const orbitAngle = useRef(0);

  useFrame((state, delta) => {
    const s = useHolo.getState();
    const theme = PERSONA_THEME[s.persona];
    const t = state.clock.elapsedTime;

    // wake flash — 100ms bright + expansion
    if (s.wakeFlash !== lastWakeFlash.current) {
      lastWakeFlash.current = s.wakeFlash;
      flashUntil.current = t + 0.1;
    }
    // shockwave — red tint pulse on UserInterrupted
    if (s.shockwave !== lastShock.current) {
      lastShock.current = s.shockwave;
      shockUntil.current = t + 0.5;
    }

    // BLUEPRINT #6/#61 — persona MORPH envelope. On a persona switch the
    // field loosens (uMorph ramps to 1) then re-tightens back to 0 over ~1.2s.
    if (s.persona !== lastPersona.current) {
      lastPersona.current = s.persona;
      morphUntil.current = t + 1.2;
    }
    if (t < morphUntil.current) {
      // 1 at the switch → 0 at the end; ease so it snaps loose then settles
      const k = (morphUntil.current - t) / 1.2;
      uniforms.uMorph.value = k * k;
    } else {
      uniforms.uMorph.value = Math.max(0, uniforms.uMorph.value - delta * 3);
    }

    uniforms.uTime.value = t;
    uniforms.uMouth.value = THREE.MathUtils.lerp(uniforms.uMouth.value, s.mouth, 0.35);
    uniforms.uFlash.value = t < flashUntil.current ? 1 : Math.max(0, uniforms.uFlash.value - delta * 6);

    // phase spin: idle .2 / listening .6 / thinking 1.6 / speaking 1.0 (§3)
    const phaseSpin = { IDLE: 0.2, LISTENING: 0.6, THINKING: 1.6, SPEAKING: 1.0 }[s.phase];
    uniforms.uSpin.value = THREE.MathUtils.lerp(
      uniforms.uSpin.value,
      phaseSpin * theme.motion,
      0.08
    );

    // persona color morph (smooth)
    _colorTarget.set(theme.primary);
    _hiTarget.set(theme.hi);
    uniforms.uColor.value.lerp(_colorTarget, Math.min(1, delta * 6));
    uniforms.uColorHi.value.lerp(_hiTarget, Math.min(1, delta * 6));

    // shockwave → flash red
    if (t < shockUntil.current) {
      uniforms.uColor.value.lerp(_colorTarget.set("#EF4444"), 0.5);
    }

    // idle breathing
    const breathTarget = s.phase === "IDLE" ? 1 + 0.035 * Math.sin(t * Math.PI * 2 * theme.breathHz) : 1;
    uniforms.uBreath.value = THREE.MathUtils.lerp(uniforms.uBreath.value, breathTarget, 0.2);

    // ── emotion → visual (the "alive" factor) ──────────────────────────────
    // energy agitates turbulence; warmth lifts glow; humor/curiosity shift hue.
    const emo = s.emotion;
    uniforms.uEnergy.value = THREE.MathUtils.lerp(uniforms.uEnergy.value, emo.energy, 0.06);
    uniforms.uGlow.value = THREE.MathUtils.lerp(uniforms.uGlow.value, emo.warmth, 0.06);
    // hue: curiosity pulls toward cyan/blue, humor toward magenta — subtle ±0.35rad
    const hueTarget = (emo.curiosity - 0.5) * -0.4 + (emo.humor - 0.5) * 0.3;
    uniforms.uHueShift.value = THREE.MathUtils.lerp(uniforms.uHueShift.value, hueTarget, 0.04);

    // listening — core leans into YOUR voice: mic RMS while LISTENING
    const listenTarget = s.phase === "LISTENING" ? Math.min(1, s.wake.rms * 5) : 0;
    uniforms.uListen.value = THREE.MathUtils.lerp(uniforms.uListen.value, listenTarget, 0.15);

    // ── BLUEPRINT #7 — meaningful particles: one gesture per phase ─────────
    // Calm mode / prefers-reduced-motion softens every gesture to a whisper
    // (the phase is still legible, just gentle).
    const calm = s.calmMode ||
      (typeof window !== "undefined" && window.matchMedia("(prefers-reduced-motion: reduce)").matches);
    const soften = calm ? 0.35 : 1;

    // VOICE → outward pulse. Gated by SPEAKING and scaled by the mouth
    // envelope so the emission tracks her actual speech, not just the phase.
    const voiceTarget = (s.phase === "SPEAKING" ? 0.4 + 0.6 * s.mouth : 0) * soften;
    uniforms.uVoice.value = THREE.MathUtils.lerp(uniforms.uVoice.value, voiceTarget, 0.2);

    // LISTENING → inward draw. She gathers toward the center to hear you.
    const drawTarget = (s.phase === "LISTENING" ? 1 : 0) * soften;
    uniforms.uDraw.value = THREE.MathUtils.lerp(uniforms.uDraw.value, drawTarget, 0.08);

    // THINKING → orbit. Velocity spools up while THINKING, winds down after;
    // the angle accumulates so the swirl eases in and out instead of snapping.
    const thinking = s.phase === "THINKING";
    const velTarget = thinking ? 1.4 * soften : 0;
    orbitVel.current = THREE.MathUtils.lerp(orbitVel.current, velTarget, thinking ? 0.06 : 0.04);
    orbitAngle.current += orbitVel.current * delta;
    uniforms.uOrbitAngle.value = orbitAngle.current;

    // offline → dim the hologram; object projection → core steps back (Jarvis)
    const dimTarget = s.online ? (s.projected ? 0.3 : 1) : 0.35;
    uniforms.uDim.value = THREE.MathUtils.lerp(uniforms.uDim.value, dimTarget, 0.05);

    if (group.current) {
      group.current.rotation.y += delta * 0.14 * (1 + uniforms.uSpin.value) * theme.motion;
    }
  });

  return (
    <group ref={group}>
      <points>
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
    </group>
  );
}
