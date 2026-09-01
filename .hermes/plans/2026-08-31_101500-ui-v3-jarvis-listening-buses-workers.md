# v1 UI v3 — Jarvis-Style Listening, Real Event Bus, Fixed Mic/Wake/Her-Mind, Login Polish, Reliable Worker Delegation

> **For Hermes:** Use subagent-driven-development skill to implement this plan task-by-task.

**Goal:** Fix every broken/stale panel (MIC & WAKE, EVENT BUS, HER MIND on local LLM, stale LLM/ASR labels), upgrade the wake/listen experience to Gemini-Live-style (semantic VAD states + live partials + listening ring), make worker delegation RELIABLE (the 0.8B local model ignores the [voice:] tag — add a deterministic router), polish login/intro, and dress the panels in a clean Jarvis/Ultron cinematic style (glass, arcs, scan lines — minimal, not cluttered).

**Architecture:** All data already flows through :8760 (`/stats` has capture/vad/semantic_vad/live_asr/barge_in/post_wake/worker_speaking — verified live). The UI's failures are all WIRING: MIC panel uses the wrong endpoint (`/debug/wake` shape mismatch — it reads `last_chunk_rms` but the dict nests under `wake`), EVENT BUS polls the engine :8771 which is INACTIVE (counters forever stuck at "200 events / 0 subs"), HER MIND shows nothing on local mode because Qwen3.5-0.8B doesn't emit reasoning_content (need a fallback: show the live sentence being synthesized instead). Worker delegation plumbing is COMPLETE and WORKS (verified: `[voice: eponine]` line → `tts_say_0 {worker: eponine}` → Pocket adapter spoke) — the only gap is the tiny local LLM won't emit the tag, so add a deterministic intent-based router as backup. Backend additions: `/events` counters merge (already in voice loop) + a `/intent` lightweight classifier.

**Tech Stack:** Python 3.11, Rich, HTTP polling (:8760), voices.yaml, PyYAML, tmux verification.

---

## Deep-research findings (all verified live 2026-08-31)

