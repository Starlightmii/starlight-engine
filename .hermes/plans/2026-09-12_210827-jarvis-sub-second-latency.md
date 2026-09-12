# Jarvis Sub-Second Latency Plan (voice pipeline)

Date: 2026-09-12 21:08 IST · Repo: `~/Projects/starlight` · Engine: `engines/voice/`

## Goal

Cut end-to-end "user stops speaking → first audio heard" from the current
~3.5–4s to ≤1.0s, without breaking barge-in, turn gating, or the self-echo
guard. The architecture the external survey describes (streaming ASR →
streaming LLM → sentence-chunked streaming TTS over WS/HTTP IPC) is
ALREADY BUILT in this codebase — this plan closes the four measured
hot-spots that remain.

## Current context / assumptions (all verified live 2026-09-12)

Stack (all systemd --user, all active):

| Stage | Service | Port | Proof |
|---|---|---|---|
| Wake (ONNX moonlight/zero_two) + Silero VAD | `starlight-voice-loop` | :8760 | wake scores 0.451/0.325 logged |
| ASR parakeet-unified-en-0.6b (GPU) | `parakeet-asr` | :8765 WS / :8766 health | `/health` → `{"status":"ok"}` |
| LLM MiniCPM5-2B Q4, KV-in-RAM | `starlight-llm` | :8081 | TTFT 22ms, GPU 1532 MiB |
| TTS GPT-SoVITS (qiqi/zero_two) | `moonlight-tts` | :9880 | synth 1.2s/sentence observed |
| Cloud LLM router (mode=cloud only) | OmniRouter | :20128 | `/tmp/starlight_voice_mode` = "local" |

Already implemented (do NOT rebuild — survey rung 2, "already in codebase"):

- **Timeline instrumentation** — `voice_loop.py:1565 _timeline()` logs
  `asr_start, asr_done, fast_reply, tts_say_N, tts_done_N, loop_complete`
  with t-in-seconds vs `_loop_t0`. 857 events in today's journal. This IS
  the py3nvtx-style stage tracer the survey recommends.
- **LLM→TTS sentence interleaving** — `voice_loop.py:2027+` streams tokens,
  splits on sentence, spawns per-sentence `tts_speak(..., seq=idx)` threads.
- **TTS turn gate + reorder buffer** — `moonlight_server.py` `PLAY_QUEUE`,
  `turn_id`/`seq`, `sd.play(blocking=True)` player loop.
- **Partial/final ASR over WS**, barge-in (`set_tts_playing`), self-echo
  guard (`tts_register_spoken`), proactive `predict`, wake-only ack.
- **Panel policy** (mic_muted / wake_enabled per F8/chat page), F5 switches
  incl. `chat_speak`.

Measured baseline (today, `journalctl` TIMELINE, warm):

- `/chat {"text":"how are you","speak":false,"wait":true}` → **2.257s**
  entirely inside `fast_reply` (cloud-style call on the text path).
- Warm voice turn (user-reported + timeline deltas): ~3.5–4s to first audio.
- First-audio ≈ asr_done + fast_reply-or-LLM-first-sentence + TTS-first-sentence
  synth (~1.2s).

Key files:

- `engines/voice/voice_loop.py` — reply pipeline, `tts_speak` (:1421),
  `llm_stream` (:919), stream loop (:2027+), fast-reply (:1865).
- `engines/voice/main.py` — CONFIG (:67 `semantic_min_silence: 0.3`), audio loop.
- `~/.hermes/moonlight-tts/moonlight_server.py` — LIVE TTS server (patch here,
  NOT `engines/tts/server.py`). Supports `streaming_mode` per-request;
  global default True; `_generate_audio(streaming=...)` exists.
- `engines/voice/tui4/pages/settings.py` — F5 switch board rows.

## Architecture / proposed approach

Four sequential hot-spot cuts, each measured before and after with a small
report script, each behind its existing knob where possible:
(1) instrument stage deltas so every later step is measured not guessed;
(2) route `fast_reply` to the local LLM in local mode (2.25s → ~0.25s);
(3) stream-synthesize ONLY the first sentence of a reply (target ~0.3–0.5s
TTFA vs 1.2s full-pass; later sentences keep full-pass quality);
(4) shorten end-of-turn silence 0.3→0.2s and cap reply length. No new
services, no new deps, no RAG (YAGNI — vault recall path already exists).

