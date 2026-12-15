# Runbook — Starlight diagnosis

Everything here is symptom-first. Commands are copy-paste; nothing needs root
except where the section says so.

## First: is it actually healthy?

```bash
starlight selftest              # all gates
starlight selftest --quick      # skip the slow WER + latency gates
starlight health                # telemetry
python3 tools/vram_log.py --print   # per-process VRAM now
```

Gate thresholds: free VRAM ≥ 800 MiB, RAM available ≥ 2.5 GiB, swap ≤ 60 %,
WER ≤ 10 % / tail recall ≥ 95 %, turn p95 ≤ 1.5 s.

---

## "waiting_vram" / a voice will not load

**Symptom:** persona switch does nothing, or `/say` returns
`503 {"reason": "vram_reserve"}`, or the ASR sits idle because it cannot get
memory.

**Why:** the card is full. The TTS refuses to load a voice when free VRAM is
below `TTS_SWAP_RESERVE_MIB` (900 MiB) — deliberately, because a half-loaded
voice used to end in a core dump and a stranded ASR.

```bash
nvidia-smi --query-gpu=memory.used,memory.free --format=csv
nvidia-smi --query-compute-apps=pid,process_name,used_memory --format=csv
tail -20 logs/vram.csv
journalctl --user -u moonlight-tts | grep REFUSING
```

**Fix:** free something. Check for a second resident voice
(`curl :9880/health` → `voices_loaded`), stop the LLM if you are not using it
(`systemctl --user stop starlight-llm` — it is a fallback, ~1840 MiB), or stop
the ASR. Voices are evicted LRU-first automatically.

If the LLM ctx is too large for the room left, `config/budget.yaml`
(`llm.ctx_base`) is the thing to change, then
`python3 tools/gen_budget_env.py` and restart the LLM.

---

## The ASR is wedged

**Symptom:** no transcripts, or `/health/ready` never leaves `loading`.

```bash
curl -s :8780/health/ready | python3 -m json.tool
journalctl --user -u starlight-asr -n 60
```

- `state: loading` for more than ~2 min → it is still warming (a cold start
  legitimately takes ~90 s and passes through `warming` and even `failed`
  before `ready`; only a persistent `failed` is real).
- `canary.ok: false` → the model is up but decoding is broken. Check
  `cuda_graphs.active` and try `ASR_CUDA_GRAPH_DECODER=0`.
- Service dead → `systemctl --user restart starlight-asr.service`, then wait for
  `ready`. Restart order matters if you restart more than one:
  **asr → tts → llm**.

VRAM starvation looks identical to a wedge: if free VRAM is under ~800 MiB the
ASR cannot initialise. Check that first.

---

## TTS core dump

**Symptom:** `double free or corruption (out)` / SIGABRT in the journal,
`coredumpctl list` shows python3.11 SIGABRT for `moonlight-tts`.

```bash
coredumpctl list --no-pager | tail
coredumpctl info <PID> --no-pager | sed -n '/Stack trace/,$p'
systemctl --user status moonlight-tts
```

The known crash is in **`libportaudio`**, i.e. the playback thread, not the
model. Full analysis and the applied fix: **`docs/tts-crash.md`** — read that
first.

The unit auto-restarts with cooldown, so it usually recovers in ~16 s; if you
see repeated dumps, look for barge-in traffic (`/stop`, `/say` interrupts), which
was the trigger.

To confirm the restart loop is not masking a crash, watch for the recovery log:
`journalctl --user -u moonlight-tts | grep -i "restart\|cooldown"`.

---

## Swap thrash / high swap

**Symptom:** `free -h` shows swap > 60 %, system feels slow, or a unit gets
`MemorySwapMax`-killed.

```bash
free -h; swapon --show
# who holds swap, biggest first
for p in /proc/[0-9]*; do s=$(awk '/^VmSwap/{print $2}' $p/status 2>/dev/null); \
  [ -n "$s" ] && [ "$s" -gt 20000 ] && \
  printf "%9s kB  %s\n" "$s" "$(tr '\0' ' ' <$p/cmdline | cut -c1-60)"; done | sort -rn | head
```

**Do not run `swapoff /dev/zram0`** while zram holds ~13 GiB and RAM available
is lower than that — it cannot fit and will OOM the box. Shrink zram at next
boot instead, or reboot when RAM is free. The full recipe, plus earlyoom and
`vm.swappiness`, is in **`docs/NEEDS_ROOT.md`** (requires root; not applied).

The assistant stack itself only holds a few hundred MiB of swap; the rest is
usually a browser and background agents.

---

## Her voice sounds wrong on some sentences

**Symptom:** one reply sounds like a different person, or "like trash".

1. Is she swapping emotion? Check what the router *would* have done:
   ```bash
   python3 tools/emotion_audit.py            # replay the last 500 log lines
   python3 tools/emotion_audit.py --lines 2000
   ```
   Anything listed there is a candidate false positive.

