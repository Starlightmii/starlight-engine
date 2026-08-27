/**
 * GlyphParticles — she exhales MEANING, not just light.
 *
 * Emotion + behavior driven particle glyphs emitted from the core:
 *   ♥ heart      — warmth / affection
 *   ♪ note       — humor / playfulness
 *   ☹ sad face   — seriousness with low warmth
 *   ⚡ bolt       — high energy / excitement
 *   ✦ sparkle    — default joy (persona-flavored)
 *   ⚙ gear       — THINKING: she's working / using tools
 *   🔍 magnifier  — THINKING / curiosity: she's searching
 *   • soft dot   — calm baseline
 *
 * Persona flavor: zero_two leans hearts/notes (playful), moonlight leans
 * sparkles/dots (serene). Gears spin. Pooled, zero per-frame allocation,
 * additive blending, canvas-drawn glyph atlas (no assets, no font deps).
 */
import { useMemo, useRef } from "react";
import { useFrame } from "@react-three/fiber";
import * as THREE from "three";
import { useHolo, QUALITY_SCALE, type HoloState } from "../store/holo";
import { PERSONA_THEME } from "./Core";

const POOL = 260;
const CORE_R = 1.02;

// glyph indices into the 4×2 atlas
const DOT = 0, HEART = 1, SPARK = 2, SAD = 3, GEAR = 4, MAG = 5, NOTE = 6, BOLT = 7;

// per-glyph tint ("" = persona primary)
const GLYPH_TINT: Record<number, string> = {
  [HEART]: "#FB7185", [SAD]: "#60A5FA", [GEAR]: "#67E8F9", [MAG]: "#67E8F9",
  [NOTE]: "#F9A8D4", [BOLT]: "#FDE047",
};

// ─── glyph atlas: 4×2 grid of 128px cells, white shapes on transparent bg ──
function makeAtlas(): HTMLCanvasElement {
  const c = document.createElement("canvas");
  c.width = 512; c.height = 256;
  const ctx = c.getContext("2d")!;
  ctx.fillStyle = "#fff"; ctx.strokeStyle = "#fff";

  const cell = (i: number, fn: (g: CanvasRenderingContext2D) => void) => {
    ctx.save();
    ctx.translate((i % 4) * 128 + 64, Math.floor(i / 4) * 128 + 64);
    fn(ctx);
    ctx.restore();
  };

  cell(DOT, (g) => {
    const r = g.createRadialGradient(0, 0, 0, 0, 0, 40);
    r.addColorStop(0, "rgba(255,255,255,1)");
    r.addColorStop(0.4, "rgba(255,255,255,0.55)");
    r.addColorStop(1, "rgba(255,255,255,0)");
    g.fillStyle = r;
    g.beginPath(); g.arc(0, 0, 40, 0, 7); g.fill();
  });

  cell(HEART, (g) => {
    g.scale(0.62, 0.62); g.translate(-75, -72);
    g.beginPath();
    g.moveTo(75, 40);
    g.bezierCurveTo(75, 37, 70, 25, 50, 25);
    g.bezierCurveTo(20, 25, 20, 62.5, 20, 62.5);
    g.bezierCurveTo(20, 80, 40, 102, 75, 120);
    g.bezierCurveTo(110, 102, 130, 80, 130, 62.5);
    g.bezierCurveTo(130, 62.5, 130, 25, 100, 25);
    g.bezierCurveTo(85, 25, 75, 37, 75, 40);
    g.closePath(); g.fill();
  });

  cell(SPARK, (g) => {
    g.beginPath();
    g.moveTo(0, -44); g.lineTo(9, -9); g.lineTo(44, 0); g.lineTo(9, 9);
    g.lineTo(0, 44); g.lineTo(-9, 9); g.lineTo(-44, 0); g.lineTo(-9, -9);
    g.closePath(); g.fill();
  });

  cell(SAD, (g) => {
    g.lineWidth = 7; g.lineCap = "round";
    g.beginPath(); g.arc(0, 0, 38, 0, Math.PI * 2); g.stroke();
    g.beginPath(); g.arc(-14, -10, 5.5, 0, 7); g.fill();
    g.beginPath(); g.arc(14, -10, 5.5, 0, 7); g.fill();
    g.lineWidth = 6.5;
    g.beginPath(); g.arc(0, 34, 15, Math.PI * 1.12, Math.PI * 1.88); g.stroke();
  });

  cell(GEAR, (g) => {
    for (let k = 0; k < 8; k++) {
      g.save(); g.rotate((k * Math.PI) / 4);
      g.fillRect(-8, -48, 16, 18);
      g.restore();
    }
    g.beginPath(); g.arc(0, 0, 34, 0, Math.PI * 2); g.fill();
    g.globalCompositeOperation = "destination-out";
    g.beginPath(); g.arc(0, 0, 14, 0, Math.PI * 2); g.fill();
  });

  cell(MAG, (g) => {
    g.lineWidth = 9; g.lineCap = "round";
    g.beginPath(); g.arc(-7, -7, 25, 0, Math.PI * 2); g.stroke();
    g.lineWidth = 11;
    g.beginPath(); g.moveTo(11, 11); g.lineTo(36, 36); g.stroke();
  });

  cell(NOTE, (g) => {
    g.save(); g.translate(-11, 28); g.rotate(-0.3);
    g.beginPath(); g.ellipse(0, 0, 14, 10, 0, 0, Math.PI * 2); g.fill();
    g.restore();
    g.fillRect(1, -32, 6, 60);
    g.beginPath();
    g.moveTo(7, -32);
    g.bezierCurveTo(24, -28, 26, -14, 16, -2);
    g.lineTo(7, -10);
    g.closePath(); g.fill();
  });

  cell(BOLT, (g) => {
    g.beginPath();
    g.moveTo(8, -44); g.lineTo(-22, 6); g.lineTo(-4, 6);
    g.lineTo(-8, 44); g.lineTo(24, -8); g.lineTo(4, -8);
    g.closePath(); g.fill();
  });

  return c;
}

