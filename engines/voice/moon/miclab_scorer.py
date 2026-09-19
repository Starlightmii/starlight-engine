#!/usr/bin/env python3
"""Mic Lab scorer — score one 16k mono wav through the live gate + wake models.

Runs under the moonlight-v2 venv (has onnxruntime + the engine's deps).
Prints ONE JSON line: {gate_max, moonlight_best, zero_two_best, duration_s, rms}
No engine imports of state — mirrors mic_capture/vad_gate/wakeword classes only.
"""
import json
import os
import sys
import wave

os.environ.setdefault("PYTHONPATH", "")
sys.path.insert(0, "/home/starlight/Projects/starlight")

MODEL_DIR = os.path.expanduser(
    "~/.hermes/moonlight-voice/data/wakeword_models")


def read_wav(path):
    w = wave.open(path)
    n = w.getnframes()
    rate = w.getframerate()
    import numpy as np
    x = np.frombuffer(w.readframes(n), dtype=np.int16)
    w.close()
    return x, rate


def main():
    import numpy as np
    from engines.voice.vad_gate_firered import VADGateFireRed
    from engines.voice.wakeword import WakeWordDetector

    path = sys.argv[1]
    x, rate = read_wav(path)
    if rate != 16000:
        try:
            import scipy.signal
            x = scipy.signal.resample_poly(x, 16000, rate).astype(np.int16)
        except ImportError:
            # nearest-sample decimation fallback (16k←48k = exact /3)
            step = max(1, round(rate / 16000))
            x = x[::step]
    dur = len(x) / 16000.0
    rms = float(np.sqrt(np.mean(x.astype(np.float64) ** 2)) / 32768.0)

    g = VADGateFireRed()
    gate_max = 0.0
    f = x.astype(np.float32) / 32768.0
    for i in range(0, len(f) - 1280, 1280):
        r = g.process_chunk(np.ascontiguousarray(f[i:i + 1280]))
        gate_max = max(gate_max, r["prob"])

    det = WakeWordDetector(
        threshold={"moonlight": 0.22, "zero_two": 0.08},
        models_dir=MODEL_DIR)
    det.load_models()
    m = z = 0.0
    for s in range(0, len(x) - 32000, 8000):
        sc = det._predict_window(x[s:s + 32000])
        m = max(m, sc.get("moonlight", 0.0))
        z = max(z, sc.get("zero_two", 0.0))

    print(json.dumps({
        "gate_max": round(gate_max, 4),
        "moonlight_best": round(m, 4),
        "zero_two_best": round(z, 4),
        "duration_s": round(dur, 2),
        "rms": round(rms, 4),
    }))


if __name__ == "__main__":
    main()
