# LLM + Emotion Engine — Configuration, Behaviour, and the `ugh`-in-`though` Bug

Generated 2026-10-17. Every number below was read from the **running system**
(`/proc/<llama-server>/cmdline`, `GET :8081/props`, `nvidia-smi`, live HTTP calls),
not from config comments.

---

## 1. LLM — what is running

| Item | Value | Source of truth |
|---|---|---|
| Binary | `/usr/bin/llama-server` | `/proc/<pid>/cmdline` |
| Model | `models/MiniCPM5-2B-Q4_K_M.gguf` (1.45 GB) | cmdline `-m` |
| Alias | `moonlight-minicpm5-2b` | cmdline `--alias` |
| Bind | `127.0.0.1:8081` (loopback only) | cmdline |
| Unit | `services/starlight-llm.service` | `EnvironmentFile=config/llm_ctx.env` |
| Live context | **16384** | `GET :8081/props` → `default_generation_settings.n_ctx` |
| Slots | **1** (`--parallel 1`) | `GET :8081/props` → `total_slots` |
| Role | **offline fallback only** | unit header comment |

Only one other model exists on disk: `Qwen3.5-0.8B-Q4_K_M.gguf`. There is no 4B
model available, so "use more VRAM" is currently spent on KV cache and headroom,
not on a bigger brain.

### 1.1 Server flags (live, in order)

| Flag | Value | Why (measured rationale, from unit comments) |
|---|---|---|
| `-ngl` | `99` | full GPU offload; matmuls leave the CPU |
| `-b` | `512` | was 64 — a 64-token prompt batch throttles **prefill**, and prefill is the voice-turn latency budget |
| `-ub` | `128` | physical batch (smaller than `-b` to bound VRAM) |
| `-fa` | `on` | FlashAttention — cheaper K/V reads |
| `-ctk` / `-ctv` | `q8_0` | quantised GPU KV; ~2x less KV than f16, negligible quality loss |
| `-kvo` | — | keep KV on GPU (avoid host offload stalls) |
| `--repack` | — | repack weights to the matmul kernel's preferred layout |
| `-np` | `1` | **required**; multiple slots split the KV cache and tank tok/s for a single speaker |
| `--cache-prompt` | — | reuse the cached system-prompt prefix across turns (default-on, kept explicit) |
| `--reasoning` | `off` | no thinking block; we want the reply immediately |
| `--temp` | `0.7` | default generation setting |
| `--top-p` | `0.9` | nucleus cut-off |
| `--repeat-penalty` | `1.1` | stops her looping "Want to talk about…? / What would you like to talk about?" |
| `--warmup` | — | pre-run so turn 1 isn't a cold start |
| `-t` / `-tb` | `10` / `10` | was 6/6 — tokenisation, sampling and the server loop stay on CPU even with `-ngl 99`; this box has 12 cores |
| ctx | from env `LLAMA_ARG_CTX_SIZE=16384` | **must not** be set via `ExecStart -c`; CLI overrides the env and silently makes the governor inert |

### 1.2 Client-side sampling

Set per-request by the voice loop, not by the unit:

| Where | Field | Value |
|---|---|---|
| `realtime_voice.llm_call_local` (non-stream path) | `max_tokens` / `temperature` / `top_k` / `top_p` | `200` / `0.7` / `20` / `0.8` |
| `voice_loop.llm_stream` (cloud/fast path) | `max_tokens` / `temperature` / `stream` | `60 if fast else 300` / `0.7` / `true` |
| local streaming fallback | `max_tokens` / `temperature` / `stream` | `300` / `0.7` / `true` |

`llm_stream=False` is the default (F5 "LLM streaming" OFF) — the fork's streaming
path used to crash, and a single batched reply is the stable behaviour.

### 1.3 Prompt assembly

```
system = PERSONA_PROMPTS[persona]          # identity + persona (voice_loop)
       + SHARED_SPEAK_RULES + SHARED_ASR_RULES + SHARED_AWARENESS
       + PERSONA_FEWSHOT[persona]          # 2 exchanges, added 2026-10-17
messages = [system] + few-shot + [user]
```

**Fast-path short-circuit** (`voice_loop.llm_stream`): greetings/chitchat go to
the local model instead of the cloud router (local TTFT ~100 ms vs cloud ~1000 ms),
but the heavy addenda (~1200 tokens) are skipped. Guards: not when a mood is
active, and **only for speaker `starlight`** so the devotion line never applies to
strangers.

**Why few-shot matters** (measured A/B on the live model, same seed):