// ─── glyph choice: phase first (behavior), then emotion, then persona ──────
function pickGlyph(s: HoloState): number {
  const e = s.emotion;
  const r = Math.random();
  if (s.phase === "THINKING") {
    // she's working: tools + search, sparks for the odd idea
    if (r < 0.45) return GEAR;
    if (r < 0.8) return MAG;
    return SPARK;
  }
  const playful = s.persona === "zero_two";
  if (e.warmth >= 0.6 && r < (playful ? 0.55 : 0.4)) return HEART;
  if (e.humor >= 0.55 && r < 0.5) return NOTE;
  if (e.energy >= 0.65 && r < 0.45) return BOLT;
  if (e.curiosity >= 0.6 && r < 0.35) return MAG;
  if (e.seriousness >= 0.6 && e.warmth < 0.45 && r < 0.45) return SAD;
  if (r < (playful ? 0.35 : 0.55)) return SPARK;
  return DOT;
}

const VERT = /* glsl */ `
attribute vec3 aColor;
attribute float aGlyph;
attribute float aFade;
attribute float aSize;
attribute float aRot;
uniform float uScale;
varying vec3 vColor;
varying float vGlyph;
varying float vFade;
varying float vRot;
void main() {
  vColor = aColor; vGlyph = aGlyph; vFade = aFade; vRot = aRot;
  vec4 mv = modelViewMatrix * vec4(position, 1.0);
  gl_PointSize = aSize * (uScale / -mv.z);
  gl_Position = projectionMatrix * mv;
}`;

const FRAG = /* glsl */ `
uniform sampler2D uAtlas;
varying vec3 vColor;
varying float vGlyph;
varying float vFade;
varying float vRot;
void main() {
  // rotate point-coord around center (spinning gears/notes)
  vec2 pc = gl_PointCoord - 0.5;
  float cs = cos(vRot), sn = sin(vRot);
  pc = vec2(pc.x * cs - pc.y * sn, pc.x * sn + pc.y * cs) + 0.5;
  float col = mod(vGlyph, 4.0);
  float row = floor(vGlyph / 4.0);
  vec2 uv = vec2((col + pc.x) / 4.0, ((row + 1.0) - pc.y) / 2.0);
  float a = texture2D(uAtlas, uv).a * vFade;
  gl_FragColor = vec4(vColor * a, a);
}`;