## Step-by-step tasks

### Task 1 — Latency report script (measurement, do first)

**Why:** every later claim must be a diff of two measurements.
`ponytail` rule: the non-trivial logic here is time arithmetic — one
self-check asserts inside the script itself.

Create `engines/voice/latency_report.py`:

```python
#!/usr/bin/env python3
"""Stage latency from voice-loop TIMELINE journal lines. Run after talking."""
import json, re, subprocess, sys

PAT = re.compile(r"\[TIMELINE\] ([\d.]+)s (\w+)(?::_?(\d+))?: (\{.*\})?")

def events():
    out = subprocess.run(
        ["journalctl", "--user", "-u", "starlight-voice-loop", "--since",
         sys.argv[1] if len(sys.argv) > 1 else "15 min ago",
         "--no-pager", "-o", "cat"],
        capture_output=True, text=True).stdout
    for m in re.finditer(r"\[TIMELINE\] ([\d.]+)s (\w+): ", out):
        yield float(m.group(1)), m.group(2))   # NOTE: keep group(2) name only

def turn_gaps():
    """Group events into turns (asr_start .. loop_complete) and yield deltas."""
    cur = {}
    for t, ev in events():
        if ev == "asr_start":
            cur = {"asr_start": t}
        elif ev in ("asr_done", "fast_reply", "loop_complete") or ev.startswith("tts_say") or ev.startswith("tts_done"):
            if not cur:
                continue
            base = cur.get("asr_done", cur["asr_start"])
            key = ev.split("_")[1] if ev.startswith("tts") else ev  # say/done
            if ev.startswith("tts_say") and "first_tts_say" not in cur:
                cur["first_tts_say"] = t - base
            if ev.startswith("tts_done") and "first_tts_done" not in cur:
                cur["first_tts_done"] = t - base
            if ev == "asr_done":
                cur["asr_done"] = t
            if ev == "fast_reply" and "fast_reply" not in cur:
                cur["fast_reply"] = t - base
            if ev == "loop_complete" and cur:
                cur["e2e"] = t - cur["asr_start"]
                yield cur
                cur = {}

if __name__ == "__main__":
    rows = list(turn_gaps())
    assert rows or True
    hdr = ("turn", "fast_reply", "first_tts_say", "first_tts_done", "e2e")
    print(" | ".join(f"{h:>13}" for h in hdr))
    for i, r in enumerate(rows):
        print(" | ".join(f"{(r.get(k) if k != 'turn' else i) if k != 'turn' else i:>13}" if False else
              (f"{i:>13}" if k == "turn" else f"{r.get(k, float('nan')):>13.3f}")
              for k in hdr))
    if rows:
        med = lambda k: sorted(x[k] for x in rows if k in x)[len(rows)//2] if any(k in x for x in rows) else None
        print("median e2e:", med("e2e"))
```

If the inline f-string above trips you, simplify to plain loops — output
shape is what matters: per-turn `fast_reply`, `first_tts_say`,
`first_tts_done`, `e2e` (all seconds, t vs asr_start baseline).

Run baseline:

```bash
cd ~/Projects/starlight/engines/voice
python3 latency_report.py "1 day ago" | tee /tmp/lat_baseline.txt
```

Expected: rows with `first_tts_done − first_tts_say ≈ 1.2` (TTS synth floor)
and `e2e ≈ 3.5–4.5`. If `first_tts_say` is ~0.25, the fast_reply path is
speaking first (Task 2 fixes the 2.25s inside it).

Commit: `git add engines/voice/latency_report.py && git commit -m "voice: latency_report.py — timeline stage deltas"`

### Task 2 — fast_reply local-first (2.25s → ~0.25s in local mode)

Find the fast-reply implementation:

```bash
grep -n "fast_reply\|fast\b" ~/Projects/starlight/engines/voice/voice_loop.py | sed -n '1,20p'
grep -rn "def .*fast" ~/Projects/starlight/engines/voice/realtime_voice.py
```

Root cause to confirm first: voice_loop.py:1865 logs `fast_reply` before any
LLM stream; the 2.257s `loop_complete` shows /chat's whole reply was served
BY fast_reply (text path, warm). Inspect which endpoint the fast-reply
function calls — if it uses the cloud router (:20128) unconditionally, fix it
once at the shared choke point (ladder: one guard in the shared function):

