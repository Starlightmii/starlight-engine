# GSV-TTS-Lite upstream update (0.4.7 → 0.4.8) — 2026-12-25

## Upstream
- Repository: `https://github.com/chinokikiss/GSV-TTS-Lite`
- Local checkout: `/home/starlight/Projects/GSV-TTS-Lite` (used at runtime by
  `engines/tts/lite_server.py` via `LITE_CHECKOUT`)
- Fetched `origin/main`: `6c04939` → `add8182` (v0.4.8, merge of PR #42)
- No commits/pushes to the Starlight repo; checkout merge preserved untracked
  owner files (`GSV-TTS-LITE-MIGRATION.md`, `tts_cli.py`) and stashed the old
  dtype-backend patch before fast-forwarding.

## Upstream changes absorbed
- Security hardening (`weights_only=True` checkpoint loading with allowlisted
  `utils.HParams`, `_paths.contained_file`, new `API/secure_download.py`,
  `API/path_safety.py`, ~2400 lines of security tests).
- `pysbd` → `yasbd-lib>=1.1.0,<2.0` (`TextProcessor.py`).
- Perf: skip unused CN-RoBERTa layers, `index_select` phone features,
  `torch.compile` post-attention option (`use_torch_compile`, default False),
  no full `gc.collect()` on inference exit plus explicit `TTS.free_memory()`.
- Refactor: `batched_inference.py`, explicit `y.size(1)` token slicing in
  `infer_stream` (our old gsv-patch #1 is now upstream), subtitles Viterbi
  only when requested, `SoVITS/models.py` mask fix.

## Starlight patches preserved / re-applied
- `Config.backend_for_dtype` + lazy `_backend_for(q)` in both
  `t2s_model.py` and `t2s_model_flash_attn.py` (fp32 SDPA crash fix).
- `GSV_DISABLE_CUDA_GRAPH=1` switch in both T2S models + SoVITS `models.py`.
- `TTS.py`: `(1, 2048)` gpt_cache bucket, terminal-punctuation helper for
  streamed segments, `overlap_samples` scaled by `speed`.
- Obsolete after upstream refactor (not re-applied): stream `y_len` slicing
  and KV-cap warning anchors — upstream now slices with `y.size(1)` and uses
  `batched_inference`. `docs/benchmarks/tts-ab-2026-10-11/patch_gsv_lite.py`
  is now stale for 0.4.8 (its required stream-chunk anchors no longer match).

## Venv
- Installed `yasbd-lib==1.1.1` (+ `retrie==0.3.1`) via `uv` into
  `/opt/starlight-venvs/gsv-tts-lite-env` (cache redirected to
  `/tmp/opencode/uv-cache` because `~/.cache/uv` is unwritable).
- Reinstalled editable-equivalent site-packages copy from the patched checkout:
  `gsv-tts-lite` metadata now `0.4.8` and carries the same Starlight patches,
  so the fallback package matches the checkout.

## Verification (isolated, live `:9880` untouched)
- Import from checkout and from venv: OK; `yasbd` segmenter works.
- Isolated server run on `:19881` (`LITE_TTS_PORT=19881 LITE_TTS_HALF=1`):
  ready + warmup canary OK, `/synthesize` HTTP 200, 11.76 s total including
  model load, WAV 32 kHz mono PCM16, 10.85 s, peak 0.934, RMS 0.1024.
- Granite ASR transcript: "Hello world." (consistent with GSV-Lite's known
  trailing-silence behavior on this sentence, not an update regression).
- Live `:9880` remained active throughout; GPU stayed at 889 MiB used after
  the isolated test exited.

## Limitations
- No restart of the live `:9880` service was performed; the running process
  still holds the old 0.4.7 code until it is restarted. Restart it to pick up
  0.4.8 (`systemctl --user restart gsv-lite-tts.service`).
- Upstream's new security API modules require its optional API dependencies;
  our server uses only `gsv_tts.TTS`, which was verified.
