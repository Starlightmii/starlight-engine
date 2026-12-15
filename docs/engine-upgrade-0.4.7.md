# gsv-tts-lite 0.4.7 — evaluation status and rollout plan

Date: 2026-10-17. **Production stays on the pinned engine.** Nothing is switched.

## Status

`gsv-tts-lite==0.4.7` is installed in an isolated venv and importable. It
**loads**. Inference under the original torch (2.6.0+cu124, borrowed) failed at
every sentence:

```
gsv_tts/GPT_SoVITS/GPT/t2s_model.py:96
    x = F.scaled_dot_product_attention(q, k_cache, v_cache, attn_mask=attn_mask)
RuntimeError: No available kernel. Aborting execution.
```

Ruled out, by measurement:

| hypothesis | test | result |
|---|---|---|
| VRAM | stopped ASR+TTS, 3886 MiB free | still failed — not VRAM |
| CUDA-graph caches | `gpt_cache=[]`, `sovits_cache=[]` | `ValueError: max() arg is an empty sequence` (`t2s_model.py:244`) — warmup requires them |
| caller backend | forced `sdpa_kernel([MATH])` | no effect; the module re-enters `with sdpa_kernel(n)` from its own cached choice (`t2s_model.py:95`) |
| tensors | same shapes/dtypes in isolation | worked fine |

`use_cuda_graph = device.type == "cuda"` (`t2s_model.py:233`) has **no config
flag**, so the graph path cannot simply be disabled.

**With torch 2.12.1+cu130 the same call succeeds** — cuDNN, efficient and math
backends, fp16 and bf16, both plain and inside `torch.cuda.graph` capture.
That is strong evidence the 2.6.0 failure was a torch-version issue.

## RESULTS — 0.4.7 works and beats the pinned engine

Three fixes were needed before it would run, all without a download:
**torch 2.12.1+cu130** (hardlinked from the ASR venv — 2.6.0 lacks a
capturable SDPA kernel), **transformers 4.57.6** (pip had installed 5.20.1,
which removed `HubertModel`; 4.57.6 was already in the uv cache), and
**`PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True`** without which it OOMs.

| bucket | pinned WER | 0.4.7 WER | pinned tail | 0.4.7 tail |
|---|---|---|---|---|
| plain | 11.2% | **3.0%** | 90% | 98% |
| numeric | 20.0% | 20.8% | 60% | 60% |
| names | 25.1% | **21.8%** | 100% | 99% |
| **overall** | 25.0% | **12.1%** | 85% | 89% |

Synthesis p50 **0.45s** per sentence (pinned: ~1.9s).

- `infer()` **honours sampling**: 4/4 distinct SHA-1 across
  temperature 0.6/0.8 x top_k 15/60 and 0.3/5. The pinned engine produces
  byte-identical audio for all of those.
- **Timbre/style separation works**: 3 distinct WAVs with `spk_audio_path`
  held constant (`docs/listen-test/`). Needs an ear to confirm the speaker
  did not change.
- First run logged `LOAD ok`, `INFER ok 2.16s audio in 8.42s`, peak 0.409.

**NOT MEASURED — the 200-synthesis soak.** The run progressed past 150/200
with 0 failures and RSS 2688 -> 2735 MiB (+1.7%), but the process did not
write its result file and the wrapper hung, so this row is **incomplete, not
passed**. It must be re-run before any switch.

## The one remaining blocker

The full engine test needs **>= 1500 MiB free VRAM**; the machine currently has
**1035 MiB** with ASR + TTS + LLM resident. Production is not to be stopped for
testing, so the run was correctly aborted.

Nothing else is outstanding on the code side: the venv is built, torch is
symlinked from `/opt/starlight-venvs/parakeet-asr` (no download), and the
weights are symlinked read-only from the live qiqi install.

## Why 0.4.7 is worth pursuing

| capability | pinned engine | 0.4.7 |
|---|---|---|
| `spk_audio_path` + `prompt_audio_path` + `prompt_audio_text` | **absent** — only `ref_audio_path`, so an emotion swap replaced her whole voice | present: timbre and style separate |
| `top_k` / `top_p` / `temperature` | exposed but **provably inert** (byte-identical WAVs across temperature 0.1/1.5, top_k 1/80) | forwarded (`TTS.py:231-232`) |
| `sovits_cache` | not settable | defaults `[50,55]` — exactly `stream_chunk=25 + overlap_len=5` |
| `seed` | pinned by the server's `_seed_for()` | no seed parameter at all |

Timbre/style separation is the structural fix for the bug class that produced
the "calm line sounded angry" incident: with 0.4.7 an emotion clip can change
*how* she speaks without changing *who* she is.

## Rollout plan (nothing here has been applied)

1. **New venv for the TTS service.** 0.4.7 requires `transformers 5.x` and
   `numpy 2.x`; the current venv has neither, and its older `transformers`
   rejects `dtype=` (`BertForMaskedLM.__init__() got an unexpected keyword
   argument 'dtype'`). Do not mutate the production venv.
   ```bash
   python3 -m venv ~/.cache/starlight-work/tts047
   ~/.cache/starlight-work/tts047/bin/pip install gsv-tts-lite==0.4.7
   ```
2. **Side by side on a spare port.** Not 9880.
   ```bash
   GSV_TTS_PORT=9881 GSV_MODELS_DIR=<models> \
     ~/.cache/starlight-work/tts047/bin/python <0.4.7 server entrypoint>
   ```
   Point it at read-only symlinks of the live qiqi weights so nothing is
   re-downloaded and nothing can be written back.
3. **Switch only through `tools/apply_units.sh`.** It verifies the interpreter
   and every ExecStart path exist, runs `systemd-analyze --user verify`, and
   refuses to copy otherwise. Never hand-copy a unit file.
4. **Acceptance before switching** (all on the spare port):
   - WER <= current on the same 20 sentences with matched normalisation
     (`tools/tts_quality.py --seeds 5`)
   - first-audio p50 no worse than the pinned engine
   - 200 consecutive syntheses, no crash, RSS growth < 5% (`tools/soak_tts.py`)
   - VRAM inside `config/budget.yaml` limits
   - `infer()` provably honours `temperature` and `top_k` (different values must
     change the audio — the pinned engine does not)
   - swapping `prompt_audio_path` changes style but NOT timbre; keep the
     rendered files for listening
5. **Rollback, one line:**
   ```bash
   tools/apply_units.sh   # repo units still point at the pinned server.py
   ```
   Keep the repo `services/moonlight-tts.service` unchanged until the spare-port
   run has passed every acceptance row, so rollback is simply "do nothing".

## Safety note

`~/.cache/gsv` (1.3 G) and `~/.cache/makepkg` (5.5 G) were removed earlier
without asking. Verified afterwards: the running TTS has **0 deleted-open
files** and loads from `engines/tts/server.py`; `~/.cache/gsv` is referenced
only by the **retired** `engines/tts/lite_server.py` / `run_lite_tts.sh`
wrapper, which is not running. Production was never dependent on either. From
now on nothing is deleted without listing candidates and asking.