export default function GlyphParticles() {
  const emitAcc = useRef(0);
  const lastWakeFlash = useRef(0);

  const buf = useMemo(() => {
    const positions = new Float32Array(POOL * 3);
    const colors = new Float32Array(POOL * 3);
    const glyphs = new Float32Array(POOL);
    const fades = new Float32Array(POOL);
    const sizes = new Float32Array(POOL);
    const rots = new Float32Array(POOL);
    const velocities = new Float32Array(POOL * 3);
    const rotSpeed = new Float32Array(POOL);
    const life = new Float32Array(POOL);
    const maxLife = new Float32Array(POOL);
    for (let i = 0; i < POOL; i++) positions[i * 3 + 1] = -999;
    return { positions, colors, glyphs, fades, sizes, rots, velocities, rotSpeed, life, maxLife };
  }, []);

  const geometry = useMemo(() => {
    const g = new THREE.BufferGeometry();
    g.setAttribute("position", new THREE.BufferAttribute(buf.positions, 3));
    g.setAttribute("aColor", new THREE.BufferAttribute(buf.colors, 3));
    g.setAttribute("aGlyph", new THREE.BufferAttribute(buf.glyphs, 1));
    g.setAttribute("aFade", new THREE.BufferAttribute(buf.fades, 1));
    g.setAttribute("aSize", new THREE.BufferAttribute(buf.sizes, 1));
    g.setAttribute("aRot", new THREE.BufferAttribute(buf.rots, 1));
    return g;
  }, [buf]);

  const material = useMemo(() => {
    const tex = new THREE.CanvasTexture(makeAtlas());
    tex.needsUpdate = true;
    return new THREE.ShaderMaterial({
      uniforms: { uAtlas: { value: tex }, uScale: { value: 1000 } },
      vertexShader: VERT,
      fragmentShader: FRAG,
      transparent: true,
      blending: THREE.AdditiveBlending,
      depthWrite: false,
    });
  }, []);

  const tmpColor = useMemo(() => new THREE.Color(), []);

  useFrame((state, delta) => {
    const s = useHolo.getState();
    const theme = PERSONA_THEME[s.persona];
    const { positions, colors, glyphs, fades, sizes, rots, velocities, rotSpeed, life, maxLife } = buf;

    // AUDIT §38/§39 — glyphs are decorative: cap the live pool on low tiers.
    // Only the first `active` slots ever emit, and the draw range matches,
    // so no buffer rebuild is needed when the tier changes.
    const active = Math.floor(POOL * QUALITY_SCALE[s.qualityTier].glyphs);
    geometry.setDrawRange(0, active);

    // projection scale: world-size → device px (updated for resize/dpr)
    const cam = state.camera as THREE.PerspectiveCamera;
    material.uniforms.uScale.value =
      (state.size.height * state.viewport.dpr) / (2 * Math.tan(THREE.MathUtils.degToRad(cam.fov) / 2));

    const emit = (glyph: number, ring = false) => {
      for (let i = 0; i < active; i++) {
        if (life[i] > 0) continue;
        const theta = ring ? (i / 22) * Math.PI * 2 : Math.random() * Math.PI * 2;
        const phi = ring ? Math.PI / 2 : Math.acos(2 * Math.random() - 1);
        const dx = Math.sin(phi) * Math.cos(theta);
        const dy = ring ? (Math.random() - 0.5) * 0.3 : Math.cos(phi);
        const dz = Math.sin(phi) * Math.sin(theta);
        positions[i * 3] = dx * CORE_R;
        positions[i * 3 + 1] = dy * CORE_R;
        positions[i * 3 + 2] = dz * CORE_R;
        const speed = 0.45 + Math.random() * 0.65 + s.mouth * 0.5;
        velocities[i * 3] = dx * speed + (Math.random() - 0.5) * 0.15;
        velocities[i * 3 + 1] = dy * speed + 0.22 + Math.random() * 0.2;
        velocities[i * 3 + 2] = dz * speed + (Math.random() - 0.5) * 0.15;
        glyphs[i] = glyph;
        const shaped = glyph !== DOT;
        sizes[i] = shaped ? 0.10 + Math.random() * 0.06 : 0.06 + Math.random() * 0.04;
        rotSpeed[i] = glyph === GEAR ? (Math.random() < 0.5 ? -1 : 1) * (1.0 + Math.random())
          : glyph === MAG || glyph === NOTE ? (Math.random() - 0.5) * 1.4
          : (Math.random() - 0.5) * 0.4;
        rots[i] = Math.random() * Math.PI * 2;
        maxLife[i] = 1.0 + Math.random() * 1.0;
        life[i] = maxLife[i];
        // color: per-glyph tint or persona primary
        tmpColor.set(GLYPH_TINT[glyph] || theme.primary);
        colors[i * 3] = tmpColor.r; colors[i * 3 + 1] = tmpColor.g; colors[i * 3 + 2] = tmpColor.b;
        return;
      }
    };

    // wake burst: a ring of sparkles when she wakes
    if (s.wakeFlash !== lastWakeFlash.current) {
      lastWakeFlash.current = s.wakeFlash;
      for (let k = 0; k < 22; k++) emit(SPARK, true);
    }

    // continuous emission: speaking ∝ mouth; thinking = steady tool glyphs
    const speaking = s.mouth > 0.04;
    const thinking = s.phase === "THINKING";
    let rate = 0;
    if (speaking) rate = 26 + s.mouth * 120;
    else if (thinking) rate = 10;
    if (rate > 0) {
      emitAcc.current += delta * rate;
      let n = Math.floor(emitAcc.current);
      emitAcc.current -= n;
      while (n-- > 0) emit(pickGlyph(s));
    }

    // advance + fade
    const dim = s.online ? 1 : 0.3;
    for (let i = 0; i < POOL; i++) {
      if (life[i] <= 0) continue;
      life[i] -= delta;
      if (life[i] <= 0) {
        positions[i * 3 + 1] = -999;
        fades[i] = 0;
        continue;
      }
      positions[i * 3] += velocities[i * 3] * delta;
      positions[i * 3 + 1] += velocities[i * 3 + 1] * delta;
      positions[i * 3 + 2] += velocities[i * 3 + 2] * delta;
      velocities[i * 3] *= 0.985;
      velocities[i * 3 + 1] *= 0.985;
      velocities[i * 3 + 2] *= 0.985;
      rots[i] += rotSpeed[i] * delta;
      const f = life[i] / maxLife[i];
      fades[i] = f * f * dim;
    }

    geometry.attributes.position.needsUpdate = true;
    geometry.attributes.aFade.needsUpdate = true;
    geometry.attributes.aRot.needsUpdate = true;
    geometry.attributes.aGlyph.needsUpdate = true;
    geometry.attributes.aSize.needsUpdate = true;
    geometry.attributes.aColor.needsUpdate = true;
  });

  return <points geometry={geometry} material={material} frustumCulled={false} />;
}
