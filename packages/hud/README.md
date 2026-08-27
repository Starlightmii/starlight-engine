# HOLO-DECK 🌙

Jarvis/Ultron-DNA holographic companion HUD for the **Moonlight voice engine**.
**Frontend-only** — the engine is strictly read-only. No engine code, endpoints,
configs, or services are touched. All backend access flows through the Vite dev
proxy (zero CORS hacks, zero engine changes).

## Stack
Vite + React 18 + TypeScript + three + @react-three/fiber + zustand. Node tooling only.

## Run
```bash
npm install
npm run dev        # http://127.0.0.1:5199
npm run build      # typecheck + production bundle
```

## Connection layer (vite proxy)
| Prefix    | Target                    | Notes                          |
|-----------|---------------------------|--------------------------------|
| `/engine` | `http://127.0.0.1:8771`   | SSE primary (`/engine/events`), ws:true |
| `/tts`    | `http://127.0.0.1:9880`   | GPT-SoVITS                     |
| `/fast`   | `http://127.0.0.1:9881`   | kokoro-fast-tts                |
| `/asr`    | `http://127.0.0.1:8765`   | WebSocket-only (GET degrades gracefully) |
| `/router` | `http://127.0.0.1:20128`  | returns HTML → reachability probe (any HTTP = up) |

**Events:** PRIMARY = SSE `EventSource('/engine/events')`, exponential-backoff
reconnect (1s→30s). On total loss (>8s silent) → **ENGINE OFFLINE** hologram-dim
overlay, last state preserved.

**REST polls:** `/engine/resources` 1Hz · `/engine/debug/wake` 5Hz ·
`/engine/timeline` 2s · `/engine/health` 5s · `/tts/admin/state` 5s ·
`/fast/health` 5s · `/asr/health` 5s · `/router/health` 5s.

**Tolerant parser:** case-insensitive event names; unknown events land in the
ticker only. Handles WakeDetected, SpeechDetected, ASRPartial, ASRCompleted/
ASRFinished, LLMStarted/Token/Finished, TTSStarted/TTSSentencePlayed/TTSFinished,
AckPlaying, UserInterrupted, SpeakerRejected, VoiceLoopStart/Complete,
ResourceModeChanged, avatar_state.

## Store (zustand, client-side derivation)
`persona · phase · partial · transcript · events[50] · vitals · wakeScores ·
latency · online · uiMode`. Derives what the engine doesn't emit:
- **mouth/audio_level** — envelope simulator (smooth noise × sentence envelope)
  when `avatar_state.mouth` goes stale; advances on TTSSentencePlayed.
- **phase** — WakeDetected→LISTENING, LLMStarted→THINKING, TTSStarted→SPEAKING,
  TTSFinished→IDLE, UserInterrupted→IDLE+shockwave.

## 3D scene (R3F)
- Core: ~4000-point fibonacci sphere, fresnel rim shader, breathes idle, pulses
  with mouth envelope, color = persona (moonlight `#6EE7A0` soft green /
  zero_two `#F87171` red).
- 3 tilted DOTTED orbital rings (P55): soft glowing dots with per-dot twinkle,
  a traveling comet arc, phase-reactive spin (idle .2 / listening .6 /
  thinking 1.6 / speaking 1.0), audio-reactive dot size, warmth-reactive
  brightness, wake flare + expansion, boot assemble ease, reduced-motion
  respect. `?noauto=1` disables the auto-ascii fallback.
- Waveform ring (P56): 64 radial bars from mouth envelope history, tilted into
  the orbital plane with slow drift, amplitude-tinted, silent→invisible.
- Mic ripples (P56): expanding DOTTED circles while LISTENING, rate ∝ wake RMS
  — soft glowing dots that grow as they disperse, matching the orbital rings.
- WakeDetected → 100ms flash + spin-up + nameplate swap. UserInterrupted → red
  shockwave. SpeakerRejected → hex-lock counter.
- **PERF:** dpr cap 1.5, NO bloom/postprocessing (additive = fake glow), pause
  when `document.hidden`, avg fps<24 for 5s → auto ascii mode.

## HUD panels
TopBar (OS + clock + phase chip + nameplate) · Vitals (VRAM bar + budget tick +
5 service dots) · WakeMeter (scores vs 0.3 threshold + spike flash) · Transcript
(rolling partial + LLM tokens + final boxed) · EventTicker (last 20, colored) ·
LatencyPanel (last turn + p95 from `/timeline`) · Controls (READ-ONLY: `[V]`
mode toggle, fps meter).

**EXPERIMENTAL CONTROL** (off by default, clearly labeled): may call ONLY the
pre-existing `POST /engine/voice/test_wake` and `GET /tts/voices`.

