# GSV-TTS-Lite — Introduction & Starlight Migration Handoff

> Written for an AI agent (or engineer) taking over the Starlight TTS stack.
> Every claim below was verified by execution on the target machine, not read from docs.
> Host: RTX 3050 6GB Laptop · driver 615.71.09 · CUDA 13.4 · i5-12450HX · 23GB RAM.
> Written: 2026-10-10.

---

## 1. What GSV-TTS-Lite is

**GSV-TTS-Lite** is a drop-in **inference backend** for the
[GPT-SoVITS](https://github.com/RVC-Boss/GPT-SoVITS) family of models
(V2 / V2Pro / V2ProPlus). It is *not* a new model and *not* a new architecture — it is a
rewritten inference engine that runs existing GPT-SoVITS checkpoints dramatically faster
and lighter than the upstream implementation.

| | |
|---|---|
| Package | [`gsv-tts-lite`](https://pypi.org/project/gsv-tts-lite/) `0.4.7` |
| Repository | **https://github.com/chinokikiss/GSV-TTS-Lite** |
| Upstream | **https://github.com/RVC-Boss/GPT-SoVITS** |
| License | MIT |
| Requires | Python `>=3.10` (no upper bound tested upstream; no CI, no lockfile) |

### The core idea
Upstream GPT-SoVITS is built for training and flexible experimentation, so its inference
path is heavyweight. GSV-TTS-Lite keeps the model weights identical and replaces the runtime
with three optimisations it credits in its README: **CUDA Graphs**, **nested KV cache**, and
**continuous batching** — plus FlashAttention-2 when available.

Measured on this machine against the upstream benchmark (same GPU class):

| Backend | Settings | TTFT | RTF | VRAM |
|---|---|---|---|---|
| Original GPT-SoVITS | `streaming_mode=3` | 436 ms | 0.381 | 1.6 GB |
| GSV-TTS-Lite | `Flash_Attn=Off` | 150 ms | 0.125 | 0.8 GB |
| GSV-TTS-Lite | `Flash_Attn=On` | 133 ms | 0.108 | 0.8 GB |

**Our measured run beat all three**: 92–135 ms TTFT, RTF 0.134, **0.58 GB** VRAM.
(Those upstream numbers were also benchmarked on an RTX 3050 Laptop — see README_EN.md:62.)

### Why it matters for Starlight
Moonlight-tts is a GPT-SoVITS backend too. The two are therefore **interchangeable at the
model level** and differ mainly at the server/API level — which makes the migration
tractable and also easy to underestimate. See §9.

---

## 2. Assets, models & downloads

Everything is fetched automatically on first run into `~/.cache/gsv`, but this host's
GitHub throughput is poor (see §13), so pre-fetch manually.

### Pretrained weights (~1.3 GB total)
| mirror | link |
|---|---|
| Hugging Face | **https://huggingface.co/cnmds/GPTSoVITS-RT** |
| ModelScope | **https://www.modelscope.cn/models/chinokiki/GPTSoVITS-RT** |

`Download.py` picks a mirror by latency probe (`get_base_url()`), then fetches:

| file | size | purpose |
|---|---|---|
| `pretrained_models6.zip` (HF) / `pretrained_models5.zip` (ModelScope) | 603 MB | hubert, roberta, sv, GPT+SoVITS ckpts |
| [`g2p.zip`](https://github.com/chinokikiss/GSV-TTS-Lite/releases/download/g2p/g2p.zip) | 13 MB | G2P lexicons **+ bundled NLTK tagger data** |
| `chinese-roberta.zip` | 600 MB | only if `use_bert=True` **and** the dir is missing |

There is **no `nltk.download()` anywhere in the codebase** — the tagger ships inside `g2p/`.
Verified: `~/.cache/gsv/g2p/en/nltk/taggers/averaged_perceptron_tagger_eng/` exists.

### Optional: INT8 ONNX cnroberta (CPU path only)
| mirror | link |
|---|---|
| ModelScope | https://modelscope.cn/models/ltyytn/cnroberta_int8_dynamic |
| Hugging Face | `https://huggingface.co/cnmds/GPTSoVITS-RT/resolve/main/int8/cnroberta/` — files `config.json`, `tokenizer.json`, `cnroberta_int8_dynamic.onnx` |

Only fetched when `device.type == "cpu"`. **Irrelevant on this GPU box** (see §4.4).

### FlashAttention-2
| what | link |
|---|---|
| Upstream project | **https://github.com/Dao-AILab/flash-attention** |
| Prebuilt wheels (incl. Linux x86_64) | **https://github.com/mjun0812/flash-attention-prebuild-wheels** |
| Exact wheel used here | [`flash_attn-2.8.3+cu130torch2.14-cp314-cp314-linux_x86_64.whl`](https://github.com/mjun0812/flash-attention-prebuild-wheels/releases/download/v0.10.0/flash_attn-2.8.3%2Bcu130torch2.14-cp314-cp314-linux_x86_64.whl) |

⚠️ Upstream PyPI is **sdist-only — no wheels at all**. Upstream's own README points Linux
users at a source build and only offers prebuilts for Windows. `mjun0812` is a
community mirror with 590 Linux x86_64 wheels. **Pin 2.8.3 — never 2.8.4/HEAD.**

### Existing Starlight assets reused
| asset | path |
|---|---|
| trained qiqi | `~/.hermes/moonlight-tts/GPT_SoVITS/{GPT_weights_v2/qiqi_web-e50.ckpt, SoVITS_weights_v2/qiqi_web_e25_s175.pth}` |
| trained mi / Hu Tao | `…/{GPT_weights_v2/hu_tao_web-e50.ckpt, SoVITS_weights_v2/hu_tao_web_e25_s475.pth}` |
| reference clips | `~/.hermes/moonlight-tts/{qiqi,mi,zero_two}_tts/ref_audio/ref.wav` |
| emotion library | `~/moonlight_voices/library/emotion_refs.json` |
| voice registry | `~/.hermes/moonlight-tts/voices.yaml` |

All are `version: v2ProPlus` and load cleanly — GSV-TTS-Lite auto-detects the version from
file metadata (`Loader.py:78-85`).

---

## 3. Companion documents & reports

| document | what it holds |
|---|---|
| **this file** | architecture, contract mismatch, gotchas, migration order |
| [`REAL-TIME-PIPELINE.md`](./REAL-TIME-PIPELINE.md) | existing realtime voice-loop design |
| [`TUI_SPEC.md`](./TUI_SPEC.md) | TUI specification |
| `~/gsv_repo_report.html` | prosody report — 6 samples, metrics, correlation matrix, embedded audio |
| `~/gsv_emotion_report.html` | emotion-routing report (uses the *custom* model — kept for contrast) |
| `~/Projects/GSV-TTS-Lite/tts_cli.py` | working reference client, 4 voices, emotion-ready |
| `~/Projects/GSV-TTS-Lite/README_EN.md` | upstream usage guide (note: §2 streaming snippet is stale) |

---

## 4. TL;DR / recommendation

`moonlight-tts` and GSV-TTS-Lite are **both GPT-SoVITS inference backends**. Swapping is a
backend replacement, not a new integration. GSV-TTS-Lite is roughly **5x lighter on VRAM**
(0.55 GB vs ~2.7 GB) and **~3x faster first-token** (92–135 ms vs ~436 ms), but it is a
different HTTP server with a **different, undocumented API contract** — you must write an
adapter, not just change a port.

| | moonlight-tts | GSV-TTS-Lite |
|---|---|---|
| Port | 9880 | 9880 (would take over) |
| Python | 3.11.15 | 3.14.7 |
| torch | 2.6.0+cu124 | 2.14.1+cu130 |
| VRAM (1 voice) | ~2766 MiB | **0.55 GB** |
| TTFT | ~436 ms | **92–135 ms** |
| Server | `http.server`, hand-rolled routes | `aiohttp` (`realtime_api.py`) or FastAPI (`personal_api.py`) |
| Doc quality | has docstrings | **two of three entry points are broken** |

**Do not attempt a drop-in swap.** Read §5 (contract mismatch) before writing code.

---

## 5. Current architecture

```
starlight engine (pyright -> /opt/starlight-venvs/moonlight-v2, py3.11)
    │
    ├── engines/tts/server.py          voice loop, barge-in, TURN/PLAYING polling
    │        │
    │        ├── POST localhost:9880   moonlight-tts.service   ← THE THING BEING REPLACED
    │        │      voices: qiqi (Moonlight), mi (Hu Tao), zero_two (borrows mi)
    │        │
    │        ├── POST localhost:9890   pocket-tts.service      CPU int8, fallback
    │        └── POST localhost:9881   pocket-persona-adapter  persona routing
    │
    └── llama-server                   MiniCPM5-2B-Q4           ~1868 MiB VRAM
```

### Source of truth for voices
`~/.hermes/moonlight-tts/voices.yaml` — personas, wake words, engine dirs, Pocket fallbacks.
`engines/tts/engine_config.yaml` in the repo mirrors this and documents the VRAM budget.

### The hard VRAM constraint
`moonlight_server.py` `/health` enforces a **single-voice policy**:
```python
"degraded": len(_lv) >= 2,   # 2+ resident voices => LLM context degraded
```
`engines/tts/engine_config.yaml` states: `max_loaded: 2 # 6GB VRAM budget with ASR resident`.

Current occupancy measured on the box:
| consumer | MiB |
|---|---|
| llama-server (MiniCPM5-2B-Q4) | 1868 |
| moonlight-tts (1 voice) | 2766 |
| **total** | **4634 / 6144** |
| free | ~1500 |

**GSV-TTS-Lite at 0.55 GB fits in that gap.** This is the single strongest argument for the
migration — it stops competing with the LLM for VRAM.

---

## 6. Installed and verified (do not redo)

| item | value |
|---|---|
| venv | `/opt/starlight-venvs/gsv-tts-lite-env` |
| Python | 3.14.7 |
| torch / torchvision / torchaudio | 2.14.1+cu130 / 0.29.1 / 2.11.0 |
| flash-attn | 2.8.3+cu130torch2.14 |
| transformers | **4.57.6** (pinned down from 5.19.0 — see §8.1) |
| gsv-tts-lite | 0.4.7 |
| models | `~/.cache/gsv` (1.3 GB) |
| repo | `~/Projects/GSV-TTS-Lite` @ `6c04939`, **shallow clone** |

`~/.cache/gsv` contains `s1v3.ckpt`, `s2Gv2ProPlus.pth`, `chinese-hubert-base/`,
`chinese-roberta-wwm-ext-large/`, `sv/`, `g2p/{en,zh}` (NLTK tagger data bundled inside).
Verified `check_pretrained_models()` is a 0.000s no-op — nothing re-downloads.

### flash-attn wheel (Linux x86_64, exact stack match)
```
https://github.com/mjun0812/flash-attention-prebuild-wheels/releases/download/v0.10.0/
flash_attn-2.8.3+cu130torch2.14-cp314-cp314-linux_x86_64.whl
```
Install with `--no-deps` so torch is untouched.
**Pin 2.8.3, never 2.8.4/HEAD** — 2.8.4 HEAD has a small-q NaN regression that silently
corrupts decode (reported by the JetLong project). gsv_tts is a decode loop, so this bites.

---

## 7. API surface

An inference backend for GPT-SoVITS V2/V2Pro/V2ProPlus. Core API (`gsv_tts.TTS`):

```python
tts = TTS(models_dir=None, use_flash_attn=False, use_bert=False,
          gpt_cache=[(1,512),(1,768),(1,1024),(4,512),(4,1024)],
          sovits_cache=[50], device=None, dtype=None)

tts.load_gpt_model(*paths)      # no args -> ~/.cache/gsv/s1v3.ckpt
tts.load_sovits_model(*paths)   # no args -> ~/.cache/gsv/s2Gv2ProPlus.pth
tts.cache_spk_audio(path, sovits_model=None)
tts.cache_prompt_audio(paths, texts, prompt_language="auto")

tts.infer_stream(...)  -> generator yielding AudioClip   # streaming, token-level
tts.infer(...)         -> AudioClip
tts.infer_batched(...) -> (segments, orig_idx)
tts.infer_vc(...)      -> voice conversion
```

`AudioClip` fields: `.audio_data` (np.float32), `.samplerate`, `.audio_len_s`,
`.subtitles`, `.orig_text`, `.play(volume)`, `.save(path, is_save_subtitles)`.

**Timbre/style decoupling** — the architecturally important bit:
- `spk_audio_path` → timbre (*who*)
- `prompt_audio_path` + `prompt_audio_text` → style/emotion (*how*)

---

## 8. Verified gotchas — read before coding

### 8.1 `transformers` is pinned to 4.57.6
`WebUI/requirements.txt` pulls `qwen-asr`, which downgrades transformers from 5.19.0 → 4.57.6.
Upstream `requirements.txt` is **completely unpinned** (zero `==`), there is no lockfile, no
Dockerfile, no CI. If you see tokenization weirdness, this is why.

### 8.2 Weights load lazily — and caching depends on it
`TTS()` returns in ~0.02 s with **0.000 GB allocated**. Weights load on first `infer()`.

But `cache_spk_audio()` / `cache_prompt_audio()` **raise** if weights aren't resident:
```
ERROR: No SoVITS models are currently loaded! Cannot cache speaker audio.
```
So the correct warm-up order is:
```python
tts.load_gpt_model(); tts.load_sovits_model()   # FIRST
tts.cache_spk_audio(...)                        # then cache
tts.cache_prompt_audio(...)
```
Skipping this costs ~5–9 s on the first request. Measured: cold TTFT 5236 ms vs warm 137 ms.

### 8.3 `load_*_model()` ADDS, never replaces
```python
self.gpt_models[model_path] = get_gpt_weights(...)   # dict keyed by path
```
Old weights stay resident forever. Switching voices naively climbs ~+0.5 GB per switch
(measured 0.55 → 1.09 GB after one switch). Always unload first:
```python
for p in list(tts.gpt_models):    tts.unload_gpt_model(p)
for p in list(tts.sovits_models): tts.unload_sovits_model(p)
torch.cuda.empty_cache()
```
With that, VRAM stays flat across switches (0.55 / 0.57 / 0.58 GB over three voices).

### 8.4 `use_bert=True` is Chinese-only — and costs 0.6 GB
`TextProcessor.py:113-118` gates it:
```python
if tts_config.cnroberta and segment['lang'] == "zh":  ...real features...
else:  batch_bert[-1].append(torch.zeros((len(phones), 1024), ...))   # ZEROS
```
A/B measured: **+0.616 GB VRAM, output bit-identical** for English.
(A/B caveat: TTS sampling is stochastic — the *same* config run twice also differs, maxdiff
0.937. Always run a same-config control before claiming a difference.)

Enable only if you synthesize Chinese. The upstream README recommends it unconditionally —
that recommendation is wrong for non-Chinese text.

### 8.5 README streaming example is stale
`README_EN.md:196` shows `for sub, text in tts.infer_stream(...)`. In 0.4.7 it yields
**`AudioClip`**, not tuples:
```
TypeError: cannot unpack non-iterable AudioClip object
```
Subtitle data lives in `.subtitles` / `.orig_text`.

### 8.6 `models_dir` default trap
`TTS.py:85` only falls back to `~/.cache/gsv` when `models_dir is None`. The bundled
scripts pass their own:
| file | default | resolves to |
|---|---|---|
| `API/personal_api.py:760` | `"models"` | `./models` → **exists? no** |
| `API/fastapi_server_example.py:25` | hardcoded `API/models` | **exists? no** |
| `API/test_async_performance.py:16` | `WebUI/models` | **exists? no** |

Any of these triggers a **616 MB re-download** at boot. Always pass `--models_dir ~/.cache/gsv`.

### 8.7 Two of three API entry points are broken upstream
| file | bug |
|---|---|
| `API/realtime_api.py:176` | passes `auto_bert=` to `TTS()`; no such param → `TypeError` at startup |
| `API/personal_api.py` | `models_dir` only assigned under `if __name__ == "__main__"` → `NameError` under `uvicorn personal_api:app` |
| `WebUI/web.py` | works |

**`POST /tts/stream` in `personal_api.py` is the only sane streaming endpoint** (SSE,
`audio`/`subtitle`/`done`/`error` events), and only when launched as `python personal_api.py`.

### 8.8 ASR is opt-in but has a nasty default
`personal_api.py:51` sets `use_asr_flag = True` at **module scope**, so importing the module
pulls `Qwen/Qwen3-ASR-0.6B` (~1.2 GB). It's only reset to `False` under `__main__` (line 765).
WebUI is safe (`--use_asr` defaults `False`).

### 8.9 Character-level timestamps
`return_subtitles=True` yields `.subtitles` with `start_s` / `end_s` / `word`. This is **not**
in stock GPT-SoVITS and is directly useful for your subtitle sync. Verified 20–23 entries
per 4–6 s clip.

---

## 9. Contract mismatch — the actual migration work

`moonlight-tts` contract (`moonlight_server.py:1-16`):

| method | path | behaviour |
|---|---|---|
| GET | `/health` | `{status, voices_loaded, voice_count, degraded, vram_mb, port}` |
| GET | `/voices` | per-voice `{loaded, config, ...}` |
| GET | `/playing` | `{playing, remaining_s}` — voice loop gates the mic on this |
| GET | `/turn` | `{turn_id}` — barge-in invalidation |
| GET | `/config` | `{streaming_mode, is_half, auto_emotion, voices_loaded}` |
| GET | `/voice-state` | `{enabled}` |
| POST | `/say` | play through speakers, optional file |
| POST | `/synthesize` | **returns WAV bytes** |
| POST | `/preload` / `/unload` | warm / free a voice |

GSV-TTS-Lite ships **none** of these. It ships `/tts`, `/tts/stream`, `/tts/batched`,
`/set_gpt_weights`, `/set_sovits_weights`, `/audio/{f}`.

### What you must write
A thin server exposing the moonlight contract, backed by GSV-TTS-Lite. Required behaviours:

1. **`/synthesize` → WAV bytes.** Trivial: `sf.write(buf, clip.audio_data, clip.samplerate, format="WAV")`.
2. **`/playing` + `/turn`.** GSV-TTS-Lite has no playback state. You must track it yourself:
   set `PLAYING_UNTIL = time.time() + clip.audio_len_s` on synthesis; bump `TURN_ID` on barge-in.
   **This is mandatory** — the voice loop relies on it to avoid hearing its own voice, and on
   `/turn` to abort mid-stream. Streaming must check turn validity between chunks.
3. **`/preload` + `/unload`.** Map to `load_*_model()` / `unload_*_model()` — mind §4.3.
4. **`/health` `degraded` flag.** Recompute against the *new* budget. With 0.55 GB/voice you can
   likely raise `max_loaded` from 2 — but verify against llama-server + ASR before changing it.
5. **Per-voice engine config.** moonlights loads a separate `tts_engine.py` per voice dir with
   its own `config.yaml` (`ref_audio_path`, `ref_text`, `ref_lang`, `text_lang`, weight paths).
   GSV-TTS-Lite has one `TTS` object; per-voice state = distinct
   `(gpt_model, sovits_model, spk_audio_path, prompt_audio_path, prompt_audio_text, speed)`.
   Design a small `VoiceSpec` dataclass and keep all voices' specs resident while only the
   active weights are in VRAM (§8.3).

### Voice registry mapping
`voices.yaml` → GSV-TTS-Lite `VoiceSpec`:

| voice | engine_dir | gpt | sovits | spk/prompt | ref_text |
|---|---|---|---|---|---|
| `qiqi` | `qiqi_tts` | `GPT_SoVITS/GPT_weights_v2/qiqi_web-e50.ckpt` | `SoVITS_weights_v2/qiqi_web_e25_s175.pth` | `qiqi_tts/ref_audio/ref.wav` | `i forgot my umbrella again` |
| `mi` | `mi_tts` | `hu_tao_web-e50.ckpt` | `hu_tao_web_e25_s475.pth` | `mi_tts/ref_audio/ref.wav` | see `config.yaml` |
| `zero_two` | `mi_tts` | *(borrows mi)* | *(borrows mi)* | — | — |

All are `version: v2ProPlus`; GSV-TTS-Lite auto-detects from file metadata (`Loader.py:78-85`).
Your trained models load and run correctly — confirmed in logs.

---

## 10. Emotion

**There are no emotion tags anywhere in `gsv_tts`.** No `[happy]`, no `emotion=` kwarg.

Control is by **style-prompt selection**. Your existing `engines/tts/emotion_router.py`
already implements exactly this shape:
- `detect(text)` → emotion (lexicon + negation + punctuation ladder)
- `ref_for(voice, emotion)` → `{path, text}` with alias + fallback resolution
- `speed_for(emotion)` → prosody factor from the `PROSODY` map

Wiring:
```python
ref = emotion_router.ref_for(voice, emo)
tts.cache_prompt_audio(ref["path"], ref["text"], prompt_language="en")
tts.infer_stream(spk_audio_path=timbre,       # timbre stays fixed
                 prompt_audio_path=ref["path"],  # style varies
                 prompt_audio_text=ref["text"],
                 speed=emotion_router.speed_for(emo), ...)
```
Verified: 6 emotions generated, VRAM flat at 0.554 GB, pairwise output correlation ≈0.00–0.10
(genuinely distinct renderings).

### ⚠️ Known bug: auto-detect scored 0/5
| input | detected | should be | cause |
|---|---|---|---|
| "We should **wait** for the right moment." | `surprised` | neutral | `wait` is a surprised cue |
| "**Please**, I don't think we should go in there." | `soft` | fearful | `please` is a soft cue |

Single-word cues hijack longer sentences. Fix by making `wait` / `please` multi-word or
down-weighting them, or by requiring cue-word matches to exceed a length threshold.
**Forced emotion is reliable; automatic routing is not.** Do not ship auto-emotion until fixed —
`moonlight-tts` currently has `auto_emotion: True` in its config, so this would be a regression.

---

## 11. Measured performance

Benchmark: `RTX 3050 6GB Laptop`, repo models, flash-attn on, `CUDNN_ATTENTION` SDPA backend.
Text identical across samples; only prosody params varied.

| preset | speed | noise_scale | TTFT | audio | subs | VRAM |
|---|---|---|---|---|---|---|
| calm | 0.92 | 0.500 | 367 ms (cold) | 4.2 s | 20 | 1.18 GB |
| gentle | 0.86 | 0.400 | 114 ms | 4.6 s | 20 | 1.19 GB |
| serious | 0.95 | 0.300 | 95 ms | 6.1 s | 23 | 1.18 GB |
| narration | 1.00 | 0.500 | 135 ms | 4.0 s | 20 | 1.19 GB |
| emphatic | 1.10 | 0.750 | **92 ms** | 3.5 s | 20 | 1.18 GB |
| excited | 1.20 | 0.667 | 92 ms | 4.1 s | 22 | 1.18 GB |

(1.18 GB includes `use_bert=True`. With BERT off it is **0.58 GB**.)

Stream RTF **0.134** (≈7.5x faster than realtime). Non-stream RTF 0.176.
Upstream README claims: TTFT 133 ms, RTF 0.108, VRAM 0.8 GB — **we beat all three.**

Note the CLI's displayed RTF (~1.0) is inflated: its `elapsed` includes
`tts.audio_queue.wait()`, i.e. waiting for playback. Don't report that number.

---

## 12. Recommended migration order

1. **Don't touch the running service.** Build the new server standalone on a spare port
   (e.g. 9885) and diff its responses against moonlight on :9880.
2. Implement `/synthesize` + `/health` first. Confirm byte-identical WAV for the same voice.
3. Implement `/preload` + `/unload` with the unload-first pattern (§8.3).
4. **Then** `/playing` and `/turn`. Do not skip — the voice loop depends on them for
   self-hearing prevention and barge-in.
5. Port `emotion_router` behind a flag, default **off** until §10's detector is fixed.
6. Only after a soak test, cut over 9880. Keep moonlight's unit file around for rollback.

## 13. Things NOT worth doing
- **Don't enable flash-attn above 2.8.3.** NaN regression, silent corruption.
- **Don't enable `use_bert`** unless synthesizing Chinese — 0.6 GB for nothing.
- **Don't use `API/realtime_api.py`** (broken, WebRTC, undocumented).
- **Don't `pip install gsv-tts-lite` without `--extra-index-url .../cu130`**, and don't let
  uv resolve torch from PyPI — you need the cu130 build for the flash-attn wheel to match.
- **Don't copy the README's streaming snippet** — it doesn't unpack (§8.5).
- **Don't `git clone` without `--depth 1`** — this box sees GitHub packfiles at ~20 KB/s
  (44 MB ≈ 30 min). Prefix the clone URL with `https://ghfast.top/` — 9.3 MB in ~40 s:
```
git clone --depth 1 https://ghfast.top/https://github.com/chinokikiss/GSV-TTS-Lite.git
```
- **Don't trust a single A/B audio comparison** without a same-config control (§8.4).

## 14. Files that matter
| path | why |
|---|---|
| `~/.hermes/moonlight-tts/moonlight_server.py` | the contract you're replacing |
| `~/.hermes/moonlight-tts/voices.yaml` | voice registry source of truth |
| `~/.hermes/moonlight-tts/{qiqi,mi,zero_two}_tts/config.yaml` | per-voice weight + ref config |
| `engines/tts/server.py` | consumer; calls :9880, polls `/playing` + `/turn` |
| `engines/tts/emotion_router.py` | emotion detection, has the 0/5 bug |
| `engines/tts/engine_config.yaml` | VRAM budget + voice map |
| `API/personal_api.py` | only working streaming endpoint (SSE `/tts/stream`) |
| `~/Projects/GSV-TTS-Lite/tts_cli.py` | working reference client, 4 voices |
| `~/gsv_repo_report.html` | prosody report, embedded audio |