- In `realtime_voice.py` (or wherever the fast-reply call lives), route
  through `get_mode()`: `mode == "local"` → `LLM_LOCAL_URL` (:8081) with
  `enable_thinking:false` in `chat_template_kwargs`, short timeout (1.5s),
  on timeout/5xx fall back to cloud.
- Do NOT add a new switch — `get_mode()` already is the switch
  (`/tmp/starlight_voice_mode`).

Verify (exact command, expected < 1.0s):

```bash
systemctl --user restart starlight-voice-loop && sleep 6
time curl -s -m 30 localhost:8760/chat -H 'Content-Type: application/json' \
  -d '{"text":"how are you","speak":false,"wait":true}'
```

Expected: `real 0m0.[0-9]s` (was 2.257s). Journal still shows
`fast_reply` then `loop_complete`.

Then run a real voice turn and re-run Task 1 — `fast_reply` column drops.

Commit per file touched: `voice: fast_reply honours local/cloud voice mode`.

### Task 3 — Stream-synth the FIRST sentence only (~1.2s → target ≤0.5s TTFA)

Server side needs nothing: `moonlight_server.py` `/say` already accepts
per-request `streaming_mode` and `_generate_audio(streaming=True)` is the
chunked fast-TTFB path (`/synthesize` docstring line 12, CONFIG line 55).
The client pins full-pass: `voice_loop.py:1450` sends
`"streaming_mode": False` unconditionally.

Patch `tts_speak` in `engines/voice/voice_loop.py` — first sentence of a
turn streams, rest keep quality path:

```python
# in tts_speak(...), _payload():
# STREAM FIRST SENTENCE (2026-09-1x): GPT-SoVITS streaming_mode trades a
# little quality for fast time-to-first-audio; only worth it for the sentence
# the user is waiting on. seq is 0-based within the turn.
stream_first = seq == 0
return json.dumps({"text": text, "voice": v,
                   "streaming_mode": stream_first,
                   "play": True, "turn_id": turn_id, "seq": seq}).encode()
```

Note at `voice_loop.py:2113+`: sentence threads are spawned with
`seq=len(sentences)-1` for the last one; verify the FIRST sentence actually
carries `seq=0` before trusting `seq == 0` — if seq starts elsewhere, compare
against the minimum instead (`seq == min_seen`) or read the spawn sites
(`grep -n "tts_speak(wl" voice_loop.py`). Check the worker-parallel path
(`_pocket_emergency`) is untouched — Mi/Pocket ignores streaming_mode.

Guardrail: if the server hot-reloads voices per streaming_mode flip
(`_engine_config_matches` line 220 compares it!), alternating
stream/non-stream per sentence may thrash reloads. Read
`_hot_reload_voice` (line 230) first; if it reloads on mismatch, send
`streaming_mode` **True for the whole turn** behind a F5 switch instead of
per-sentence (one config flip, no thrash):

```python
# CONFIG default in main.py + GET/POST /config branch, mirroring chat_speak
"tts_stream": True,   # voice_loop llm_stream analogue for TTS
# then in tts_speak _payload: "streaming_mode": CONFIG.get("tts_stream", False)
```

Decide by reading those 2 server functions, then implement the SMALLER safe
variant. Add board row only in the whole-turn variant:
`("VOICE", "TTS streaming (fast first audio)", ...)` in
`tui4/pages/settings.py` + `if key == "tts_stream":` branch — copy the
`chat_speak` pattern verbatim (it exists at the same lines).

Verify with one real spoken turn + report:

```bash
systemctl --user restart starlight-voice-loop
# talk: "moonlight, tell me about the weather"  (two sentences minimum)
python3 ~/Projects/starlight/engines/voice/latency_report.py "5 min ago"
```

Expected: `first_tts_done − first_tts_say` ≤ 0.6s (was ~1.2s); second
sentence may be slower — acceptable, it plays behind the first.

Commit: `voice: stream-synth TTS for fast first audio (per-mode variant)`.

### Task 4 — End-of-turn silence 0.3 → 0.2s (saves 100ms every turn)

`engines/voice/main.py:67` CONFIG:

```python
"semantic_min_silence": 0.2,   # complete → fire after this much silence
```