## ASCII retro mode (`A` key / auto-fallback)
46-col `<pre>` avatar per persona (moon = round face + moon glyph, zt = horns +
smirk), mouth frames 0-3, blink cycle, emotion brows, mini vitals + transcript.
Zero GPU — the canvas unmounts entirely.

## Boot sequence (2.5s, skippable)
Typed: `STARLIGHT OS v0.4 / wake cores…OK / voice cores…OK / biometric gate…ARMED`
→ rings assemble.

## Simulate mode
`?simulate=1` runs a local scripted conversation loop (wake → ASR partials →
LLM tokens → TTS → occasional interrupt) so the full HUD can be demoed without
engine traffic. In simulate mode the simulator is authoritative for
persona/phase; live `avatar_state` still feeds mouth/emotion.

## Design tokens
bg `#05070A` · grid `rgba(120,200,255,0.05)` · scanlines+vignette CSS overlay ·
Orbitron/Rajdhani headers, Share Tech Mono data · ok `#34D399` warn `#FBBF24`
alert `#EF4444` · corner-bracket glass shards, 1px glow borders, uppercase
micro-labels. NO opaque boxes.

## Drawers (right-edge rail: ◐ ❖ ⚙ ⚡)
All consume **pre-existing** engine endpoints — zero engine changes:
- **PERSONA** — `/capabilities` cards; real switch via pre-existing WS
  `force_persona` (swaps the live TTS voice non-evicting + publishes
  WakeDetected so the core morphs color).
- **MEMORIES** — `/memory/recent` + `/memory/search?q=` vault browser.
- **SETTINGS** — `GET/POST /toggles` hot toggles + `providers.llm` mode
  (local/both/omni) + provider list.
- **TESTS** — WS `synthetic_wake` (both personas), WS `stop_tts` (barge-in),
  `/status` service table, `/metrics` event counters.

## Extra panels
- **EmotionPanel** — 6-axis live bars (energy/warmth/humor/conf/curiosity/
  seriousness) from `avatar_state`.
- **StopButton** — prominent barge-in via pre-existing WS `stop_tts`; glows
  red while speaking; key `[S]`.
- **TopBar** — engine uptime (from `/engine/health`) + WS connection dot.
- **TalkBox** — type to talk via pre-existing `POST /chat` (:8760 loop).
- **ConversationPanel** (💬 left edge) — full turn history: YOU/HER rows,
  per-turn latency chips (asr/llm_ttft/total), voice-vs-text badge, 30-turn
  cap. Seeded from `/timeline` + live `VoiceLoopComplete`.
- **ThinkingTimer** — elapsed seconds while THINKING (perceived-latency
  pattern); amber >4s.
- **BioGate** — biometric voice-print badge: green `VOICEPRINT ✓ · score` /
  red `⬡ REJECTED`, fades after 4s.
- **Toasts** — transient action feedback (persona switch, toggles, errors).
- **Sparklines** — VRAM·90s, RMS·90s, latency·last-40-turns trend lines
  (snapshots → trends).
- **FlightRecorder** — full-width temporal strip: rolling 10-min axis, each
  turn plotted by WHEN it happened; width/height ∝ latency, color ok<2s/
  warn<5s/alert≥5s; ◆ text vs ▮ voice; hover → time+transcript+stage
  breakdown; live "now" cursor pulses with phase. Turns with no timing data
  render as honest dim ticks (never faked).
- **AmbientPulse** — the room breathes: holo grid backdrop opacity follows the
  live audio envelope (real `audio_level` → mouth fallback), zero re-renders.
- **EmotionPanel trajectory** — TRAJECTORY · 120s ribbon: 6 colored polylines
  showing how each emotion axis EVOLVED (snapshot bars + history).
- **SpeakParticles** — she exhales light: pooled 3D particle emitter (240,
  zero alloc/frame) fires from the core surface while she speaks, rate ∝
  mouth envelope, persona-colored, additive fade.
- **NowSpeaking** — karaoke for HER voice: the words she's currently saying,
  current word white+glow, sweep advances only while real audio is audible
  (pauses between sentences). Source: streamed LLM tokens captured at
  LLMFinished.
- **YouSpeaking** — live caption of YOUR words (ASR partial) while LISTENING,
  cyan, blinking cursor. Both sides of the conversation visible.
- **ErrorBoundary** — a render crash shows a themed SYSTEM FAULT screen with
  REINITIALIZE, never a white screen (verified via ?crash=1 self-test).
- **prefers-reduced-motion** — decorative animations disabled for users who
  request reduced motion.
