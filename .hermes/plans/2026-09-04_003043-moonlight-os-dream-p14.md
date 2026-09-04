# MOONLIGHT OS — The Dream, Codified (P14)

**Goal:** close every gap between the vision doc (PART II §0–22) and the current holo-deck
build — without regressing the P13 golden-look restore, the two live universes, or the
read-only client contract.

---

## Current context / assumptions

- Repo: `~/Projects/starlight`, frontend `holo-deck/` (Vite + React + three.js + zustand).
- Production: `starlight-holo.service` serves `holo-deck/dist/` on :5174 (`server.mjs`, proxy
  map `/engine /asr /tts /fast /router /moon`). Dev: `vite` on :5177. Client is strictly
  read-only (GET/SSE only) — **no new write endpoints anywhere in this plan.**
- P13 shipped the golden restore: exact v1 hues/dot sizes, `legacyLook` toggle (default ON),
  two live universes (Moonlight / Zero Two) as a binary star, shared-memory bridge correctly
  attached (commit 77fde6c). **Do not touch palette values, uLegacy math, or bridge
  attachment** — regressions there are instant fails and the P13 verifiers will catch them.
- Verified live today: engine :8771 `/health` OK (uptime 9546s);
  `/memory/search?q=mic` → `{"query":"mic","results":"[i] No results for 'mic'"}` (real
  endpoint, offline-safe).
- Zustand store `src/store.ts` (1103 lines) already has: full lifeState machine (SLEEPING /
  WAKE / INTERRUPTED via SSE events), 6-axis emotion wired to shader uniforms (uEnergy /
  uWarmth / uHumor / uCnf / uSrs / uCur — scene.tsx tick ~L675–700), view modes, tiers,
  pause, sleep timer, reconnect ladder, mock cycle, observer heartbeat.
- `src/scene.tsx` (881 lines): both universes, shape morph 1–4, starfield, tick rings,
  connection web, hover-repel / click-ripple / drag-spin-inertia / wheel-zoom /
  dblclick-persona-swap, legacy camera ease, `__holoSceneCam` + `__holoPalette` debug helpers.
- `src/mindgraph.tsx` (885 lines): GLOBAL view, G/ESC warp, M demo-recall timeline
  (candidates → winner → lit path winner→hub→core), REAL recall on ASRCompleted with fuzzy
  retry ladder, search box (Enter → `/engine/memory/search`, ESC clears), camera mirror that
  reads `__holoSceneCam` every frame (P13-D graph-root anchoring).
- `src/panels.tsx`: TopBar (persona, wake chip, MODE, STATE pill, LIVE/DEMO/OFFLINE, clock),
  VoicePanel (RMS, VAD, wake scores + thresholds, spectrum, emotion ENR/WRM/HUM/CNF/CUR/SRS),
  PerfPanel (GPU/VRAM/trend, services dots with ports, latency vs targets), BottomPanel
  transcript, DebugTicker (E), SideTelemetry (GLOBAL), WarpCaption, HelpOverlay, Options.
- `src/boot.tsx`: staged boot lines, SSE/LIVE or OFFLINE observer ending, fade. No skip.
- Fonts: styles.css names Rajdhani / Share Tech Mono but nothing loads them (no @font-face,
  no import) — they silently fall back to generic monospace today.
- Keyboard map today: V/A/B views · E debug · R voice registry · H UI · O options · 1–4
  shapes · C gestures · F tier · SPACE pause · ? help · G/ESC warp · M demo recall.

## Gap analysis — doc §0–22 vs. shipped code

Most of PART II is ALREADY SHIPPED (P5–P13). Verified present, no work needed:
§5/§6/§7 panels, §8 sphere+galaxy+captions+interactions, §9 life states, §10 emotion mapping
(all six uniforms live), §11 gestures (conductor + pip skeleton), §13 recall, §14 search,
§15 warp (basic), §17 offline observer, §18 side telemetry, §20 tiers/auto-degrade.

The REAL remaining gaps — this plan's entire scope:

