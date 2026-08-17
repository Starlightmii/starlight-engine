#!/usr/bin/env python3
"""Quick live mic test: capture 5 seconds, print per-chunk RMS."""
import numpy as np
import sounddevice as sd
import time

print("Opening default input at native rate...")
info = sd.query_devices(kind="input")
native_rate = int(info["default_samplerate"])
print(f"Default: '{info['name']}' rate={native_rate} ch={info['max_input_channels']}")

chunk = int(native_rate * 0.08)  # 80ms
stream = sd.InputStream(
    device=None,
    samplerate=native_rate,
    channels=1,
    dtype="float32",
    blocksize=chunk,
)
stream.start()
print(f"Streaming {chunk} samples/chunk at {native_rate}Hz. Speak now!")

start = time.time()
max_rms = 0.0
chunks_read = 0
while time.time() - start < 5.0:
    data, overflowed = stream.read(chunk)
    if data.ndim > 1:
        data = data[:, 0]
    rms = float(np.sqrt(np.mean(data ** 2)))
    peak = float(np.max(np.abs(data)))
    if rms > max_rms:
        max_rms = rms
    chunks_read += 1
    bar = "#" * int(rms * 200)
    print(f"  rms={rms:.4f} peak={peak:.4f} {bar}")

stream.stop()
stream.close()
print(f"\nDone: {chunks_read} chunks, max_rms={max_rms:.4f}")
if max_rms < 0.001:
    print("⚠️  NO AUDIO detected — check mic mute/volume in pavucontrol")
else:
    print("✅ Audio detected — mic works!")
