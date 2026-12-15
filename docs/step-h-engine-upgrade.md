# Step D / H — gsv-tts-lite 0.4.7

Date: 2026-10-17. **Installed and inspected. NOT switched to production.**

## Install: complete

```
/tmp/opencode/gsv047venv          # separate venv, python3.11
Successfully installed ... gsv-tts-lite-0.4.7 ... transformers-5.20.1 numpy-2.4.6
```

The module is `gsv_tts`, not `gsv_tts_lite`.

## The API answers step C's open question

`gsv_tts.TTS.infer` (0.4.7):

```python
def infer(
    self,
    spk_audio_path: str | dict,      # timbre, ALWAYS the voice's own clip
    prompt_audio_path: str,          # style only
    prompt_audio_text: str,
    text: str,
    text_language="auto", prompt_language="auto",
    return_subtitles=False,
    top_k: int = 15, top_p: float = 1.0, temperature: float = 1.0,
    repetition_penalty: float = 1.35, noise_scale: float = 0.5,
    speed: float = 1.0, gpt_model=None, sovits_model=None,
)
```

`infer_stream` adds `is_cut_text`, `cut_minlen`, `cut_mute`,
`cut_mute_scale_map`, `stream_mode`, `stream_chunk=25`, `overlap_len=5`,
`boost_first_chunk`.

| capability | pinned engine | 0.4.7 |
|---|---|---|
| `temperature` / `top_k` / `top_p` | exposed but **provably inert** (byte-identical WAV across temperature 0.1/1.5, top_k 1/80) | **forwarded** (`TTS.py:231-232`) |
| `seed` | pinned by the server's `_seed_for()` | **no seed parameter at all** |
| **timbre/style separation** | impossible — only `ref_audio_path` | **`spk_audio_path` + `prompt_audio_path` + `prompt_audio_text`** |
| stream chunking | `first_chunk_tokens`, `overlap_length` | `stream_chunk=25`, `overlap_len=5` |

**This is the unlock.** 0.4.7 separates timbre from style: `spk_audio_path`
always points at the voice's canonical clip, `prompt_audio_path`/`_text` at the
emotion clip. That is exactly the design step 5(d) wanted and the pinned engine
cannot express — and it is the structural fix for the bug class where an emotion
swap replaced her voice entirely (`ugh` inside `though` -> the disgusted clip).

## Why it cannot run here (measured, not assumed)

Traced the exact failure:

```
gsv_tts/GPT_SoVITS/GPT/t2s_model.py:96
    x = F.scaled_dot_product_attention(q, k_cache, v_cache, attn_mask=attn_mask)
RuntimeError: No available kernel. Aborting execution.
```

Attempts, all measured:

| attempt | result |
|---|---|
| torch 2.6.0+cu124 borrowed from the TTS venv | `No available kernel` on every sentence |
| `gpt_cache=[]`, `sovits_cache=[]` (skip CUDA graphs) | `ValueError: max() arg is an empty sequence` - warmup requires the caches |
| forcing `sdpa_kernel([SDPBackend.MATH])` | same error - the module re-enters `with sdpa_kernel(n)` from its own cached choice (`t2s_model.py:95`), overriding the caller |
| patching `Config.n` and `t2s_model.n` to MATH before `TTS()` | same `No available kernel` |
| the same shapes/dtypes in isolation, MATH, outside the engine | **works** (fp16 and bf16, L=1 and L=512) |
| VRAM was **not** the cause: with ASR+TTS stopped there were 3886 MiB free and it still failed |

Narrowed further: identical shapes and dtypes run fine under MATH outside the engine, so
the tensors are valid. The failure is specific to the **CUDA graph capture context** that
`initialize_runtime` wraps the warmup in - and that path is not optional:

```python
# t2s_model.py:233
use_cuda_graph = device.type == "cuda"      # no config flag to turn it off
```

and empty `gpt_cache`/`sovits_cache` is not a way out either, because warmup then dies on
`ValueError: max() arg is an empty sequence` (`t2s_model.py:244`).

So: VRAM ruled out, backend ruled out, tensors ruled out. What remains is that torch
2.6.0+cu124 has no *capturable* SDPA kernel for these shapes during graph capture, which
is exactly the one hypothesis a newer torch would test - at ~1.1 GB of CUDA wheels
(torch 2.14.1 + nvidia-cudnn-cu13 553 MB) on a link doing 100-800 kB/s. Forcing CPU
would avoid it but is pointless for a realtime voice path.

## Why not switched

The switch requires four measured criteria (WER lower, speed no worse, 200
consecutive syntheses crash-free, VRAM within budget). **None were measured:**

- the venv has no `torch` — it is not a dependency of 0.4.7, and this link runs
  at ~100 kB/s, so an ~800 MB torch download is not viable;
- without torch the engine cannot load voice weights, so no audio was produced;
- therefore no comparison exists.

Switching an unmeasured engine into the live voice path is exactly how the
earlier outage happened (a unit pointing at a wrapper under the wrong venv).

## To finish it

```bash
/tmp/opencode/gsv047venv/bin/pip install torch     # via a fast mirror
# then, in that venv:
python3 tools/tts_quality.py --seeds 5     # same 20 sentences, matched-normalisation WER
python3 tools/soak_tts.py --n 200          # crash-free + RSS check
nvidia-smi --query-compute-apps=used_memory
```

Switch only if WER drops, speed holds, 200 syntheses are clean and VRAM fits;
then re-run `starlight selftest`.

## Second risk worth noting

0.4.7 pulls `transformers 5.20.1` and `numpy 2.4.6`. The current TTS venv has
an older `transformers` that rejects `dtype=` (`BertForMaskedLM.__init__() got
an unexpected keyword argument 'dtype'` — the failure that made the wrapper
deployment look alive while no voice would ever load). Moving to 0.4.7 also
means a transformers major-version bump.