| # | Doc § | Gap |
|---|-------|-----|
| G1 | §3 | Fonts never actually load (no @font-face/import). |
| G2 | §4 | TopBar shows persona name, not the MOONLIGHT brand wordmark. |
| G3 | §4 | MODE badge never shows GLOBAL (reads `view` only). |
| G9 | §12 | Shift+drag pan missing. |
| G10 | §12 | Click empty space = return to core — missing. |
| G13 | §15 | Warp captions incomplete: has ENTERING GLOBAL / ENTERING ZERO TWO, lacks ENTERING MOONLIGHT + RETURNING TO CORE. |
| G14 | §16 | Boot lines are generic, not the doc's "STARLIGHT OS v0.4" set; boot not skippable on click. |
| G17 | §19 | Camera is static: idle drift + speaking breath missing. |
| G20 | §2 | Panels are rounded rects; doc wants corner-bracket glass shards with 1px glow. |

## Approach

Nine surgical, independent, verifiable tasks — one commit each, cheapest-risk first
(cosmetics → interaction → camera last, since camera feeds the graph-root anchoring).
All work lands in existing files; the only new files are small playwright verify scripts
following the existing `scripts/verify_*.mjs` pattern (chromium `--use-gl=angle`, drive
`:5177/?mock=1`, freeze the mock cycle via `window.__holoMockPaused = true` before direct
store drives — same as `verify_dream.mjs` — or timing flakes return).

---

## Task 1 — Load the fonts for real (G1)

**Files:** `holo-deck/index.html`, (styles.css stacks already correct)

`index.html` `<head>`, after the `<meta name="theme-color">` line, add:

```html
    <link rel="preconnect" href="https://fonts.googleapis.com" />
    <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin />
    <link
      href="https://fonts.googleapis.com/css2?family=Rajdhani:wght@500;600;700&family=Share+Tech+Mono&display=swap"
      rel="stylesheet"
    />
```

**Orbitron is deliberately NOT loaded.** The doc names it, but the user's standing taste
(profile: hates sci-fi fonts — Orbitron explicitly listed) wins, and the doc also names
Rajdhani, which is the v1-approved look. Flag this decision in the commit message and final
report so the user can overrule (flip = add one family to the URL + put it first in
`.head-font`).

Existing CSS stacks (`.mono`, `.head-font`, `:root`) already reference these families — no
CSS change needed. Offline, the CDN link fails silently and monospace fallbacks apply; zero
functional risk.

**Verify:** `curl -s http://127.0.0.1:5177/ | grep -c fonts.googleapis` → 2. New script
`scripts/verify_p14_fonts.mjs`: load `:5177/?mock=1`, wait 2s, assert
`document.fonts.check('12px Rajdhani') && document.fonts.check("12px 'Share Tech Mono'")`
→ print `FONTS OK`.

## Task 2 — TopBar wordmark + persona tag (G2)

**File:** `holo-deck/src/panels.tsx` — TopBar's first `.panel` div (L40–47).

Current block:

```tsx
      <div className="panel" style={{ display: "flex", alignItems: "center", gap: 12, minWidth: 0, flex: "0 0 auto" }}>
        <span className="head-font" style={{ fontSize: 18, letterSpacing: "0.16em", color, transition: "color 0.8s" }}>
          {persona === "zero_two" ? "ZERO TWO" : "MOONLIGHT"}
        </span>
        <span className="mono" style={{ fontSize: 9, color: "var(--text-dim)" }}>"{wakePhrase}"</span>
        <span className="mono" style={{ fontSize: 8, color, letterSpacing: "0.14em", opacity: 0.8, border: "1px solid var(--glass-border)", borderRadius: 3, padding: "1px 6px" }}>
          {dominantEmotion(useHolo.getState().emotion)}
        </span>
      </div>
```

Replace ONLY the wordmark span's child — the persona-conditional — with the literal brand,
and insert one secondary persona tag right after it. The wake chip and emotion chip stay
byte-identical:

```tsx
        <span className="head-font" style={{ fontSize: 18, letterSpacing: "0.16em", color, transition: "color 0.8s" }}>
          MOONLIGHT
        </span>
        <span className="mono" style={{ fontSize: 9, color: "var(--text-dim)", letterSpacing: "0.1em" }}>
          {persona === "zero_two" ? "ZERO TWO ONLINE" : "MOONLIGHT ONLINE"}
        </span>
```

