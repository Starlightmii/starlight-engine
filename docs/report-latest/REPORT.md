# Starlight — Working Report

**Date:** 2026-10-18 (night session) · **Compiled:** 22:55 IST · **HEAD:** `ee3de53` · **Repo:** /home/starlight/Projects/starlight

## Status at a glance

| Area | State | Evidence |
|---|---|---|
| Voice pipeline (live) | **Running all fixes** — started 20:01, after the last fix edit (19:59) | `evidence/voice-stats.json`, service PID 721791 |
| TTS playback | **Fixed + ready** — zero_two loaded, playback idle | `evidence/tts-health.json` |
| tui4 redesign | **Applied, committed, TUI restarted** | 8 panels below, `evidence/tui4-tests.txt` |
| Test gates | **All green** — 206 base + 60 tui4 + 8 goldens + 4 pilot gates | `evidence/*.txt` |
| Commits | **3 made, none pushed** — see §3 | `evidence/git-log.txt` |
| Services | 7 active; **wiki-dreaming failed (OOM, 04:11)**; TTS/ASR **disabled at boot** | `evidence/services.txt` |
| System resources | Tight — RAM 21.5/23.2 GiB, swap 15/19 GiB, load ~15 | `evidence/voice-perf.json` |

---

## 1. Panel screenshots (live captures)

Captured directly from the running app at 120×40 via Textual's own screenshot path
(`scripts/capture_panels.py`, real services, no frozen harness) between 22:43–22:54 IST.
PNG (2×) and SVG originals are in `screenshots/`; plain-text renders in `evidence/panel-text/`.

> Note: the voice-loop `/perf` window is rolling (old turns age out), so the "turns" figure
> differs slightly between captures taken minutes apart. All numbers shown were real data
> at capture time.

### 1.1 Dash (F1) — `01-dash.png`

![dash](screenshots/01-dash.png)