2. Is a clip being swapped at all? Auto-detection is **off** unless the voice
   has ≥ 3 real reference clips per emotion (it does not today — 1 clip each):
   ```bash
   PYTHONPATH=engines/tts python3 -c \
     "import emotion_router as e; print(e.auto_emotion_allowed('qiqi'))"
   ```

3. Does it sound bad with no emotion involved?
   ```bash
   python3 tools/tts_roundtrip.py     # WER + tail recall baseline 23.8% / 88%
   ```

The classic failure was a keyword cue matching inside a bigger word (`ugh`
inside `th**ough**`), so a calm line was spoken with the *disgusted* clip. Cues
are now whole-word only, phrase-only for common words, and a single weak cue
cannot move her voice. If you find a new one, add it to
`engines/voice/tests/test_tts_emotion_router.py` → now
`engines/tts/tests/test_emotion_router.py` as a must-not-route case.

---

## LLM slow or missing

```bash
curl -s :8081/props | python3 -m json.tool | head
journalctl --user -u starlight-llm | grep "prompt eval"
python3 tools/llm_thread_bench.py current 3     # TTFT / tok/s / CPU
```

Reference: `-t 2 -tb 4`, 505-token prompt → TTFT 185 ms, ~77 tok/s.

If the service is **inactive**, check whether something stopped it: a
`Requires=` on another unit propagates stops (this happened, and took the
quality probe to 0/11). It should be `Wants=` + `After=`.

---

## Turn-by-turn latency

```bash
starlight selftest            # p50/p95 over 20 scripted turns
journalctl --user -u starlight-voice-loop | grep VoiceLoopComplete | tail -30
```

Current measured: **p50 0.22 s, p95 0.60 s** (targets 1.0 / 1.5 s).

The per-event `latency` field is unreliable (0 on most turns) — use selftest.

Budget order when a turn feels slow: TTS synth time (journal `[PLAY] chunk …
dur=`) → LLM TTFT (journal `prompt eval time`) → ASR (`asr_ms` in the event).

---

## Restarting things safely

```bash
systemctl --user restart starlight-asr.service     # then wait for :8780 ready
systemctl --user restart moonlight-tts.service     # then wait for :9880 ok
systemctl --user restart starlight-llm.service     # then wait for :8081 ok
```

One at a time, in that order, with a health check between — a GPU service
restarted while the others are mid-flight is how the VRAM guard trips. Drop-in
config lives in `<unit>.service.d/`; the base unit files and the pre-change
copies are in `docs/backups/2026-10-17/`.
---

## Addendum — 2026-10-17

### "The ASR takes 10 seconds to finalise"

**It does not.** That number came from a harness that never sent
`input.commit`. Measured correctly, last-sample → final is **p50 38 ms /
p95 258 ms**.

If you ever see 10 s, the client is not committing. Check that
`service_asr.finish()` is being called (`journalctl -u starlight-voice-loop |
grep input_commit`); the 10 s `ASR_NO_AUDIO_COMMIT_S` timer only fires when a
client dies mid-utterance. **Do not "fix" this by adding VAD to
`asr_service`** — endpointing is deliberately client-side so the GPU stays
idle while the user is quiet.

### She says the wrong thing for one line only

Run the audit first; it replays the router over the conversation log:

```bash
python3 tools/emotion_audit.py
```

Auto-emotion routing is **off** unless a voice has ≥3 real reference clips per
emotion (it has 1 each), so a voice swap is almost never the cause. Check in
this order:

1. `grep _RESOLVE` the text through `nlp_tts.normalize` — the lexicon in
   `config/tts_lexicon.yaml` runs first and can rewrite acronyms
2. is it a known acoustic failure? `MiniCPM` → "many CPM" and
   `llama.cpp` → "MSCP" are **downstream of the text front-end** — the
   lexicon fixes the text and the model still mispronounces it
3. `python3 tools/tts_roundtrip.py` for the WER baseline

### TTS edits to nlp_tts don't seem to apply

`~/.hermes/moonlight-tts/nlp_tts.py` is a **symlink** to
`engines/tts/nlp_tts.py`. If someone replaced it with a real file, the runtime
silently uses that copy and repo edits stop having any effect. Check:

```bash
ls -l ~/.hermes/moonlight-tts/nlp_tts.py     # must be a symlink into the repo
```

### Partials flicker ("fourty" → "forty" → "fourteen")

LocalAgreement-2 should prevent this. Verify it is on:

```bash
curl -s :8780/health/ready | python3 -m json.tool | grep -i agreement
# or set ASR_LOCAL_AGREEMENT=0 in starlight-asr.service to disable
```

### Real turn latency (end of speech → first audio)

Still **unmeasured**. Synthetic audio cannot pass the acoustic wake gate, so
the PipeWire virtual-mic harness (`tools/e2e_voice_test.py`) gets the mic
working but never wakes the loop. This needs a person speaking. What is known:
ASR final 38 ms p50, and LLM+TTS from `starlight selftest` at p50 0.20 s /
p95 0.60 s for text turns.
