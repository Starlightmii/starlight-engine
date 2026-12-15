# New persona — vision and foundation

Status: **planned, not implemented.** The switcher has a `+` tile and a
"screens that honest" plan screen (`persona_screen.py::NewPersonaScreen`);
no voice is created yet. Nothing in the TUI claims otherwise.

This document is the contract for the two paths that will make the tile
real. It exists so the UI, the registry and the TTS service can grow
toward one shape instead of three.

## Two ways to give her a new voice

### 1. Quick voice — a reference clip on the base models

The GPT-SoVITS Lite engine already speaks from **base** checkpoints:

| what | where |
|---|---|
| GPT (s1) base | `~/.cache/gsv/s1v3.ckpt` |
| SoVITS (s2) base | `~/.cache/gsv/s2Gv2ProPlus.pth` |
| speaker encoder | `~/.cache/gsv/sv`, `~/.cache/gsv/chinese-hubert-base` |
| per-voice dir | `~/.hermes/moonlight-tts/<engine_dir>/` (`config.yaml`, `ref_audio/ref.wav`) |
| custom weights (v1 voices) | `~/.hermes/moonlight-tts/GPT_SoVITS/{GPT,SoVITS}_weights_v2/` |

A "quick voice" is therefore **not** a training run: it is a new voice
directory with a reference clip + its transcript (`ref_text` in
`config.yaml`), loaded with the generic base weights. `_load_voice()`
already falls back to the base checkpoints when custom weights are
missing — loudly, because the identity will not match. The clone path is:

1. accept a clean reference clip (10–30 s, one speaker, no music),
2. write `<engine_dir>/ref_audio/ref.wav` + `config.yaml` (`ref_text`,
   `ref_lang`, version, speed),
3. register the voice in the TTS `PERSONAS` map and in
   `voices.yaml` (`source: ref_audio`),
4. `POST :9880 /preload` and a canary, then it is switchable.

Cost: one model load (~1 s), no new VRAM. Quality depends entirely on
the clip — this is the "minutes" path, and it should say so.

### 2. Trained voice — long recordings, auto-tuned for this machine

The current two voices are **custom fine-tunes** (`qiqi_web-e50.ckpt`,
`hu_tao_web-e50.ckpt`, SoVITS `*_e25_s*.pth`) served by the same Lite
server. Training is the GPT-SoVITS pipeline (a separate repo:
`GPT_SoVITS/`), not something the TTS server does today.

The vision is an **auto-tuner**: read the machine (GPU, VRAM, host RAM,
disk), pick batch size / precision / sample rate policy, run
preprocess → ASR labels → semantic tokens → GPT + SoVITS training, and
write the two checkpoints into `_WEIGHTS_DIR`. Parameters must be chosen
per machine — the same recipe that fits a 24 GB card OOMs this 6 GB box
(the whole reason Lite keeps **one** voice resident, ~2.9 GB).

Cost: hours, a lot of VRAM, and a fallback story for a failed run (keep
the previous voice). This is the "closest to her" path.

## Registry shape (the foundation already in this repo)

`engines/tts/voices.yaml` / `engines/voice/persona.py` is the single
registry the TUI and engine read. A persona that can be created needs:

```yaml
personas:
  <key>:
    display: <label shown in the switcher>
    voice_id: <TTS voice id>          # currently one per persona
    wake_words: [ ... ]               # editable at runtime (POST /config)
    style: <one line, the copy voice>
    source: builtin | ref_audio | trained
    gpt_sovits:
      engine_dir: <voice dir under ~/.hermes/moonlight-tts>
    pocket:
      mode: ref_wav | builtin
      ref_wav: <path>                 # or builtin_voice
    # planned only:
    # trained_at, training: {audio_dir, transcript, params, base}
```

Today `source` is absent (implicit `builtin`) — do not add it to the
live registry until the create path writes it, so the two sources of
truth (`~/.hermes/moonlight-tts/voices.yaml` and the repo copy) cannot
drift.

The TUI's theme is also part of the contract: `tui4/persona.py` hard-codes
two personas (accent/ring/glow/caption). A created persona needs a
derived accent (deterministic from the key) or a per-persona theme entry;
until then the switcher must not offer creation.

## What the TTS service needs (not built)

- `POST /voice/clone` — multipart: name, ref wav, optional ref_text.
  Validates duration/speaker, writes the voice dir, registers it, runs
  the canary, returns the canonical key. Rejects anything that would
  make two voices resident by accident.
- `POST /voice/train` — async job: long audio + transcript → checkpoints;
  progress endpoints; cancel; keep the previous weights on failure.
- `DELETE /voice/<key>` — unregister (refuse while active).
- The one-resident invariant is load-bearing (6 GB card): every new path
  must swap, never add.

## Gates for each path (write these before shipping)

1. A cloned voice speaks its own ref clip and **not** the resident
   persona's (the sibling-eviction bug class).
2. A failed load restores the previous voice and the canary passes.
3. The registry round-trips (TUI edit → engine → TUI shows the same).
4. VRAM after a create stays under the reserve (`/health` + vram log).
5. No new voice is advertised in the UI before it can speak.

## What ships today (foundation)

- `engines/voice/tui4/persona_screen.py` — the `+` tile, the plan screen,
  and the honest status: "planned · nothing is built yet".
- `engines/voice/tui4/persona_stats.py` — real per-persona measurement
  (turns, last reply, warmth/tease/verbosity) so a new persona would show
  real data the moment it has turns.
- This document.