- **SESSION band**: `turns 5 · avg 3.8s · best 1ms · worst 7.6s · up 2h42m` (from the user's real test turns at 22:24).
- **TURN STAGES meters**: `asr 24ms` and `llm 687ms` bars (normalized to the slowest stage; `tts`/`audio` show `—` while unmeasured).
- Stage spine `MIC ● WAKE ● VERIFY ● ASR ● LLM LOCAL ● TTS ● SPEAK`, persona `zero_two`.
- Right rails: COGNITIVE (wake meters, threshold `on≥0.50 off<0.20`), HARDWARE (`vram 4.3/6G · gpu 0%`), BIOMETRIC, AEC/`barge-in 6`.
- Bottom: live event feed, port strip (`◉:8771 ○:8765 ◉:8780 ◉:9880 ○:9881 ◉:8081 ◉:20128 ◉:8760`), command bar, context bar.

### 1.2 Chat (F2) — `02-chat.png`

![chat](screenshots/02-chat.png)

- Left: live event feed — `SpeechDetected`/`SilenceDetected` pairs, `WakeDetected persona=zero_two confidence=1.0`, `CommandReady duration=18.24` — real telemetry from the evening's session.
- **Rail rebuilt**: `✦ TURN TELEMETRY` (`turns 5 · shown 5 · avg 3.8s · best 1ms · worst 7.6s`) + `✦ STAGE AVERAGES` with `asr █░░ 24ms` / `llm ██████████ 687ms` bars.
- NOTE: chat no longer holds the mic (typing and talking coexist); ghost replies are prevented by the transcript wake gate.

### 1.3 Workers (F3) — `03-workers.png`

![workers](screenshots/03-workers.png)

- Nine units in six groups: LOOP (`voice loop` up 2h42m, `engine core` up 36h57m), ENGINE, TTS, ASR (`starlight-asr (P1 service)` + 2 legacy parakeet units in standby), LLM (GPU up 12h03m + CPU standby), ROUTER (`omniroute`, `7 rst`).
- Fleet tally: `◉ 4 running ○ 3 standby ✗ 2 down 7 rst`.
- **Read this correctly**: the `2 down` are the two units showing a `▲ warn` glyph — *running but not enabled at boot* (see §5.2). The tally folds warn into the down bucket (pre-existing F3 rule: anything not ok/idle counts as not-up). If this wording reads wrong in daily use it is a small tweak to give warn its own bucket.
- Right column: live service journal (capture heartbeat `chunks/s=12.5 rms=0.0001` — the voice loop's own telemetry).

### 1.4 Mic Lab (F4) — `04-miclab.png`

![miclab](screenshots/04-miclab.png)

- Input scope + GATE/MODELS meters (`moonlight 0.00/0.22`, `zero_two 0.00/0.08`), dataset pool (112 wavs), key palette (`R`, `I`, `D`, `T`, `V`).
- **Take board (redesigned)**: `4/4 pass · avg gate 1.00 · word 0.97 · targets >0.52/0.50` with per-take rows (`light_006 4.1s gate 0.99 word 0.91 ✓`, …).

### 1.5 Settings (F5) — `05-settings.png`

![settings](screenshots/05-settings.png)

- Included for completeness; **this page was intentionally not redesigned** (dense contract, high regression risk vs benefit). Renders as before: voice/slider panels, personas, VAD/wake controls.

### 1.6 Doctor (F6) — `06-doctor.png`

![doctor](screenshots/06-doctor.png)

- Head: `DOCTOR — 11 ok · 1 warn · 0 fail · 12 checks · sweep just now`.
- **Verdict tiles (new)**: one glyph per check in severity order — `▲◉◉◉◉◉◉◉◉◉◉◉`.
- Check list: `pocket TTS :9890 — down` (the single warn; legacy fallback, expected), everything else up: HF token, `asr backend up (:8780)`, `llm local :8081`, `llm router :20128`, `mic capture switch`, `orchestrator :8771`, `sovits TTS :9880`, `vad gate FireRed`, `voice engine :8760`, `voice-loop service active`, `wake thresholds moon 0.22 / zt 0.08`.

### 1.7 Memory (F7) — `07-memory.png`

![memory](screenshots/07-memory.png)

- **VAULT band (new)**: `2110 pages · 10 regions · Concepts ×1098 · 12 kept · 5 turns · 100 events`.
- Constellation map, working set (`moonlight 25 / zero_two 128 msgs · Σ 153 in prompt · 2987 archive entries`), recall search, vault node (`region Topics · links 28 · cited by 546`), activity sparkline.
- `HISTORY` shows the real turns of the evening (`hey hi → "Hey. I'm still here too," ◷7.6s ◉`, followed by the ASR-only utterances) — per-turn recall with latency and outcome glyphs.

### 1.8 Live STT (F8) — `08-stt.png`

![stt](screenshots/08-stt.png)

- Idle live-STT state: `✦ LIVE STT ✦`, spectrum at rest, input/output meters.
- The two-line stats band (session counters + p50/p95/last latency percentiles) populates during a session; the frozen golden (`evidence/` test suite) pins the measured rendering. Opening this page mutes the voice loop by design (single-ASR-slot policy).

---

## 2. What this session accomplished (code)

### 2.1 TTS silent playback — commit `3470b36`
- `/say` segments without a `turn_id` (CLI `tts-say`, backchannel) shared one `_UNORDERED` turn; after the first play its `next` advanced past seq 0, so every later segment was dropped as `out_of_order` — synthesis "succeeded", nothing played. Each segment now gets its own turn.
- `gsv_tts` opens an `sd.OutputStream` that nothing ever closed (the server plays via `paplay`); each dropped voice switch leaked a silent client + threads (47 stuck sink-inputs / 164 threads observed). Closed on switch, `/unload`, and load failure.

### 2.2 Voice pipeline — commit `2f65745`
- **Single-feed VAD fix**: the FireRed gate was fed from two places in listen-all (main loop + `wake.check_wake`) → frame clock at 2× real time; in gated mode it could starve. Now exactly one unconditional feed per chunk. `vad_engine.py` no longer runs a model — it is the post-wake turn-end timing state machine over the gate verdict (user directive: FireRed only).
- **Persona fixes**: the shared identity sentence said "Your name is Moonlight" even in the Zero Two prompt → the 2B model produced degenerate samples. Per-persona name now. The ONNX persona prior was removed (moonlight model scored ~0.99 on any speech, flipping the dash/Tab voice choice every utterance). The transcript wake switch now persists into `last_wake_persona` so follow-ups and the F1 chip stay on the addressed persona.
- **Degenerate-reply handling**: `llm_stream_guarded` (hold-back until first alphanumeric, one retry with a corrective nudge); in-character soft fallback lines replace "I'm sorry, I couldn't generate a response" (voiced, excluded from history, skipped on barge-in aborts).
- **ASR**: `"0 to"/"0 too" → "Zero Two"` transcript fix (live ASR wrote digits and the wake gate dropped the utterance); stale-active stream recovery + slot release after failed connects (TUI stuck on TRANSCRIBING).
- **AGC removed** (module + wiring) per user rollback — mic audio flows raw again.

### 2.3 tui4 redesign — commit `ee3de53`
- New shared design system `widgets.py` (`stat_band`, `stage_meter`, `meter_row`, `spark`, `fmt_ms/fmt_secs`); semantic theme colors; unmeasured renders `—`, never 0.
- Statistics surfaces on every page (screenshots above): dash SESSION band + TURN STAGES tiles; chat rail telemetry + stage averages; workers fleet tally; miclab take-board pass rates; doctor verdict tiles; memory vault band; stt two-line latency stats; ContextBar session segment.
- Critical pitfall found en route: a widget method named `_render` shadows Textual's internal render hook and crashes every paint (`'NoneType' object has no attribute 'render_strips'`) — renamed `_paint_bar`.
- `live_check.py` updated to the new design language; all 8 SVG goldens regenerated (both stores); settings page intentionally untouched.

---

## 3. Commits (no push, per policy)

```
ee3de53 tui4: statistics surfaces on every page — session band, stage meters, fleet tally, vault band
2f65745 voice: FireRed as the only VAD; persona + degenerate-reply fixes; drop AGC
3470b36 tts: fix silent playback for unordered /say + close leaked TTS streams
```
Left uncommitted intentionally: `engines/tts/output/*.wav` (runtime artifacts, preserved) and `logs/vram.csv` (runtime telemetry).

---

## 4. Verification evidence (all re-run today, ~22:45–22:48)

| Gate | Command (from repo root) | Result | Evidence |
|---|---|---|---|
| Base suites | `pytest engines/voice/tests engines/tts/tests -q` | **206 passed, 24 skipped** | `evidence/base-tests.txt` |
| tui4 pytest | `PYTHONPATH=$PWD TUI4_FROZEN=1 pytest engines/voice/tui4/test_snapshots.py …dash_f1 …doctor_f6 …settings_f5 …memory_f7 -q` | **8 snapshots passed · 60 passed** | `evidence/tui4-tests.txt` |
| Smoke | `python engines/voice/tui4/smoke_test.py` | **ALL PASS** | `evidence/smoke.txt` |
| Polish | `python engines/voice/tui4/polish_test.py` | **ALL PASS** | `evidence/polish.txt` |
| Live check | `python engines/voice/tui4/live_check.py` | **ALL PASS** | `evidence/live-check.txt` |
| Miclab pty | `python engines/voice/tui4/miclab_pty_test.py` | **ALL PASSES** | `evidence/miclab-pty.txt` |

Operational notes: `live_check.py` and `miclab_pty_test.py` must run from the repo root;
miclab pty must be run as a plain script (pytest gives INTERNALERROR/SystemExit).

---

## 5. Live system state

### 5.1 Services

| Unit | State | Port / notes |
|---|---|---|
| starlight-voice-loop | active running | :8760 · PID 721791 · up 2h53m · all fixes loaded |
| starlight-engine | active running | :8771 orchestrator |
| starlight-llm | active running | :8081 MiniCPM5-2B (llama.cpp CUDA) |
| starlight-asr | active running | :8780 Parakeet-Unified 0.6B — **disabled at boot** |
| moonlight-tts | active running | :9880 gsv_lite, zero_two loaded (2575 MiB) — **disabled at boot** |
| omniroute | active running | :20128 (7 restarts lifetime) |
| neurostar | active running | memory server |
| **starlight-wiki-dreaming** | **failed (oom-kill)** | weekly pi agent — see §5.3 |

### 5.2 Findings worth knowing
- **TTS and ASR are `disabled` at boot** (`systemctl --user is-enabled`). Everything else in the stack is `enabled`. After a reboot, the voice stack will come up **without TTS and ASR** unless they are started manually or re-enabled. The workers page flags exactly this with `▲ warn` on both rows.
- Voice runtime (from `/stats`): persona `zero_two`, `vad.source = "FireRed gate (vad_gate_firered)"`, `total_chunks 116956` over 9383 s ≈ **12.46 chunks/s = one 80 ms feed per chunk** (live proof of the single-feed fix). Barge-in `leak_multiplier 1.5`, `interrupt_count 6`.
- Perf window (rolling): the user's 5 test turns at 22:24 — `hey hi` (worst 7.6 s), `I want to make it.`, `What are you doing` ×2, `He did, what are you doing?`; stage averages `asr 24 ms · llm_ttft 687 ms`; plus a later ASR-only entry 22:51 (`"Memory pressure, only 14% of AIM available swaps 71% use."`) — transcribed, no LLM reply because no wake word: the transcript gate behaving exactly as designed.
- System: RAM 21.5/23.2 GiB used, swap 15/19 GiB, load_1m ≈ 15, VRAM 4453/6144 MiB, GPU 0%, disk 44 GiB free. The box is under sustained memory pressure — the voice stack is the heavy consumer.

### 5.3 The one failure — wiki-dreaming OOM-kill
- `starlight-wiki-dreaming.service` (oneshot pi agent, timer Sundays 04:00) was **OOM-killed at 04:11 today** — `systemd-oomd` killed 108 processes in the unit (peak 1.9 GiB + 377 MiB swap, 8m24s CPU). The unit has no `MemoryHigh`/`MemoryMax` and `ManagedOOMPreference=none`.
- Consequence: this week's vault upkeep did not run. Current bundle health (neurostar): 2403 concepts, 1202 orphans, 461 broken links (all inside the imported `/Wiki/Skills` corpora — curated scope is 0 broken links), 57 `missing type` frontmatter errors. A `memory_maintain` pass was attempted today but timed out mid-run (may have done partial work).
- Options (not executed): run the routine manually when the voice stack is quiet, or harden the unit (`MemoryHigh` to throttle instead of kill; `ManagedOOMPreference=avoid`). Do **not** run it right now — memory is at ~90% and the live stack would fight it.

---

## 6. Open items (need the user)

1. **Visual acceptance** — log into the tui4 in tmux pane `0:0.0` (restarted on the new code; sitting at the access screen).
2. **Live voice acceptance** — talk to her: persona stickiness (zero_two), no apology line on degenerate turns, real-time turn-end.
3. **Mic route decision** — keep the buds' mic vs pin the laptop ALC257 (affects wake reliability).
4. **Decide on wiki-dreaming** — rerun manually later vs harden the unit.
5. Optional tweak: workers tally warn-vs-down wording (see §1.3).

---

## 7. File index

```
docs/report-latest/
├── REPORT.md                     ← this document
├── screenshots/                  ← 8 panels, SVG + 2× PNG (live captures, 120×40)
├── evidence/
│   ├── base-tests.txt · tui4-tests.txt · smoke.txt · polish.txt
│   ├── live-check.txt · miclab-pty.txt
│   ├── git-log.txt · services.txt
│   ├── voice-stats.json · voice-perf.json · tts-health.json · llm-health.json
│   └── panel-text/               ← plain-text renders of each screenshot (01…08)
└── scripts/
    ├── capture_panels.py         ← regenerate all 8 screenshots from the live app
    ├── recapture_doctor_stt.py   ← doctor (with run) + stt recapture
    └── svg_to_text.py            ← SVG → plain text
```

View a panel: `xdg-open docs/report-latest/screenshots/01-dash.png`
Regenerate screenshots: `PYTHONPATH=$PWD /opt/starlight-venvs/moonlight-v2/bin/python docs/report-latest/scripts/capture_panels.py`