The wordmark keeps its persona-tinted `color` + transition (beloved existing detail: the
brand re-tints pink when Zero Two fronts). Persona identity stays readable at a glance via
the new secondary tag.

**Verify** (`scripts/verify_p14_topbar.mjs`): assert
`document.querySelector('.hud .head-font').textContent === 'MOONLIGHT'`; swap persona via
`window.__holoAppStore.getState().togglePersona()` → secondary tag flips to
`ZERO TWO ONLINE` and wordmark color style changes.

## Task 3 — MODE badge shows GLOBAL (G3)

**File:** `holo-deck/src/panels.tsx` — MODE badge (L48–50).

Add `const graphView = useHolo((s) => s.graphView);` to TopBar's selector cluster (L16–26),
then change the badge body from `MODE {view.toUpperCase()}` to:

```tsx
        MODE {graphView === "GLOBAL" ? "GLOBAL" : view.toUpperCase()}
```

(WARP is a 1–2s transient between PERSONA/GLOBAL; showing the destination `GLOBAL` during
it is fine — doc §4 lists exactly SPHERE / GALAXY / ASCII / GLOBAL.)

**Verify:** same topbar script: press `g` → badge reads `MODE GLOBAL`; `Escape` → back to
`MODE SPHERE`.

## Task 4 — Shift+drag pans (G9)

**File:** `holo-deck/src/scene.tsx` — mouse rig (~L470–520).

Current `onDrag`:

```tsx
    const onDrag = (e: MouseEvent) => {
      if (!drag) return;
      spinVel = THREE.MathUtils.clamp(spinVel + (e.clientX - drag.x) * 0.02, -6, 6);
      drag = { x: e.clientX, y: e.clientY };
    };
```

Replace with:

```tsx
    const onDrag = (e: MouseEvent) => {
      if (!drag) return;
      if (e.shiftKey) {
        // P14 §12: shift+drag = pan (camera target shifts; universes stay put)
        panX = THREE.MathUtils.clamp(panX + (e.clientX - drag.x) * 0.012, -6, 6);
        camY = THREE.MathUtils.clamp(camY - (e.clientY - drag.y) * 0.012, 0.5, 10);
        drag = { x: e.clientX, y: e.clientY };
        return;
      }
      spinVel = THREE.MathUtils.clamp(spinVel + (e.clientX - drag.x) * 0.02, -6, 6);
      drag = { x: e.clientX, y: e.clientY };
    };
```

Add `let panX = 0;` next to `let camY = 2.6;` (~L572). Change the tick's camera line (L843)
from `camera.position.set(0, camY, camZ);` to `camera.position.set(panX, camY, camZ);`.

**Critical follow-through (P13-D root anchoring):** the mind graph reads
`window.__holoSceneCam()` every frame to glue its roots to the spheres. That helper
(scene.tsx ~L274) returns `camera.position` — since pan now changes camera.position, the
mirror picks it up automatically. But READ the consumer in `mindgraph.tsx` (grep
`__holoSceneCam`) before landing: if it assumes x≈0 anywhere (e.g. subtracts a fixed
center), pan will detach the roots and the P13-B/P13-D verifiers will go red — fix the
consumer in the same commit if so.