- **State persistence** — uiMode + zen survive reload (localStorage).
- **SoundFX** — subtle synthesized Web Audio cues (wake chime, send blip,
  error thud). OFF by default; enable in Settings → UI SOUND · FRONTEND.
  No assets, no endpoints, never touches her voice.
- **Turn persistence** — conversation + flight-recorder data survive reload
  (localStorage, 30-turn cap, validated on load).
- **MoodBackdrop** — the sky itself feels what she feels. Full-screen shader
  nebula: persona sets the palette (green peace / red love), emotion + working
  style set motion & pattern — calm drift, warm rose bloom + heartbeat, playful
  swirls + sparkle twinkles, energetic flicker, sad desaturated heavy air
  drifting down, working scanlines + data bands. CSS holo grid is persona-
  tinted and drifts while she's THINKING. Persona signatures: MOONLIGHT gets
  aurora curtains of peace, ZERO TWO gets rising embers of love.
- **PanelFrame** — every HUD panel is moveable (drag the ⠿ grip → detaches to
  a fixed position), hideable (✕ → docks in the bottom-left RESTORE TRAY),
  resizable (drag the ◢ corner), double-click the grip to snap back. Layout
  persists in localStorage; ⌘K → "Reset panel layout".
- **DIAMOND ASCII ENGINE (P33)** — a pure real-time ASCII *generator*, not a
  lookup. One pipeline renders everything: 70-char density ramp + **Sobel edge
  detection → directional glyphs** (─ │ ╱ ╲) so outlines stay crisp, per-cell
  true color blended toward the persona tint, gamma-corrected mid-tones.
  Two styles, toggled with **[T]** (persists across reload):
  - **CIRCLE** — rasterizes the LIVE WebGL hologram (core, rings, glyphs,
    projected objects) into edge-aware ASCII. The original, kept.
  - **PERSONA** — a live parametric **anime girl** painted every frame onto an
    offscreen canvas (bezier hair that sways, big eyes with iris + highlights
    that track a drifting gaze, eyelid blinks, mouth speaks with the live
    viseme, head sway + breathing, blush with emotion warmth; Moonlight green
    with a crescent-moon ornament, Zero Two red with twin horns) — then
    diamond-sampled into ASCII. A real live render, not static ASCII art.
- **EMOTION-REACTIVE FACE (P34)** — the persona face reads the FULL 6-axis
  emotion vector from the engine, not just warmth. Each axis drives real
  expression: **energy** → sway/breathing/hair amplitude + speed, **warmth**
  → blush + smile depth, **humor** → happy ^^ squint eyes + grin,
  **confidence** → assured head tilt + brow lift, **curiosity** → eye widen +
  brighter iris sparkle, **seriousness** → brow furrow + mouth tension.
  Axes ease toward the live value (~1.5s settle) so she *transitions* into a
  feeling instead of snapping — she reacts like a real live girl.
- **INTERACTIVE PRESENCE (P35)** — she's aware of YOU. Her gaze **follows
  your cursor** while it moves (drifts when you're idle); **click her face**
  and she reacts — startled widen, little "o" mouth, blush spike, quick head
  shake that decays in ~0.8s. And she **presents her constructions**: in
  PERSONA mode a live ASCII preview of the projected object renders beside
  her (sampled from the same WebGL scene, labeled ◈ NOUN), so objects and
  persona are linked in one view.
- **LIVING EMOTION (P36)** — her feelings are never frozen. When the real
  engine isn't delivering emotion (sim mode, or an engine without the
  channel), a phase-driven emotion simulator derives them from what she's
  DOING: IDLE→calm · LISTENING→curious · THINKING→focused · SPEAKING→warm,
  flavored by persona (moonlight gentle peace / zero_two playful love) and
  breathed with slow organic noise. Eases toward each target (~2s settle) so
  the emotion-reactive face (P34) is always alive and meaningful. The real
  engine always wins while its emotion is fresh (2s window).
- **SHE SPEAKS IN ASCII (P37)** — in PERSONA mode her words appear beside her
  as a hand-drawn ASCII speech bubble (╭─╮ frame + tail), typewriter-style at
  ~20ch/s, held 1.6s after she stops, then gone. Floating emotion emotes
  (♪ ♥ ☆ ? ! … ✦) rise from around her head, picked from her LIVE emotion
  vector — warmth→♥, humor→♪☆, curiosity→?, seriousness→…, energy→✦,
  poke→!, speaking→♪ — so you can see what she feels, not just her face.