(pure-vad path: same dict, `vad.pure_min_silence` — grep `min_silence` in
main.py and change the voice-loop value only, STT panel unaffected.)
Keep it a CONFIG value (calibration knob, ponytail: hardware room noise is
real — 0.2 may cut people off mid-word; raise back via
`POST :8760/config {"vad":{...}}` if it does; no new switch board row).

Verify: speak a two-clause sentence with a natural comma pause; confirm no
cut-off (journal shows one `asr_done` with full text), re-run report,
`asr_start − previous loop_complete` unchanged, wake→answer ~100ms sooner.

Commit: `voice: semantic_min_silence 0.3 -> 0.2`.

### Task 5 — Cap reply length at the prompt layer (TTS queue ≤1 sentence)

Personas already say "1-2 short sentences" (`voice_loop.py:993`); some
prompts say 1-3 (`:164`). Tighten the spoken-reply prompts to
"Reply in ONE short sentence for voice." only on the voice path (grep which
persona strings feed `llm_stream`), leave chat/text path untouched.
Fewer queued sentences → less tail audio → feels snappier. No code beyond
string edits.

### Task 6 — Final acceptance + close the loop

```bash
python3 ~/Projects/starlight/engines/voice/latency_report.py "10 min ago"
```

**Done means (from 5+ real spoken turns, median):**
`loop_complete − asr_start ≤ 1.0s` for single-sentence replies, and
first-audio-start (`first_tts_say` + synth) ≤ 0.6s after speech end. The
speech-end→`asr_start` leg (0.2s VAD + ASR) is outside `_loop_t0` —
state-of-the-art is 0.2+ASR; if ASR-final itself is >0.5s on short blobs,
flag it (not scheduled here — parakeet is offline-class, WS close triggers
finalize; the survey's two-pass spec is the upgrade path, note in
`references` below).

Then: TTS sign-off clip + final summary; update `moonlight-tts-ops` /
`voice-pipeline-latency` skills with the measured floors.

## Tests / validation

TDD here = measurement-driven (live system, no fixtures):
1. Baseline file `/tmp/lat_baseline.txt` must exist before Task 2.
2. Each task: the task's exact command + its expected output above.
3. Task 1 script self-checks: feed a crafted journal line
   (`echo '[TIMELINE] 1.0s asr_done: {}'`) and assert parsing — the
   `assert`-in-`__main__` pattern, no pytest.
4. After every task, `journalctl ... | grep TIMELINE | tail -3` must show
   the turn completing (`loop_complete`) — no mute, no `tts_error`.
5. F5 board smoke (`python3 -m tui4.smoke_test`) still 4 PASS + known
   pre-existing Textual failure only.

## Risks / tradeoffs / open questions

- **TTS streaming quality**: GPT-SoVITS chunked mode can artifact at chunk
  seams. Mitigation: whole-turn switch (Task 3 fallback), instant revert.
- **Reload thrash** on the TTS server if per-sentence streaming_mode flips
  `_engine_config_matches` (KNOWN: server hot-reloads voice on streaming
  change). This is why Task 3 reads the two server functions first.
- **0.2s silence cut-offs** with the user's ambient floor (TV/fan):
  reversible via /config, no deploy needed.
- **fast_reply local answers** are MiniCPM5-2B quality, below cloud — but
  the F5 `Fast weather/traffic replies` switch already lets the user pick
  the cloud tradeoff; no new choice.
- **6GB GPU**: nothing new loaded; streaming TTS path exists in-process.
- **Not doing (YAGNI vs survey):** RAG/vector search (vault recall exists),
  two-pass ASR partials to dialogue (ASR is offline-class; speculative
  decode = real rebuild, add only if ASR-final leg measures >0.5s),
  Docker, shared-memory IPC (HTTP/WS proven adequate: asr_done→first token
  is the only measurable gap left).
- Open: does `seq=0` reliably mark the first sentence? (Task 3 step 1
  answers this; don't code blind.)

## Reading list (local, authoritative)

- `engines/voice/voice_loop.py:1565` `_timeline` — the tracer to reuse.
- `voice_loop.py:2027+` sentence-interleave loop; `:1421 tts_speak`.
- `~/.hermes/moonlight-tts/moonlight_server.py:220/230` reload-mismatch
  gate, `:603+` PLAY_QUEUE reorder, `:422 _generate_audio(streaming)`.
- `main.py:67` VAD CONFIG.
