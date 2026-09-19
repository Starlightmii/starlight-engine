# FireRedVAD Stream-VAD Model (vendored)

## Model
- **Upstream:** [FireRedTeam/FireRedVAD](https://github.com/FireRedTeam/FireRedVAD) (Apache-2.0)
- **Model:** Stream-VAD (DFSMN-based streaming VAD)
- **Size:** ~2.2 MB (567,937 params, float32)
- **Architecture:** DFSMN (purely feedforward, no recurrence, no state tensor)
- **Frame size:** 10 ms (160 samples @ 16 kHz)
- **Benchmark performance (FLEURS-VAD-102):**
  - F1: 97.57%
  - False Alarm Rate: 2.69%
  - AUC-ROC: 99.60%
  - Miss Rate: 3.62%

## Installation

### Option A — omnivad (recommended, bundled)
```bash
pip install omnivad
```
Bundles NCNN runtime + FireRedVAD Stream-VAD model in the wheel.
Zero additional dependencies beyond `numpy` and `soundfile`.
No PyTorch required.

### Option B — fireredvad (PyTorch/ONNX)
```bash
pip install fireredvad
huggingface-cli download FireRedTeam/FireRedVAD --local-dir ./pretrained_models/FireRedVAD
```
Requires PyTorch (`pip install fireredvad[gpu]` or `fireredvad[cpu]`).

### Option C — direct download (for custom path)
```bash
pip install -U "huggingface_hub[cli]"
hf download FireRedTeam/FireRedVAD --local-dir engines/voice/vendor/fireredvad_stream
# Stream-VAD model is in pretrained_models/FireRedVAD/Stream-VAD/
```

## Integration
- **Gate wrapper:** `vad_gate_firered.py` (`VADGateFireRed` class)
- **Telemetry:** `vad_metrics.py` (`VADTelemetry` collector)
- **Drop-in swap:** Replace `VADGate()` with `VADGateFireRed()` in `main.py:167`

### Swap procedure (main.py)

**Step 1 — Change the import (line 32):**
```python
# Before:
from vad_gate import VADGate
# After:
from vad_gate_firered import VADGateFireRed
```

**Step 2 — Change the constructor (line 167):**
```python
# Before:
self.vad_gate = VADGate()
# After:
self.vad_gate = VADGateFireRed()
```

**Step 3 — Install the backend (before restart):**
```bash
/opt/starlight-venvs/moonlight-v2/bin/pip install omnivad
```

**Step 4 — Capture baseline first:** Run the current Silero gate for 60s of
room noise + 60s of speech, record `/debug/wake` stats. Then swap and compare
false-alarm proxy and skip-ratio.

## I/O Contract (vs Silero v6)
| Property | Silero v6 ONNX | FireRedVAD Stream-VAD |
|---|---|---|
| Frame size | 512 samples (32 ms) | 160 samples (10 ms) |
| State | LSTM state tensor (2,1,128) carried between calls | None (stateless / DFSMN internal) |
| Runtime | onnxruntime (CPU) | NCNN (omnivad) / PyTorch (fireredvad) |
| Smoothing | External hysteresis in VADGate | Built-in postprocessor (smooth_window_size) |

## Threshold Calibration (PENDING)
Silero thresholds (`speech_on=0.52`, `speech_off=0.20`) were calibrated on
Silero's probability distribution in 18k RMS noise. FireRedVAD's default
`speech_threshold=0.40` needs room-specific tuning. Recommended approach:

1. Capture 60s of room noise (no speech) → measure prob p99
2. Capture 60s of owner speaking → measure prob p01  
3. Set threshold between the two

See `vad_metrics.py` `summary()["silence_prob"]` / `["speech_prob"]` for live
percentile data.