- **WAVE PERSONA ENGINE (P40)** — a third render mode ([W] / [V] cycle):
  she is not ASCII, not a 3D model, not a portrait with a glow — she is a
  LIVE WAVE-FIELD PERSONA. Thousands of thin luminous filaments continuously
  form the face on pure black: identity stays stable while the surface flows.
  The parametric anime face (emotion/gaze/blink/viseme/breathing) is the
  IDENTITY FIELD — an invisible sculpture the waves reveal. Edges (eyes,
  brows, jaw, hair, horns) glow brightest, face interior stays darker →
  volumetric holographic depth. Edges dissolve into particles. State-driven:
  LISTENING = brighter + particles drift inward · THINKING = slower + data
  specks orbit · SPEAKING = waves synced to the mouth viseme. Persona switch
  = one consciousness changing form (palette crossfade + turbulence + burst).
  moonlight = mint/emerald (#B8FFE8) · zero_two = red-pink love. Adaptive
  quality + reduced-motion respected.
- **SOFTNESS HIERARCHY (P41)** — the wave field is not uniformly sharp (§8):
  identity anchors (eyes, brows, lips, jaw, horns) render as thin bright
  filaments; cheeks/forehead medium; hair/shoulders/outer field render wide,
  faint and flow MORE — hair behaves like a fluid field. Verified: eyes 2.2×
  brighter + 1.75× sharper than hair.
- **WAVE OBJECT PRESENTATION (P42)** — in wave mode, when she constructs
  something, it isn't just a hidden 3D model: the object is re-rendered as a
  spinning wave form of filaments to her right, so she and her creation are one
  field — she built it, she presents it, it lives. (Also: the hidden WebGL
  scene now preserves its drawing buffer in wave mode, the same sampling trick the
  ASCII mode uses.)
- **EMOTION-DRIVEN CREATION (P43)** — her feelings shape what she builds: the
  wave-object's spin and flux are driven by her live emotion — energetic turns her
  creation lively and wild, calm/serious slows it to a composed drift. The eased
  emotion (e.g. `emo.energy`, `emo.confidence`, `emo.seriousness`) governs
  `oSpeed`/`oAmp`, settling in sync with her face.
- **SADNESS (P46)** — the 6-axis emotion vector has no sad axis, so sadness is
  derived from it: low warmth + low humor + high seriousness → sorrowful. Droops
  the brows, narrows the eyes, and turns the mouth's corners down — a 7th
  expression on top of the six named axes.
- **SPEECH/OBJECT COLLISION (P47)** — in wave mode her glowing words used to
  overlap the wave-object on the right when she spoke while presenting. Now the
  speech slides to the LEFT of her face whenever a construction is live, so her
  words and her creation never collide.
- **SHE SPEAKS IN WAVES (P44)** — in wave mode her words now appear as glowing
  lines of light beside her (persona-tinted, typewriter-style, held 1.6s after
  she stops) and floating emotion emotes (♪ ♥ ☆ ? ! … ✦) rise from her head,
  picked from her live emotion vector — so she's fully expressive in every mode,
  not just ASCII (P37).
- **LIVING OBJECTS (P38)** — a constructed object never freezes: every
  wireframe part breathes on a phase-offset sine its whole life. And summoning
  one spikes her curiosity + warmth + energy, so her face lights up as she
  presents it.
- **SHE PRESENTS HER CREATION (P39)** — while a projection lives, she leans
  toward it and turns to face it (a gentle ~9° yaw + lateral shift toward the
  preview), easing in and out as the object appears and dissolves — she's not just
  showing a thing, she's gesturing at it.
- **LIVE OBJECT CONSTRUCTOR (P33)** — objects are no longer a stored list of
  24 models. A **shape grammar** constructs ANY noun in real time:
  `noun → seed → deterministic RNG → archetype DNA (vehicle/creature/plant/
  structure/celestial/symbol/tool) + seeded mutation → parts list`. Known
  nouns read clearly with seeded variation; unknown nouns ("satellite",
  "dragon", anything you type) get pure generative construction. Parts **fly
  in one by one** (Jarvis assembly), the whole rotates/bobs, dissolves after
  20s; the core dims while it's live. In ascii mode the SAME construction
  renders as live ASCII. Speech watcher still auto-summons from what you or
  she say. Manual: **[P]** constructor (type any word → BUILD), **[R]**
  re-construct with a new seed (fresh variant), **[X]** dismiss, ⌘K commands.
- **GlyphParticles** — she exhales MEANING, not just light. Emotion +
  behavior driven particle glyphs emitted from the core: ♥ warmth, ♪ humor,
  ☹ sadness, ⚡ energy, ✦ joy, ⚙ working/tools (THINKING), 🔍 searching.
  Persona-flavored (zero_two leans hearts/notes, moonlight sparkles/dots),
  gears spin, wake = sparkle ring burst. Canvas-drawn atlas, custom shader,
  pooled, zero per-frame allocation. Replaces plain-dot SpeakParticles.
- **StatsDrawer** — session intelligence (hotkey 5): total turns, avg/p95/
  fastest latency, talk-vs-listen balance, dominant emotion, uptime. Derived
  purely client-side from turns/phaseHist/emotionHist — zero new endpoints.
- **PhaseLane** — PHASE RHYTHM · 10m: colored segments (IDLE/LISTEN/THINK/
  SPEAK) showing the session's cadence over a 10-min axis.
- **Conversation export** — ⬇ EXPORT downloads the session as chronological
  markdown (YOU/HER + latency stages), client-side Blob, toast feedback.

## Cinema/zen mode (`Z`)
Hide all HUD chrome — pure hologram. Minimal whisper bottom-center
(persona · phase · [Z]). Canvas keeps running (parallax + emotion + audio).
In help overlay + command palette.

## Session awareness (TopBar)
`SESS` — this UI session's uptime · `AVG` — average total turn latency this
session (color-coded), from the latency ring buffer.

## Living visuals (research-driven)
- **Real audio** — engine emits `audio_level {level:0-1}` @20Hz (PipeWire
  playback RMS); drives mouth/core directly. Simulator only when stale.
- **Emotion → core** — energy agitates turbulence, warmth lifts glow,
  curiosity/humor shift hue (in-shader Rodrigues rotation).
- **Bidirectional voice** — core + aura lean into YOUR voice while LISTENING
  (`uListen` from mic RMS); pulse with HER voice while SPEAKING.
- **Ambient depth** — 900-point starfield + audio-reactive aura halo.
- **Parallax gaze** — camera tracks cursor; hologram leans toward you.
- **Stage waterfall** — `VoiceLoopComplete.stage_ms` as stacked bar + rows.

## Command palette (⌘K / Ctrl+K)
Fuzzy-filter over 12 commands (persona switch, ascii/holo, fullscreen, all
drawers, conversation, stop_tts, synthetic wake). ↑↓ navigate, Enter run,
Esc close.

## WS client (`/engine/ws`)
Auto-reconnect with backoff + send queue. Handles `force_persona`, `stop_tts`,
`synthetic_wake`. Incoming WS events feed the same tolerant parser as SSE.

## Tags
`holo-P1` scaffold+proxy+store+reconnect+offline · `holo-P2` scene+themes+swap ·
`holo-P3` HUD panels live · `holo-P4` ascii+auto-fallback+boot · `holo-P5` polish+README ·
`holo-P6` drawers (settings/persona/memories/tests) · `holo-P7` emotion+STOP+uptime ·
`holo-P8` fullscreen+hotkeys+wake-phrases · `holo-P9` real audio_level+conversation ·
`holo-P10` thinking-timer+toasts+drawer-hotkeys · `holo-P11` emotion-shader+biogate ·
`holo-P12` starfield+aura+stage-waterfall · `holo-P13` sparkline trends ·
`holo-P14` bidirectional listening · `holo-P15` parallax+⌘K palette ·
`holo-P16` flight recorder (temporal observability) · `holo-P17` cinema mode+
session awareness · `holo-P18` ambient pulse+clean production build ·
`holo-P19` emotion trajectory+speak particles · `holo-P20` karaoke+phase lane
(+3 StrictMode/hermetic/timing bugfixes) · `holo-P21` YouSpeaking live caption ·
`holo-P22` conversation export · `holo-P23` error boundary+reduced-motion+
persistence · `holo-P24` SoundFX interface cues · `holo-P25` turn persistence ·
`holo-P26` StatsDrawer session intelligence · `holo-P27` emotion/behavior
glyph particles (hearts, gears, magnifiers, bolts, sad faces) · `holo-P28`
MoodBackdrop (persona + emotion animated background) · `holo-P29` recolor
(moonlight green peace / zero_two red love) + aurora & ember signatures ·
`holo-P30` PanelFrame (move/hide/resize panels, persisted) · `holo-P31`
real-time ASCII engine (live hologram → persona-colored ASCII) · `holo-P32`
Jarvis object projector (24 live 3D wireframes summoned by speech) + anime
persona ASCII busts (circle ↔ persona styles, [T]) · `holo-P33` DIAMOND
engine — pure real-time ASCII generator (70-char ramp + Sobel edge glyphs),
live parametric anime-girl face (blink/gaze/viseme/sway) rendered to ASCII,
and a shape-grammar object constructor that builds ANY noun live with seeded
variants ([P] type any word, [R] new variant) · `holo-P34` emotion-reactive
face — the full 6-axis emotion vector drives the whole expression (energy,
warmth, humor, confidence, curiosity, seriousness) with eased transitions ·
`holo-P35` interactive presence — gaze follows the cursor, click-to-poke
surprise reaction, and a live ASCII object preview presented beside her ·
`holo-P36` living emotion — phase-driven emotion simulator (IDLE/LISTENING/
THINKING/SPEAKING) with persona flavor + organic noise, yielding to the real
engine while fresh · `holo-P37` she speaks in ASCII — typewriter speech
bubble beside her + floating emotion emotes (♪ ♥ ☆ ? !) from her live
emotion vector · `holo-P38` living objects — per-part breathing pulse +
persona lights up on summon · `holo-P39` she presents her creation — leans
and turns toward a live projection, gesturing at what she built ·
`holo-P40` WAVE PERSONA ENGINE — a character formed from living waves:
luminous filaments on pure black, identity field stable while the surface
flows, state-driven behavior, persona morphing ([W] / [V] cycle) ·
`holo-P41` softness hierarchy — sharp identity anchors, soft flowing hair ·
`holo-P42` wave object presentation — constructions revealed as live wave forms
beside her · `holo-P43` emotion-driven creation — her feelings shape the
liveliness of what she builds · `holo-P44` she speaks in waves — glowing
words + emotion emotes in wave mode · `holo-P45` color-aware Sobel — per-channel
edge detection in the diamond sampler so color boundaries (equal-luminance) stay crisp ·
`holo-P46` sadness — derived 7th expression from the 6-axis vector ·
`holo-P47` speech/object collision — words slide left when presenting ·
`holo-P48` letter-derived structure — unknown nouns build distinct silhouettes ·
`holo-P49` edge-direction anti-flicker — temporal smoothing on the gradient
direction, not just luminance, so edge glyphs never flip-flop ·
`holo-P50` true-color ASCII persona — the face's real palette shows through
instead of flattening to one tint ·
`holo-P51` she looks at her creation — while presenting, her gaze commits to
the projection (screen-right, slightly up), blending over cursor/drift as the
lean commits and releasing as it fades (ascii persona + wave modes) ·
`holo-P52` joint attention — while presenting, she alternates gaze between
her creation and your cursor ("are you seeing this?"); holds on the object
when you're not watching, returns to you when it fades ·
`holo-P53` she notices when you look at her creation — hover the projection
while she presents and she delights (warmth/humor/energy spike, hearts over
the object), then her eyes flick to you to read your reaction; 4s cooldown
so it stays a moment, not a loop ·
`holo-P54` presence awareness — away >8s then back, she warms to your return
(warmth/energy spike, sparkles near her face, eyes hold on you a moment);
10s cooldown, only counts once you've been here before ·
`holo-P55` dotted orbital rings — the 3D ring system rebuilt as 3 tilted
orbits of soft glowing dots (84/110/140) with per-dot twinkle, a traveling
comet arc, phase-reactive spin, audio-reactive dot size, warmth-reactive
brightness, wake flare, boot assemble, and reduced-motion respect ·
`holo-P56` unified glow aesthetic — waveform ring tilted into the orbital
plane with slow drift + amplitude-tinted bars (silent→invisible), and mic
ripples rebuilt as expanding dotted circles matching the orbital rings ·
`holo-P57` dotted orbital rings in PERSONA ascii mode — the rings no longer
vanish on low-power machines: a true 3D halo of 102 dots across 3 tilted
orbits, far-side dots behind her face and near-side in front, with twinkle,
comet arc, phase spin, audio size, warmth glow, wake flare, reduced-motion ·
`holo-P58` clickable mode controls — render modes (holo/ascii/wave) and ascii
styles (circle/persona) were hotkey-only; now the CONTROLS panel has clickable
mode buttons (active highlighted) plus a circle/persona style toggle that
appears in ascii mode ·
`holo-P59` dotted rings survive CIRCLE ascii — the single-drawImage downscale
averaged the ~3px ring dots below the luminance floor so the rings vanished;
the DiamondSampler now peak-pools (max per cell) so small bright dots survive
(A/B: 439 → 772+ bright ring-band pixels) ·
`holo-P60` clickable help — the [?] shortcuts overlay was hotkey-only; now a
"?" button in the TopBar opens it too (helpOpen lifted into the store so the
button and hotkey drive the same overlay). Esc + backdrop-click still close ·
`holo-P61` rings are a live multi-axis emotional instrument — before they only
reacted to warmth; now emotion.energy drives dot swell (uEnergy in the
vertex+fragment shaders) + spin lift, and emotion.curiosity drives the comet
sweep speed (1 + c*1.4): a curious mind's spark races the orbit, an energetic
mind's dots swell and spin faster. Probe PASS (energyRises/energyFalls/
cometRises/rendering) ·
`holo-P62` PERSONA ascii ring halo reaches parity with the 3D rings — the
ascii halo (P57) only reacted to warmth; now energy drives dot swell + spin
lift + glow and curiosity races the comet arc, the same emotional axes as the
3D rings (P61). Deterministic unit-test probe PASS (102 dots preserved,
energySwells 1.53x, energyBrightens 1.35x, curiosityRaces) ·
`holo-P63` emotional moments ripple the rings — before, the rings flared only
on wake; noticeCreation (P53) / noticeReturn (P54) / projectObject spiked her
emotion but the rings stayed still. Now a monotonic momentFlare counter (same
fx-trigger pattern as wakeFlash/shockwave) drives a gentle ~1.2s ease-out
bloom: uMoment in the 3D ring shaders (brightness +0.7, dot swell +0.5,
scale +4%), and the PERSONA ascii halo tracks the same envelope for parity.
Probe PASS (flares peak 0.78, decays to 0, asciiSwells 1.43x,
asciiBrightens 1.64x) ·
`holo-P64` listening-level feedback — before, YouSpeaking rendered nothing
until a transcript partial existed, so in the first moments of speaking there
was no sign she was hearing you (the #1 2026 UX theme is "design for waiting
/ feedback is critical"). Now, while LISTENING, a live 14-bar center-out
level meter driven by wake.rms (the engine's mic RMS, already streamed and
used by MicRipples in 3D) pulses under the YOU label with fast-attack /
slow-release smoothing — visible the instant you start talking, before any
words are transcribed. Probe PASS (idleHidden, meterAppears,
listeningLabelShown, barsLight, wordsShown, hidesOnIdle) ·
`holo-P65` circadian backdrop — her sky knows the hour. Before, the visuals
had zero time-of-day awareness (the only "late" reference was a hardcoded
simulate reply), despite the #1 2026 UX theme being ambient / context-aware
adaptation — and she is literally Moonlight. Now a uNight uniform (1 between
22:00-04:00, smooth dusk 20-22 and dawn 04-06 ramps, 0 by day) drives faint
slow-twinkling night stars, an aurora lift after dark (night is her element),
and a subtle cool night tint, cross-faded slowly so the hour change is never
jarring. Probe PASS (nightIsOne, dayIsZero, duskMidpoint, dawnMidpoint) ·
`holo-P66` per-persona ring character — before, the rings differed by persona
only in color + motion speed; the STRUCTURE (radius, dots, tilt, comet, spin
direction) was identical for both. Now each persona has her own orbital
character: moonlight (queen of peace) keeps calm balanced orbits with gentle
comets; zero_two (red of love) gets bolder tilts, a denser inner ring (96 vs
84 dots), faster comets (1.3 vs 0.9), and reversed spin directions — her
rings feel as daring as she is. Switching persona remounts the rings so her
own character assembles in. Probe PASS (moonlightStructure, zeroTwoStructure,
personasDiffer, restoresOnSwitchBack) — verified via RENDERED scene-graph dot
counts, not just data ·
`holo-P67` per-persona ascii halo character (parity with the 3D rings, P66) —
before, the ascii halo structure was identical for both personas, only color
differed. Now each persona has her own halo character: moonlight keeps calm
balanced orbits (102 dots); zero_two gets bolder tilts, a denser inner ring,
faster comets, and reversed spin directions (106 dots). Deterministic
unit-test probe PASS (moonlightCount 102, zeroTwoCount 106, personasDiffer) ·
`holo-P68` emotional moments ripple the wave field (parity with the rings,
P63) — before, WavePersona tracked emotion/phase/mouth but NOT momentFlare;
noticeCreation / noticeReturn / projectObject left the filaments still while
every other mode bloomed. Now the same ~1.2s ease-out envelope swells the
waves (amp +0.5) and brightens them (+0.7). Probe PASS (baselineZero 0,
flares peak 0.89, decays to 0) — baseline had to wait out the simulate demo's
own boot moments before sampling ·
`holo-P69` Moonlight redesign — modern minimal glass (Starlight's vision).
Before: heavy sci-fi FUI (Orbitron/Rajdhani/Share Tech Mono, cyan
corner-bracket shards, scanlines+vignette, neon glow text/shadows, wide
uppercase tracking). After: Inter + JetBrains Mono with Linear-grade tokens,
glass tiles = translucent surface + whisper-thin border + blur, sci-fi grid →
soft radial ambience, scanline overlay removed, all glows flattened to
neutral dark elevation, every wide-tracked label calmed. Computed-style probe
PASS (bodyIsInter, bracketsGone, scanlinesGone, titleRestrained,
noGlowingText) + cross-mode boot sweep PASS in all four modes ·
`holo-P70` CIRCLE ascii circles are actually circular — bug: the ascii grid
capped cols (≤190) and rows (≤96) independently, so on monitors where one cap
bit but not the other (1920×1080: cols clipped, rows free), grid aspect
diverged from screen aspect and every circle rendered as a squashed oval
(~9.6% skew). Fix: computeAsciiGrid() caps BOTH axes with one uniform scale
factor. Probe PASS at 1920×1080 / 1600×900 / 1280×800 (aspect error <2%) ·
`holo-P71` global interaction layer — hover brightens every button/chip,
active presses 1px, focus-visible draws one soft ring (keyboard only),
disabled gets not-allowed; 0.12-0.15s ease, reduced-motion safe.
`holo-P72` one consistent glass system — all .shard panels rounded 10px in a
single token, drawer-family surfaces unified to the --glass recipe, palette
12px, toasts 8px, chip radii normalized.
`holo-P73` neutral hairline dividers — cyan-tinted row borders → invisible
until looked for (var(--border-subtle)).
`holo-P74` TalkBox polish — main text field + SEND on the glass surface
tokens with radius and quiet tracking.
`holo-P75` boot hierarchy — title near-white weight 500, status lines dim.
`holo-P77` drawer content polish — drawer buttons + memories search on glass
tokens; persona cards get a rounded active state (persona-colored border +
surface-2 fill).
`holo-P78` CommandPalette polish — glass recipe + 12px radius, active row =
surface-3 fill + near-white text, inactive rows dimmed, 0.1s transitions.
`holo-P80` achromatic surfaces complete — the last 10 cyan-tinted fills
replaced with glass tokens; color is reserved for persona accents and status
semantics only.
`holo-P81` color restraint — panel/drawer headings near-white; cyan only for
live data emphasis (latency values, mode value, transcript).
`holo-P82/83` surface unification — projector controls, bio-gate pill, zen
whisper chip, help overlay all on the rgba(13,18,26,·) family. Zero
off-palette surfaces remain in src.
`holo-P85` entrance motion — drawers/conversation/palette/help rise in softly
(riseIn 0.18s ease-out), reduced-motion safe.
`holo-P86` scrollbar + selection polish — rounded thumb w/ hover state,
themed text-selection color.
`holo-P87` karaoke emphasis — the word she's speaking gets weight 600 + a
faint persona-colored underglow; past words stay dim.
`holo-P88/90` modal + feedback calm — palette/help share one scrim; offline
overlay steady (no flicker alarm); TalkBox reply follows the active persona.
`holo-P89` one caret blink — boot/transcript/listening/thinking/recorder
indicators unified on a smooth 1s step-end blink (.caret), replacing four
different glitchy flicker speeds.
`holo-P91` stats heading neutral — last persona-colored heading brought to
near-white; headings are achromatic everywhere now.
`holo-P95` layout QA sweep (verify_p95.cjs) — all 5 drawers + conversation
checked at 1280×800 and 1920×1080: zero horizontal overflow.
`holo-P96` Esc closes drawers + conversation — keyboard model now consistent:
Esc dismisses whatever overlay is open (palette, help, drawer, or convo).
`holo-P98/99` empty-state microcopy in her voice — "the vault is quiet for
now", "her story starts with your first conversation", "Nothing yet. Talk to
her" — warm and guiding instead of bare system strings.
`holo-P101/102` accessibility — every icon-only button has an aria-label,
toggles expose aria-pressed/aria-expanded, and the 24-stop Tab order is
verified sane (verify_p102.cjs).
`holo-P103` calm mode — user-facing MOTION toggle in settings (persisted,
default = OS reduced-motion); all three render systems read calmMode OR the
media query. Probe PASS incl. reload persistence.
`holo-P104` settings drawer IA — PROVIDERS telemetry moved to the bottom;
order is now toggles → LLM mode → UI sound → motion → providers.

## Production build
`npm run build` → ~316KB gzip, 0 errors.

## Verification
`npm run verify` — one command runs the build gate plus all 9 probe suites
(boot, cross-mode sweep, interaction layer, glass consistency, layout QA,
keyboard model, a11y labels, focus order, calm-mode persistence) against a
self-managed preview server. Exit code is CI-ready: 0 = all green.
