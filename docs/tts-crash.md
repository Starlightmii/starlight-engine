# TTS native crash — analysis and fixes (step 4)

Date: 2026-10-17. Evidence: `coredumpctl` on the 2026-10-17 19:01:03 SIGABRT,
PID 3367494, unit `moonlight-tts.service`.

## Summary

| | |
|---|---|
| Symptom | `double free or corruption (out)`, then SIGABRT (`status=6/ABRT`) |
| Frequency at baseline | 6 core dumps in ~3 h (16:41, 16:43, 16:44, 17:01, 18:45, 19:04) |
| Faulting library | **`libportaudio.so.2.0.0`** (PortAudio playback) |
| Faulting thread | 3367609 — an audio playback thread, NOT the inference thread |
| Not the cause | TTS inference, BERT, cuDNN compute, VRAM exhaustion |

**Correction to earlier documentation.** Previous notes in this repo attributed
the crash to BERT extraction / model inference. The core dump does not support
that: the failing thread's stack resolves to PortAudio, not to torch or cuDNN.
The earlier theory was wrong.

## Evidence

`coredumpctl info 3367494`:

```
Signal: 6 (ABRT) si_code: SI_TKILL
Stack trace of thread 3367609:
 #0  0x00007fc1ade9a17c  n/a                 <- libc: abort / malloc check
 ...
 #7  0x00007fc1acc3b155  /usr/lib/libportaudio.so.2.0.0 + 0xf155
 #8  0x00007fc1acc3b1a9  /usr/lib/libportaudio.so.2.0.0 + 0xf1a9
 #9  0x00007fc1ad31c052  n/a
```

`si_code: SI_TKILL` means the process sent SIGABRT to itself — consistent with
glibc's own `malloc()` detecting the corruption and calling `abort()`, which is
exactly the `double free or corruption (out)` message seen in the journal.

The loaded-module list for the dump is dominated by cuDNN 9, which is why the
crash looked compute-related; but cuDNN appears only as *mapped* modules, not on
the faulting stack.

### What could not be resolved

`gdb` cannot symbolise the frames: the shared-library file-backed pages are not
readable out of the dump, so `info sharedlibrary` and deeper frames come back as
`n/a`, and the TTS engine has no debug symbols. The precise C function and line
inside PortAudio is therefore **unverified**. What is verified is the library and
the thread.

## The race (identified from the code)

`engines/tts/server.py` had two independent users of `sounddevice`:

- the **playback worker** calling `sd.play(audio, sr, blocking=True)`
- **HTTP handler threads** calling `sd.stop()` directly, from `/stop`, `/say`
  barge-in, and `/preload`

`sounddevice` tears the PortAudio stream down when a blocking `play()` returns.
If another thread is inside that stream's callback at that moment, the callback
frees already-freed memory. That is the double free.

## Fixes applied

1. **`PYTHONFAULTHANDLER=1`** on the TTS unit, so the next crash prints the
   Python-level frame to stderr instead of only the glibc message.

2. **Single-owner sounddevice access** (the actual fix). One thread now touches
   `sounddevice`:
   - `SD_LOCK` (RLock) wraps `sd.play(...)` in the playback worker.
   - Handlers call `_request_stop()` instead of `sd.stop()`. It tries to take
     `SD_LOCK` with a short timeout; if a chunk is playing it sets
     `_STOP_REQUESTED` and the **worker** performs the real `sd.stop()` at the
     next chunk boundary.
   - There is now exactly one `sd.stop()` and one `sd.play()` in the file, both
     worker-owned.

   Trade-off, stated honestly: barge-in now lands at the next chunk boundary
   (<= one chunk, ~1-2 s) rather than mid-sample. That matches what the
   in-order/reorder buffer already assumes, but it is a latency change and was
   not A/B'd against a human ear.

## Not fixed / not done in step 4

- **The root cause inside PortAudio** is not fixed; the race that reaches it is.
  A durable fix is a single persistent `sd.OutputStream` that chunks are written
  into, with `stream.abort()` for barge-in, so no stream is created/destroyed per
  chunk at all. That is a larger refactor than this step.
- **gsv-tts-lite 0.4.7 comparison (4b) NOT DONE.** Needs a separate venv, a
  network install, a 12-sentence round-trip gate and 200 consecutive syntheses.
  Not attempted here.
- **Timbre/style separation (4c) NOT POSSIBLE on the pinned engine.** The
  installed engine (`~/.hermes/moonlight-tts/qiqi_tts/src/GPT_SoVITS`) exposes
  `ref_audio_path` / `prompt_text` / `prompt_lang` only. There is no
  `spk_audio_path` or `prompt_audio_path`, so a style-only swap cannot be
  expressed. This requires 4b's upgrade.
- **Explicit `gpt_cache` / `sovits_cache` (4d) NOT POSSIBLE on the pinned
  engine** — no such parameters exist in `TTS.py` / `tts_engine.py`; the closest
  knobs are `overlap_length`, `min_chunk_length`, `first_chunk_tokens`.
- **Sampling A/B (4e) INCONCLUSIVE.** Request `temperature` / `top_k` /
  `repetition_penalty` were being silently ignored (hardcoded `top_k=5`, and
  temperature left to the engine default of **1.0**). That is now fixed and they
  are plumbed through — but the output is **byte-identical** across
  temperature 0.6 / 0.7 / 0.8, because `_seed_for()` pins a deterministic
  per-(text, voice) seed. A/B is impossible until the seed varies with sampling
  params. Verified with SHA-1 of the WAVs: `4f2d0b44d9d2` for all three.
- **Clause splitting (4f) implemented but DEFAULT OFF.** Measured: it cut a long
  line from 14.32 s to 13.54 s of audio (7.2 s wall), but round-trip quality got
  worse — mean WER 23.8% -> 39.6%, tail recall 88% -> 71% ("and then she waited"
  came back as "and she waited"). Quality wins, so it ships behind
  `MOONLIGHT_CLAUSE_SPLIT=1`.

## Round-trip baseline for future comparisons

`python3 tools/tts_roundtrip.py` (8 sentences, qiqi, :9880 -> :8780):

```
mean WER 23.8%   mean tail recall 88%
```

Known weak spots in that set, so they are not mistaken for new regressions:
- spelled-out numbers (`three thousand two hundred and forty four` -> `3240`)
- `MiniCPM` -> `many CPM`
- the long first sentence (clipped tail, 67%)