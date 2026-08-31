# Vendored Silero VAD v6.2.1 (ONNX)

- Source: `silero-vad` pip package 6.2.1, bundled `data/silero_vad.onnx`
  (upstream: github.com/snakers4/silero-vad, MIT license, weights MIT)
- Copied 2026-09-01 from
  /opt/starlight-venvs/moonlight-v2/lib/python3.11/site-packages/silero_vad/data/silero_vad.onnx
- sha256: see `sha256sum vendor/silero_v6.onnx`
- Purpose: boot-network-independent VAD for the wake path (vad_gate.py).
  Runtime = onnxruntime CPU only, no torch needed.
- I/O contract: inputs [input(1,512) f32, state(2,1,128) f32, sr int64],
  outputs [speech prob, new state].