**Verify** (`scripts/verify_p14_interact.mjs`): mouse down at center, shift+move +200px →
`__holoSceneCam().x` changed and ≠ 0; release, plain drag → spin works as before (spin is
visual — assert via `spinVel` proxy: `__holoSceneCam` unchanged during drag without shift…

simpler: after shift-pan, `__holoSceneCam().x !== 0` AND `document.querySelector('#sphere-stage canvas')`
still exists (scene alive). Then press `g` → graph renders with roots still touching the
spheres (visual: screenshot, compare root pixel columns to sphere centers — the P13
verifiers already assert root attachment; run them after this task).

## Task 5 — Click empty space returns to core (G10)

**File:** `holo-deck/src/scene.tsx` — `onClick` (L502–520).

Current click: always ripple + `clickRipple++`; dblclick toggles persona. Add an empty-space
branch: `onMove` already raycasts onto `hoverPlane` → `hitPoint` and gates "hovering" on
`|x|<9 && |y|<5`. Reuse that gate in `onClick`: if `!hovering` (pointer not over either
universe's disc), treat as empty → ease camera home instead of rippling.

```tsx
    const onClick = () => {
      const now = performance.now();
      if (now - lastClick < 320) { useHolo.getState().togglePersona(); lastClick = 0; return; }
      lastClick = now;
      if (!hovering) {
        // P14 §12: click empty space = return to core (eased reset, never snapped)
        panX = 0; zoom = 1; camY = 2.6;
        return;
      }
      const uni = universes.find((u) => u.key === (hitPoint.x >= 0 ? "zero_two" : "moonlight"));
      if (uni) {
        uni.uniforms.uRippleOrigin.value.set(
          (hitPoint.x - UNIVERSE_OFFSET[uni.key]) / UNIVERSE_SCALE,
          hitPoint.y / UNIVERSE_SCALE, 0,
        );
        uni.uniforms.uRipple.value = 0.001;
      }
      useHolo.setState((s) => ({ clickRipple: s.clickRipple + 1 }));
    };
```

`zoom`, `camY`, `panX` are the same eased locals the tick already lerps toward — setting
them IS the eased reset (the tick eases camera toward them every frame; confirm by reading
the tick's zoom/cam handling ~L830–848 — if zoom is applied via a different local, set that
one).

**Verify:** wheel-zoom out hard (zoom hits clamp), shift-pan away, click far corner →
`__holoSceneCam()` returns to ≈{0, 2.6, default-z} over ~1s (poll twice 500ms apart,
second read ≈ home values). Spheres never snap (intermediate read differs from home).

## Task 6 — Boot lines + skippable (G14)

**File:** `holo-deck/src/boot.tsx`.

Replace the `LINES` array (L9–14) with the doc §16 set:

```ts
const LINES = [
  "STARLIGHT OS v0.4",
  "wake cores… OK",
  "voice cores… OK",
  "biometric gate… ARMED",
  "gesture bus… STANDBY",
];
```

Make it skippable: the component's root `<div className="boot">` gets
`onClick={() => { setStep(LINES.length); setFading(true); onDone(); }}` and
`style={{ ...existing, cursor: "pointer" }}` (the existing step-effect cleanup clears the
pending timeout). Check `.boot`'s z-index in styles.css (~L100 area) — it must sit above
the HUD's `z-index: 10`; if not, add `zIndex: 60` inline. Keep current pacing (5 × 170ms +
650ms fade ≈ 1.5s — under the doc's 2.5s ceiling; fast beats fake-typing).

The trailing SSE/LIVE/OFFLINE status line (the part that reads engine truth) stays exactly
as is — only the five cosmetic lines change.

**Verify** (`scripts/verify_p14_boot.mjs`): fresh load → the five lines appear in order
(poll `.boot` text content at 400ms intervals); click mid-boot → `.boot` gone and
`window.__holoAppStore.getState().booted === true` immediately; fresh load, no click →
fades at ~1.5s and `booted === true`.

## Task 7 — Complete warp captions (G13)

**Files:** `holo-deck/src/store.ts`, `src/mindgraph.tsx`, `src/panels.tsx`.

Doc §8 wants all four: "ENTERING MOONLIGHT", "ENTERING ZERO TWO", "ENTERING GLOBAL",
"RETURNING TO CORE". Current WarpCaption hardcodes two from persona.

1. **store.ts:** next to `graphView` (~L327) add `warpCaption: string;` to the interface and
   `warpCaption: "",` to the initial state (~L520 area).
2. **mindgraph.tsx** warp start sites (L603–606): each `setViewBoth("WARP")` call gains a
   caption set:
   - G from PERSONA → `useHolo.setState({ warpCaption: "ENTERING GLOBAL" })`
   - G/ESC from GLOBAL → `useHolo.setState({ warpCaption: "RETURNING TO CORE" })`
   (If warpT ends and view settles, existing caption-hide logic already covers clearing —
   check WarpCaption's current hide condition and clear `warpCaption` there too.)
3. **panels.tsx** WarpCaption (L400–417): replace the derived `caption` with
   `const caption = useHolo((s) => s.warpCaption);` (keep the render/style logic).
4. **Persona swap during GLOBAL** (doc's "ENTERING ZERO TWO"/"ENTERING MOONLIGHT"): in
   `scene.tsx`'s dblclick handler, when `useHolo.getState().graphView !== "PERSONA"`, also
   `useHolo.setState({ warpCaption: persona === "zero_two" ? "ENTERING MOONLIGHT" : "ENTERING ZERO TWO" })`
   (compute the INCOMING persona — togglePersona swaps; check whether the caption should
   read before or after the swap and set accordingly). This is ≤10 lines; if it fights back,
   ship the primary two captions and leave this as a flagged follow-up.

**Verify** (`scripts/verify_p14_warp.mjs`): press `g` → caption element text
`ENTERING GLOBAL` visible during warp (poll at warpT start); `Escape` → `RETURNING TO CORE`.

## Task 8 — Camera idle drift + speaking breath (G17)

**File:** `holo-deck/src/scene.tsx` — tick camera block (L830–848).

Current: `camera.position.set(0, camY, camZ);` (after Task 4: `panX` first arg). Doc §19:
idle = extremely slow drift; speaking = subtle forward/back breath; never dizzying.

Replace with:

```tsx
      // P14 §19: idle drift + speaking breath — amplitudes tiny by design
      const driftT = t * 0.03;                       // full cycle ~3.5 min
      const driftX = Math.sin(driftT) * 0.9;
      const driftY = Math.cos(driftT * 0.7) * 0.35;
      const breathe = st.lifeState === "SPEAKING" ? Math.sin(t * 0.9) * 0.35 : 0;
      camera.position.set(panX + driftX, camY + driftY, camZ + breathe);
      camera.lookAt(panX, 0.4 * camY, 0);
```

- `camZ` is the existing zoom-eased local — confirm the exact local name by reading the
  block before editing (grep `camZ` ~L830).
- `__holoSceneCam` reads camera.position per frame → the mindgraph camera mirror inherits
  drift automatically; roots stay glued (P13-D). The P13 verifiers gate this task.
- If `verify_p13a_old_look` complains about framing, halve the drift amplitudes first;
  disable second. The look restore is sacred.

**Verify** (`scripts/verify_p14_camera.mjs`): idle → `__holoSceneCam()` x/y differ between
two reads 6s apart but stay within ±0.9/±0.35 of home; drive `lifeState` to SPEAKING via
store ingest (mock cycle) → camZ oscillates (two reads 1s apart differ).

## Task 9 — Corner-bracket panels (G20)

**File:** `holo-deck/src/styles.css` — `.panel` rule (L38–44).

Doc §2 wants corner-bracket glass shards. Current: rounded-6px rect. Replace:

```css
.panel {
  position: relative;
  background: var(--panel);
  border: 1px solid var(--glass-border);
  border-radius: 0;
  padding: 8px 12px;
  backdrop-filter: blur(6px);
  min-width: 150px;
}
.panel::before,
.panel::after {
  content: "";
  position: absolute;
  width: 10px;
  height: 10px;
  border-style: solid;
  border-color: rgba(196, 181, 253, 0.55);
  pointer-events: none;
}
.panel::before { top: -1px; left: -1px; border-top-width: 1px; border-left-width: 1px; }
.panel::after { bottom: -1px; right: -1px; border-bottom-width: 1px; border-right-width: 1px; }
```

Brackets: L-corners top-left + bottom-right, mint-tinted 1px. **Taste flag:** the user's
profile lists "brackets" as a sci-fi tell, but the doc mandates them — ship per doc, note
the kill-switch in the report: deleting the `::before/::after` rules (or setting
`border-width: 0` on them) reverts to clean glass in one edit. User's eye-check decides.

**Verify** (`scripts/verify_p14_brackets.mjs`): `getComputedStyle(panel, "::before").borderTopWidth === "1px"`
on the TopBar persona panel; screenshot for the report.

---

## Files to change

| File | Tasks | Nature |
|------|-------|--------|
| `holo-deck/index.html` | 1 | font links |
| `holo-deck/src/styles.css` | 9 | corner brackets |
| `holo-deck/src/panels.tsx` | 2, 3, 7 | wordmark, MODE badge, WarpCaption |
| `holo-deck/src/boot.tsx` | 6 | boot lines + click skip |
| `holo-deck/src/scene.tsx` | 4, 5, 7, 8 | shift-pan, click-empty reset, swap caption, camera drift |
| `holo-deck/src/store.ts` | 7 | warpCaption field |
| `holo-deck/src/mindgraph.tsx` | 4, 7 | __holoSceneCam consumer check, warp caption setters |
| `holo-deck/scripts/verify_p14_*.mjs` | all | 7 new verify scripts (one per task) |

## Tests / validation

Per-task verify scripts above (playwright, mock=1, `__holoMockPaused` freeze before direct
store drives — copy the pattern from `scripts/verify_dream.mjs`). Cadence per task:
write script → see it fail against unpatched code (RED) → implement → script green (GREEN)
→ `npm run build` clean → commit `P14-T<n>: <summary>`.

Regression wall after all tasks (every prior verifier must stay green — especially
`verify_p13a_old_look`, the P13-B root-attachment, and P13-D5 bridge-follows-spheres, since
Tasks 4/8 move the camera that feeds them):

```bash
cd ~/Projects/starlight/holo-deck
npm run build
for s in scripts/verify_p*.mjs; do echo "== $s"; node "$s" || break; done
```

Ship: rebuild `dist/`, `systemctl --user restart starlight-holo`, `xdg-open
http://127.0.0.1:5174/`. Final report must include: commit hash, served bundle name
(`curl -s http://127.0.0.1:5174/ | grep -o 'index-[^"]*\.js'`), verifier tally.

## Risks / tradeoffs / open questions

1. **Camera drift vs golden look (Task 8).** P13 was hard-won; drift moves framing
   continuously. Amplitudes are tiny (≤0.9 on a ~17-unit framing); P13a verifier gates it.
   If red: halve amplitudes, then disable.
2. **Pan vs graph-root anchoring (Task 4).** `__holoSceneCam` feeds the P13-D mirror; pan
   flows through automatically, but any fixed-center assumption in the mindgraph consumer
   detaches roots while panned. Read the consumer first; fix in-commit if needed; P13-B/D
   verifiers gate.
3. **Orbitron dropped vs doc.** User taste (hates sci-fi fonts) over doc §3. Rajdhani kept
   (doc also names it, and it's the v1-approved look). One-line revert if user overrules.
4. **Brackets vs user taste.** Doc mandates, profile dislikes. Ship + one-edit kill-switch +
   flag for eye-check.
5. **TDD shape.** Frontend visual work — playwright scripts per task ARE the tests; no unit
   layer exists in holo-deck and adding one is YAGNI here.
6. **Persona-swap caption during GLOBAL (Task 7 step 4).** ≤10 lines if it cooperates;
   otherwise a flagged follow-up. Primary two captions are the must-ship.
7. **Side telemetry §18.** Already satisfies "in the sky itself" (floating text over the
   void, GLOBAL-only). No change planned; flag in report if user wants it denser/always-on.
8. **Font CDN offline.** Silent fallback to monospace stacks — cosmetic-only degradation.

## Provenance

- Codebase facts: read directly from `~/Projects/starlight/holo-deck/` sources (store.ts,
  scene.tsx, panels.tsx, mindgraph.tsx, boot.tsx, styles.css, index.html, package.json,
  server.mjs, vite.config.ts, verify_dream.mjs) on 2026-09-04; engine health via live curl.
- Vision requirements: the user's "MOONLIGHT OS — THE DREAM & THE INTERFACE" document,
  recovered verbatim (21KB) from state.db via CCR recovery.
- Gap table cross-references every doc §0–22 item against inspected code — P5–P13 already
  shipped most of PART II; this plan covers the nine real gaps.