| Query | no few-shot | with 2-shot |
|---|---|---|
| `open the terminla` | "I'm not sure what you're referring to—could you clarify?" | "Run open-terminal, or press ctrl-alt-t." |
| `hi` | "hello, moonlight" (greets *itself*) | "Hello, Starlight. How are you?" |

The prefix is cached by `--cache-prompt`, so the extra prefill is paid once per
session, not per turn. Benchmark: `tools/llm_quality_probe.py` → **11/11 (100%)**.

### 1.4 VRAM governor (`engines/voice/vram_budget.py`)

```
policy 5500 = system.vram_budget_mb in MASTER.yaml
           (or nvidia_total - 644 = 6144 - 644)
kv_mb = max(TTS_SWAP_RESERVE_MIB, policy - ASR_MB - voices*TTS_VOICE_MB - LLM_BASE_MB)
ctx   = clamp(kv_mb * 2^20 / bytes_per_token, CTX_MIN=8192, CTX_BASE=16384)
```

| Constant | Value | Meaning |
|---|---|---|
| `ASR_MB` | 1400 | Parakeet FP16 + WS server (measured 1322–1504) |
| `LLM_BASE_MB` | 1860 | 2B Q4_K_M weights + CUDA overhead |
| `TTS_VOICE_MB` | 1500 | one resident GSV-Lite voice |
| `KV_BYTES_PER_TOKEN` | 12096 | q4_0: 42 layers × 256 embd_gqa × 2 × 9/8 |
| `CTX_BASE` / `CTX_MIN` | 16384 / 8192 | max / floor |
| `TTS_SWAP_RESERVE_MIB` | **900** | **new 2026-10-17** — headroom a 2nd voice needs to load |

Live measurement: **4827 MiB used of 6144** → LLM 1840, ASR 1384, TTS ~1570, leaving
~900 MiB free. That reserve is deliberate: loading a second TTS voice transiently
needs ~700–900 MB on top of the resident one, which is how the ASR previously got
stuck in `waiting_vram` (and accompanied the engine core-dump). The KV cache can no
longer eat it.

---

## 2. Emotion engine — what it actually is

It is **not** a neural classifier. It is a **keyword → reference-clip router**
that re-colours a GPT-SoVITS/GSV-Lite utterance by swapping the speaker-reference
audio the model clones from.

### 2.1 Pipeline (server-side, `engines/tts/server.py`)

```
/say text
  └─ _resolve_emotion(payload, text, voice)          # explicit > auto-detect > None
       ├─ payload["emotion"] given?      use it ("none" disables)
       └─ auto_emotion (default True)    emotion_router.detect(text)[0]
  └─ emotion_router.ref_for(voice, emotion)  → {path, prompt_text} or None
  └─ _generate_audio(..., ref_audio_path, prompt_text, speed_factor=PROSODY[emo])
```

Two knobs in `PROSODY` per emotion: **which clip she clones** (timbre/emotion
colour) and **how fast she reads** (`speed_factor`). Both feed the same synth call.

### 2.2 Files and data

- `engines/tts/emotion_router.py` — lexicon, aliases, prosody table.
- Library: `~/moonlight_voices/library/emotion_refs.json` — currently only
  **2 entries**: `qiqi` and `hutao` (the canonical voices). Most emotions have no
  real clip and resolve through fallback.

### 2.3 `LEX` — 15 emotions, plain substring cues

```
happy       glad happy yay wonderful amazing excited love smile laugh great awesome "best day" proud
sad         sad unfortunately lost miss lonely cry tears goodbye gone nobody empty sorry heart quiet alone
angry       angry furious damn stupid idiot hate "never mind" "how dare" "shut up" annoying "ugh you" "stop it"
surprised   wait really "no way" "oh my" whoa wow surprise "can't believe" actually suddenly "out of nowhere"
fearful     scared afraid terrified worried dark creepy "please no" "something is" "gets closer" nervous "afraid of"
disgusted   ugh gross disgusting revolting ew yuck "take it away" "absolutely not" filthy
soft        shh whisper please gently sleep "good night" "close your eyes" "stay right here" softly hush "it's okay"
+ micro-emotions (aliases): excited shocked nervous sleepy comfort teasing disappointed grumpy
```

Scoring modifiers: `!` → surprise, ALL-CAPS → angry, `...` → soft/sad, short
declarative `.` → soft. Negation window (`not/never/no/...`) flips `happy` → `sad`.

### 2.4 Alias + fallback resolution (`ref_for`)