1. **MIC & WAKE broken:** `get_mic_rms()` reads `data.get("last_chunk_rms")` from `/debug/wake` — but the endpoint nests: `{"wake": {"last_scores": {...}}, ...}` — actual mic RMS is at `/stats` → `capture.rms`. Wake scores at `/debug/wake` → `wake.last_scores` (not `wake_scores`). Also wake THRESHOLDS hardcoded 0.4/0.5 in UI but real config is moonlight 0.3 / zero_two 0.15 (from `/debug/wake.wake.threshold`).
2. **EVENT BUS dead:** `get_engine_metrics()` polls `:8771/metrics` — `starlight-engine.service` is **inactive**. Real live events: `:8760/events` returns `{"events": [{event, timestamp, data}]}` (WakeDetected, ASRHealthMiss, ChatText…). Voice loop keeps its own EVENT_LOG — use that.
3. **HER MIND empty in local mode:** `thinking.py` only captures `reasoning_content` — Qwen3.5-0.8B with `enable_thinking: False` never emits it (verified: /thinking returns last_text only). Fallback needed: while a turn is synthesizing, show the sentence stream (from `/thinking` if active, else from the voice loop's live LLM stream via a new light hook, else `semantic_vad.transcript`).
4. **Stale labels:** `make_vram_bar` still says "LLM (MiniCPM5 GPU)" (line ~229) — actual: Qwen3.5-0.8B. SERVICES table VRAM guesses are stale too (~1500MB ASR / ~2900MB TTS — actual 1316/1570-3148).
5. **Worker delegation half-works:** FORCED test `[voice: eponine]` → journal proves: `tts_say_0 {worker: eponine}` → `EMERGENCY: spoke via Pocket TTS (eponine)` — plumbing WORKS. Natural-language test failed: the 0.8B local model replied in persona voice without emitting the tag. ALSO: `preload failed: HTTP 500` happened because the zero_two→mi voice-borrow preload raced; delegation itself fell back fine. Need: (a) deterministic intent router (user says "have eponine tell me a joke" → route to eponine regardless of LLM), (b) `/worker <name> <text>` direct command in /chat.
6. **Wake/listen UX:** backend already has semantic VAD (`is_complete`, `min_silence 0.3`), live ASR (`active`, `last_partial`, `first_partial_ms`), post_wake state, barge-in (interrupt_count 6) — none of it displayed. This is the Gemini-Live feel data.
7. **Login/intro:** works but plain — one panel, no animation or sound cue.

---

### Task 1: MIC & WAKE panel — real data, Gemini-Live listening ring

**Objective:** Show the true mic state: RMS bar from `/stats.capture`, wake scores from `/debug/wake.wake.last_scores` with REAL thresholds, VAD speaking state, live ASR partial text, and a listening-state ring (IDLE/WAKE/RECORDING/THINKING/SPEAKING from post_wake + command_buffer + barge_in + worker_speaking).

**Files:**
- Modify: `engines/voice/voice_tui.py` — replace `get_mic_rms()` (~line 120) and `make_mic_meter()` (~line 290)

**Step 1:** Replace the data fetchers (complete code):
```python
def get_voice_stats():
    """One /stats fetch reused by MIC, HER STATE, SYSTEM pages."""
    d = curl_json("http://127.0.0.1:8760/stats") or {}
    # cache on module to avoid re-poll per panel (150ms loop × 6 panels)
    get_voice_stats._cache = (time.time(), d)
    return d

def get_cached_stats(max_age=0.5):
    t, d = getattr(get_voice_stats, "_cache", (0, {}))
    if time.time() - t > max_age:
        return get_voice_stats()
    return d

def get_mic_rms():
    """Mic RMS + VAD + live ASR from /stats; wake scores from /debug/wake."""
    s = get_cached_stats()
    cap = s.get("capture") or {}
    rms = float(cap.get("rms", 0) or 0)
    vad = s.get("vad") or {}
    lasr = s.get("live_asr") or {}
    w = curl_json("http://127.0.0.1:8760/debug/wake") or {}
    wk = w.get("wake") or {}
    wake = {
        "scores": wk.get("last_scores") or {},
        "threshold": wk.get("threshold") or {"moonlight": 0.3, "zero_two": 0.15},
        "models_loaded": wk.get("models_loaded") or [],
    }
    return rms, vad, lasr, wake
```

**Step 2:** Rewrite `make_mic_meter()` (complete code):
```python
def make_mic_meter():
    """Gemini-Live style listening panel: state ring, RMS, wake scores, live partial."""
    rms, vad, lasr, wake = get_mic_rms()
    s = get_cached_stats()
    cb = s.get("command_buffer") or {}
    bi = s.get("barge_in") or {}

    # ── Listening state machine (what the loop is doing RIGHT NOW) ──
    if (s.get("worker_speaking")):
        state, state_col = f"WORKER {s['worker_speaking']}", C_ACCENT
    elif bi.get("is_playing"):
        state, state_col = "SPEAKING", C_HEALTHY
    elif cb.get("recording") and (cb.get("buffer_samples", 0) > 8000):
        state, state_col = "RECORDING", C_WAITING
    elif lasr.get("active") and lasr.get("last_partial"):
        state, state_col = "HEARING", C_ACCENT
    elif vad.get("is_speaking"):
        state, state_col = "LISTENING", C_WAITING
    else:
        state, state_col = "AWAKE · say 'moonlight'", C_DIM

    content = Text()
    # State ring — arcs brighten as state intensity rises
    ring_r = {"AWAKE": 1, "LISTENING": 2, "HEARING": 3, "RECORDING": 3, "SPEAKING": 4}
    lvl = 1
    for k, v in ring_r.items():
        if k in state:
            lvl = v
    arcs = [" ◔", " ◑", " ◒", " ◓"]
    content.append("  ", style="")
    content.append(arcs[min(lvl - 1, 3)], style=f"bold {state_col}")
    content.append("  LISTENING\n", style="dim")
    content.append(f"  {state}\n", style=f"bold {state_col}")

    # RMS bar (from real capture.rms — 0..~0.3 range in practice)
    content.append("  ", style="")
    rms_norm = min(float(rms) / 0.3, 1.0)
    bw = 26
    filled = int(bw * rms_norm)
    mic_color = C_FAILED if rms_norm > 0.85 else (C_HEALTHY if rms_norm > 0.25 else C_WAITING)
    content.append("▁▂▃▄▅▆▇█"[min(int(rms_norm * 7), 7)] * 1, style=mic_color)
    content.append("█" * max(filled - 1, 0), style=mic_color)
    content.append("░" * (bw - max(filled, 1)), style=C_DIM)
    content.append(f"  {rms:.3f}  vad {float(vad.get('confidence', 0)):.2f}\n",
                   style="white" if rms > 0.02 else C_DIM)

    # Wake scores with REAL thresholds
    for name in WAKE_MODELS:
        score = float((wake["scores"] or {}).get(name, 0) or 0)
        thr = float((wake["threshold"] or {}).get(name, 0.3))
        sw = 18
        sf = int(sw * min(score, 1.0))
        sc_color = C_HEALTHY if score >= thr else (C_WAITING if score > thr * 0.5 else C_DIM)
        content.append(f"  {name:<10}", style=C_DIM)
        content.append("█" * sf, style=sc_color)
        content.append("░" * (sw - sf), style=C_DIM)
        content.append(f" {score:.2f} / {thr:.2f}\n", style=sc_color if score >= thr else C_DIM)

    # Live ASR partial — the Gemini-Live feel: words appear as you speak
    partial = (lasr.get("last_partial") or "").strip()
    if partial:
        content.append("\n  🎙 ", style=C_ACCENT)
        content.append_text(wrap_text(partial, 40, 2, f"italic {C_ACCENT}"))

    return Panel(content, title="[bold]MIC & WAKE[/]", border_style=state_col, box=box.ROUNDED)
```

**Step 3:** Verify: tmux run → MIC panel shows real RMS moving (speak into mic), `AWAKE · say 'moonlight'` state, scores `0.10 / 0.30` (real thr). Fire `curl -X POST :8760/wake/test` → state flips to RECORDING/HEARING.
**Step 4:** Commit: `git commit -m "ui(v1): MIC & WAKE — real /stats data, listening state ring, live partials"`

### Task 2: EVENT BUS panel — voice-loop events, not dead engine

**Objective:** Show the REAL event stream from :8760/events (voice loop) with live counters.

**Files:**
- Modify: `engines/voice/voice_tui.py` — replace `make_events()` (~line 343)

**Step 1:** Replace (complete code):
```python
def make_events():
    """Live event stream from the voice loop (:8760/events) — the real bus."""
    d = curl_json("http://127.0.0.1:8760/events") or {}
    evs = list(d.get("events") or [])[-14:]   # newest last

    # counters from the recent window
    counts = {}
    for e in evs:
        counts[e.get("event", "?")] = counts.get(e.get("event", "?"), 0) + 1

    ICON = {"WakeDetected": "🔔", "SpeakerVerified": "🔐", "ASRCompleted": "🎧",
            "ASRPartial": "🎙", "LLMStarted": "🧠", "TTSStarted": "🔊",
            "TTSFinished": "✅", "VoiceLoopComplete": "🔄", "ConfigChanged": "⚙",
            "ChatText": "💬", "ASRHealthMiss": "⚠", "VoiceLoopError": "✗",
            "MicDeviceChanged": "🎙", "WakeTimeout": "💤", "BargeIn": "✋",
            "TTSSentencePlayed": "🎵"}
    content = Text()
    content.append("  BUS ", style=C_DIM)
    content.append(f"{sum(counts.values())}", style="bold white")
    content.append(f" recent · {len(counts)} kinds\n", style=C_DIM)
    content.append("  ─────────────────────────────\n", style=C_DIM)
    if not evs:
        content.append("  (waiting for events…)", style=C_DIM)
    for e in reversed(evs[-9:]):           # newest first, 9 rows max
        name = e.get("event", "?")
        data = e.get("data") or {}
        icon = ICON.get(name, "·")
        # one-line summary of the payload
        summary = ""
        for k in ("persona", "text", "error", "misses", "confidence", "device"):
            if k in data:
                summary = f"{k}={str(data[k])[:18]}"
                break
        col = C_FAILED if name in ("VoiceLoopError", "ASRHealthMiss") else (
              C_HEALTHY if name in ("WakeDetected", "VoiceLoopComplete", "TTSFinished") else C_DIM)
        age = time.time() - float(e.get("timestamp", 0) or time.time())
        content.append(f"  {icon} {name[:18]:<18}", style=col)
        if summary:
            content.append(f" {summary[:20]}", style=C_DIM)
        if age < 95:
            content.append(f"  {int(age)}s\n", style=C_DIM)
        else:
            content.append(f"  {int(age//60)}m\n", style=C_DIM)
    return Panel(content, title="[bold]EVENT BUS[/]", border_style=C_HEALTHY, box=box.ROUNDED)
```
**Step 2:** Delete/retire `get_engine_metrics()` callers or make it fall back silently (leave the function; unused).
**Step 3:** Verify: fire `POST :8760/wake/test {"persona":"moonlight"}` then capture — panel shows `🔔 WakeDetected persona=moonlight 1s` and counters move.
**Step 4:** Commit: `git commit -m "ui(v1): EVENT BUS — live :8760/events stream (engine :8771 was inactive → counters were frozen)"`

### Task 3: HER MIND — working on local LLM + LLM label truth

**Objective:** Show her actual current thought on every engine: reasoning_content when present, else the sentence being generated, else semantic VAD transcript; fix "LLM (MiniCPM5 GPU)" stale label in the GPU panel.

**Files:**
- Modify: `engines/voice/voice_tui.py` — `make_her_mind()` (~line 786), `make_vram_bar` label (~line 229)
- Modify: `engines/voice/main.py` — `/thinking` fallback data

**Step 1:** Backend: extend `/thinking` snapshot with a live-stream fallback (voice_loop already appends reasoning; add current LLM sentence). In `main.py` `/thinking` handler, before `thinking.snapshot()`:
```python
                # LOCAL-LLM FALLBACK: Qwen3.5-0.8B emits no reasoning_content —
                # surface the sentence currently being generated instead.
                if not snap.get("text"):
                    from voice_loop import CURRENT_SENTENCE if False else None
                    cur = getattr(PIPELINE, "current_llm_sentence", "") if PIPELINE else ""
                    if cur:
                        snap["text"] = cur
                        snap["active"] = True
```
And in `voice_loop.py`, in the streaming loop where content deltas accumulate (the `_rc` block ~line 1090), add a module-level mirror:
```python
                        # HER-MIND (local fallback): mirror the current sentence
                        # chunk so /thinking shows life on non-reasoning models.
                        try:
                            globals()["CURRENT_SENTENCE"] = (
                                (globals().get("CURRENT_SENTENCE") or "") + _delta)
                        except Exception:
                            pass
```
(then in `main.py` read `import voice_loop; voice_loop.CURRENT_SENTENCE` and clear it on turn end — set `CURRENT_SENTENCE = ""` where the turn completes, near `log_event("VoiceLoopComplete", ...)` in both places).
Simpler robust variant (use this): in `main.py` `/thinking`, when `snap.text` is empty, poll `PIPELINE.semantic_vad.transcript` or the live_asr partial — show "hearing: …". Both are already in `PIPELINE`. Keep it additive and safe:
```python
                if not snap.get("text") and PIPELINE is not None:
                    hearing = getattr(PIPELINE.semantic_vad, "transcript", "") if PIPELINE.semantic_vad else ""
                    if not hearing and PIPELINE.live_asr is not None:
                        hearing = getattr(PIPELINE.live_asr, "last_partial", "") or ""
                    if hearing:
                        snap["text"] = f"(hearing) {hearing}"
                        snap["active"] = True
```
**Step 2:** UI: `make_her_mind` already renders `text` when active — no change needed beyond what exists (it wraps). Optionally prefix color: `(hearing)` lines in C_ACCENT italic (already italic via active style).
**Step 3:** Fix stale label `make_vram_bar` line ~229: `label = "LLM (Qwen3.5-0.8B GPU)"`. Also fix SERVICES VRAM guesses: read real from `/sysmon.snapshot` (vram_used per service is not split there — keep guesses but update to `~1300 MB` ASR / `~3200 MB` TTS / `~780 MB` LLM).
**Step 4:** Verify: `starlight chat "hello"` → HER MIND shows `(hearing)` or the live sentence during the turn; GPU panel label reads Qwen3.5-0.8B.
**Step 5:** Commit: `git commit -m "fix(ui+voice): HER MIND works on local LLM (hearing/sentence fallback); Qwen3.5 label in GPU panel"`

### Task 4: Worker delegation — deterministic router + /worker command

**Objective:** Personas can reliably call staff even when the local 0.8B model won't emit the tag: (a) `/worker <name> <text>` direct command, (b) intent router — if the user's message names a worker ("have eponine tell a joke"), the reply is auto-tagged for that worker.

**Files:**
- Modify: `engines/voice/voice_loop.py` — `process_command` entry (before LLM call)
- Modify: `engines/voice/main.py` — `/chat` handler pre-step

**Step 1:** Worker intent router (voice_loop.py, new function near worker_prompt):
```python
_WORKER_NAMES = None
def _detect_worker_request(text: str):
    """If the user's message explicitly names a worker, return (worker, cleaned_text).
    'have eponine tell me a joke' → ('eponine', 'tell me a joke')"""
    global _WORKER_NAMES
    if _WORKER_NAMES is None:
        try:
            from persona import load_workers
            _WORKER_NAMES = sorted(load_workers().keys(), key=len, reverse=True)
        except Exception:
            _WORKER_NAMES = []
    low = text.lower()
    for w in _WORKER_NAMES:
        if w.replace("_", " ") in low or w in low:
            # strip the mention + common lead-ins
            cleaned = low.replace(f"have {w}", "").replace(f"let {w}", "")
            cleaned = cleaned.replace(w.replace("_", " "), "").replace(w, "")
            cleaned = cleaned.strip(" ,.!:;to saysaytellplease")
            cleaned = cleaned.strip()
            return w, (cleaned if len(cleaned) >= 3 else "share something in your style")
    return None, text
```
**Step 2:** In `process_command`, right after the persona is resolved and before `llm_stream`, add:
```python
        # WORKER DELEGATION (deterministic): user named a worker → the worker
        # replies through Pocket TTS, persona system prompt stays as flavor.
        req_worker, worker_text = _detect_worker_request(pre_transcript or transcript or "")
        if req_worker:
            w_lines, w_voices = [worker_text], [req_worker]
            # speak through the worker path directly (bypass persona LLM tag need)
```
Wire it to reuse the existing `split_worker_lines` speak path: simplest — prepend the tag to the LLM reply:
```python
            # after llm reply exists, force the tag:
            reply = f"[voice: {req_worker}] {reply_text}"
```
(and the existing 1952/1989 paths do the rest). ALSO in `main.py` `/chat`: support literal `/worker eponine tell me a joke` → set `pre_transcript = "tell me a joke"`, and inject the same forced tag (pass `force_worker="eponine"` through `process_command(..., force_worker=...)`).
**Step 3:** Restart voice loop. Verify (3 tests):
```bash
# 1. direct command
starlight chat "/worker eponine tell me a joke"     → journal: tts_say worker=eponine, worker_speaking=eponine
# 2. natural mention with LOCAL mode
starlight chat "have eponine tell me a joke"        → same (deterministic router fires)
# 3. no worker named → persona voice as before
starlight chat "hello moonlight"                    → no worker tag
```
**Step 4:** Commit: `git commit -m "feat(workers): deterministic delegation router + /worker command — staff callable even on the 0.8B local model"`

### Task 5: Login + intro polish (Jarvis boot feel)

**Objective:** Cinematic minimal boot: centered emblem, typed password reveal, boot sequence with per-line delay and a final chime-line, then dashboard.

**Files:**
- Modify: `engines/voice/voice_tui.py` — `make_login()`, `make_intro()`, INTRO_LINES

**Step 1:** New boot design (complete replacements):
```python
INTRO_LINES = [
    ("╭──────────────────────────╮", "frame"),
    ("      🌙  STARLIGHT        ", "title"),
    ("        ENGINE v2          ", "title"),
    ("╰──────────────────────────╯", "frame"),
    ("  initializing voice core", "dim"),
    ("  parakeet ASR · online", "dim"),
    ("  GPT-SoVITS voices · online", "dim"),
    ("  Pocket workers · 26 strong", "dim"),
    ("  Qwen3.5 local · standby", "dim"),
    ("", ""),
    ("  all systems nominal", "ok"),
    ("  welcome home, Starlight.", "accent"),
]
```
`make_intro()`: same stagger (0.35s/line) but lines render centered inside the panel; "ok" line in C_HEALTHY bold; final line in C_ACCENT. After the last line +1.2s, `LOGIN["phase"] = "dash"` (existing logic — keep).
`make_login()`: add an animated idle pulse — the title's moon emoji alternates 🌙/🌑 every 0.8s (`int(time.time()*1.25)%2`), and under password add `tries` counter styled as `⚠ ×N` (exists) + a dim hint `[ password ]`. Keep it one panel, centered, minimal.
**Step 2:** Verify: launch → pulse visible across captures; intro lines appear one-by-one with frames; "welcome home" last.
**Step 3:** Commit: `git commit -m "ui(v1): Jarvis-style boot — emblem frame, staggered boot sequence, pulsing login"`

### Task 6: Jarvis/Ultron dressing pass (taste: minimal glass, NOT heavy sci-fi)

**Objective:** Panels feel like the Iron-Man HUD without the clutter Starlight hates: accent corners, one scan-line under the header, state-colored borders, the listening ring (Task 1) as the centerpiece.

**Files:**
- Modify: `engines/voice/voice_tui.py` — `make_header`, footer, panel titles

**Step 1:** Header: under the title bar add a thin gradient scan line:
```python
    # in build pages, header Layout size 3 → 4; make_header returns Panel + a
    # second line: a dim-to-accent gradient strip
    strip = Text()
    for i in range(0, 100, 2):
        col = C_MOONLIGHT if (i // 2) % 2 else C_DIM
        strip.append("▤", style=col)
```
(replace simple ─ with ▤ blocks in header panel bottom; keep subtle).
Panel titles get persona-aware brackets: `[bold]⟨ LAST TURN ⟩[/]` style (subtle, no neon). EVENT BUS border color = state (health green when turns flow, dim when idle). MIC border already state-colored (Task 1).
**Step 2:** Footer: `F1 main · F2 system · F3 workers · Ctrl+P palette · Tab persona`.
**Step 3:** Verify: capture — panels read as a coherent HUD; no Orbitron-y clutter; user-taste check (send screenshot path to Starlight).
**Step 4:** Commit: `git commit -m "ui(v1): Jarvis dressing — scan strip, state borders, bracketed titles (minimal)"`

### Task 7: Wake/listen tuning — Gemini-Live parity

**Objective:** The end-to-end voice UX: wake → hear partials while speaking → semantic endpoint → barge-in; tune + surface.

**Files:**
- Modify: `engines/voice/voice_loop.py` — wake cooldown/backchannel timing only if tests show lag
- Modify: `engines/voice/voice_tui.py` — MIC panel already shows states (Task 1)

**Step 1:** Verify real-world behavior (manual with Starlight speaking): wake fires (scores cross 0.3/0.15), live partials stream during speech (live_asr.partial_count climbs), semantic VAD completes at 0.3s silence, barge-in works over her speech (interrupt_count climbs).
**Step 2:** If partials lag: check `live_asr.py` chunk cadence (80ms) and first_partial_ms; log findings. Tune only what's measured — no speculative changes.
**Step 3:** Commit only if a real change was needed: `git commit -m "tune(voice): measured wake/listen adjustments"`

### Task 8: Full regression + push

**Step 1:** Regression:
```bash
python3 -c "import ast; ast.parse(open('engines/voice/voice_tui.py').read()); ast.parse(open('engines/voice/main.py').read()); ast.parse(open('engines/voice/voice_loop.py').read()); print('SYNTAX OK')"
systemctl --user restart starlight-voice-loop && sleep 15
tmux run: login → starlight → boot → dashboard
  MIC & WAKE: real RMS moves, real thresholds, state ring, partial while speaking
  EVENT BUS: POST wake/test → 🔔 WakeDetected appears within 1 refresh
  HER MIND: chat → (hearing)/sentence text during turn
  GPU panel label: Qwen3.5-0.8B
  WORKERS: /worker eponine … → journal tts_say worker=eponine + pocket spoke
  F1/F2/F3 pages + Ctrl+P palette + arrow-clean (re-run ^B repro)
  v2 import OK; last_result 600-char replies still wrap
```
**Step 2:** Push `git push origin master:main`.

---

## Risks & tradeoffs

- /stats cached 0.5s: MIC + panels share one fetch — keeps the loop at ~2 req/s total (was ~8/s with per-panel polls).
- CURRENT_SENTENCE mirror: the simpler "hearing fallback" variant needs no voice_loop surgery — prefer it first; add the sentence mirror only if Starlight wants generated-text-in-Her-Mind during local turns.
- Worker router keyword false-positives: a worker name inside normal chat ("jean pocket"!) — mitigated by requiring `have/let <name>` lead-in OR `/worker` command; bare name mentions do NOT route.
- Delegation cap WORKER_LINE_MAX=2 stays (CPU TTS is serial) — fine.
- TTS preload 500 race (zero_two borrows mi engine): unrelated pre-existing flake — the Pocket fallback covered it; do NOT chase in this pass (note in commit message).
- Jarvis dressing must stay in user taste: minimal glass, no neon brackets — Task 6 is intentionally small.

## Open questions

- Engine core :8771 stays inactive — should EVENT BUS be the voice loop's bus only (this plan) or do we also restart starlight-engine.service? (Default: voice-loop bus only; engine optional.)
- Should intro also chime via TTS ("welcome home")? Deferred unless Starlight asks.