```
1. ALIAS_BY_VOICE[voice][emotion]   e.g. qiqi: angry → disgusted
2. ALIAS[emotion]                   micro-emotions ride a base clip
3. FALLBACK[emotion] nearest-neighbour chain, e.g. angry → disgusted → fearful → surprised
4. else None  →  default reference clip
```

`ALIAS_BY_VOICE["qiqi"]["angry"] = "disgusted"` exists because qiqi's dataset has
zero angry slices; this is the mapping that made the bug loud.

---

## 3. The bug: `ugh` matched inside `though`

### 3.1 Symptom

A calm, caring reply came out sounding like garbage, while the same words played
back fine when requested directly.

### 3.2 Root cause

The cue matcher was a **substring** search:

```python
i = low.find(c)        # "ugh" matches inside "th-ough"
```

`detect()` returned **`disgusted`** for:

> "I'm feeling steady right now—vitality 89 is up, **though** part of me is resting
> in Jaipur (Pankaj) and our surroundings are calm. What would you like to talk about?"

Because `ALIAS_BY_VOICE["qiqi"]["angry"] == "disgusted"`, the synthesis cloned this
reference clip:

```
qiqi_train_VO_Qiqi_Fallen_01.wav   "Don't want to be sealed back up."
```

Wrong prosody + wrong timbre for the content = "feels like trash". It looked random
because it only fires when a word **contains** a cue.

### 3.3 Proof and fix

```
before:  14.32 s, peak 0.969, rms 0.139   (disgusted ref)
after:   11.75 s, peak 0.500, rms 0.102   (her normal qiqi ref)
```

The matcher now requires **whole-word** boundaries via cached compiled regex:

```python
_CUE_CACHE[cue] = re.compile(r"(?<![a-z])" + re.escape(cue) + r"(?![a-z])")
```

Non-letters on either side, so multi-word cues (`"ugh you"`, `"never mind"`) still
match as phrases. Verified cases:

| text | before | after |
|---|---|---|
| the reported line (…resting… though …) | `disgusted` | **unrouted → base ref** |
| `ugh, that's gross` | disgusted | disgusted |
| `ugh` | disgusted | disgusted |
| `I'm furious about this garbage, you idiot` | angry | angry |
| `I thought you might be through with me` | sad/fearful false-hits | **unrouted** |
| `[happy] I did it!` | happy | happy |

Committed as `716b42b`; regression in `engines/voice/tests/test_tts_emotion_router.py`
(engine suite now 44 passed / 24 skipped).

---

## 4. How to fix / harden — ordered

1. **Word-boundary matching** — done in `716b42b`. This was the specific fix.
2. **Guard short, ambiguous cues.** `"ugh"`, `"ew"`, `"hmph"`, `"tch"`, `"wait"`,
   `"really"`, `"again"`, `"heart"`, `"quiet"`, `"love"`, `"dark"` all remain
   substring-risky in *multi-word* forms and can still misfire. Either trim the
   lexicon to high-precision cues or require the cue score to clear a threshold
   before any ref swap.
3. **Always hit a base clip when unrouted.** The `detect()` → `None` path should be
   the *default*, not the exception; today `auto_emotion` defaults to `True`.
4. **Add an audible regression harness.** Re-run `detect()` over the recent
   conversation log and flag any line whose routed emotion disagrees with a
   one-shot LLM label — cheap and catches new false positives automatically.

## 5. Known issues not fixed here

- **GSV-Lite native core dump** (`double free or corruption (out)`, `status=6/ABRT`)
  during inference. Recovery is automatic (~16 s) with cooldown + replay, but the
  crash itself is not root-caused.
- **`engines/tts/__init__.py` fails to import** (`KokoroBaseAdapter` missing), which
  breaks pytest collection for the entire `engines/tts` directory — TTS tests must
  live in `engines/voice/tests/`.
- **No larger local model** on disk; a 4B Q4 does not safely fit alongside a
  resident ASR and TTS voice on this 6 GB card.

## 6. Key files

- LLM server unit / tuning: `services/starlight-llm.service`, `config/llm_ctx.env`
- VRAM governor: `engines/voice/vram_budget.py`
- LLM client + prompts + few-shot: `engines/voice/voice_loop.py` (`PERSONA_PROMPTS`,
  `PERSONA_FEWSHOT`, `llm_stream`), `engines/voice/realtime_voice.py`
- Emotion router: `engines/tts/emotion_router.py`
- TTS server wiring: `engines/tts/server.py` (`_resolve_emotion`, `_generate_audio`,
  `ref_for`, `PROSODY`)
- Ref library: `~/moonlight_voices/library/emotion_refs.json`
- Quality probe: `tools/llm_quality_probe.py`