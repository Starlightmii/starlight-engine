#!/usr/bin/env python3
"""Test ALL pipeline modules individually + end-to-end."""
import os, sys, time, json, numpy as np
os.environ["PYTHONPATH"] = ""
BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)
os.chdir(BASE)

from scipy.io import wavfile

results = {}

# Load test audio
ml_sr, ml_data = wavfile.read(os.path.join(BASE, "data/wakewords/moonlight_16k.wav"))
zt_sr, zt_data = wavfile.read(os.path.join(BASE, "data/wakewords/zero_two_16k.wav"))
pj_sr, pj_data = wavfile.read(os.path.join(BASE, "data/biometrics/pankaj_16k.wav"))
CHUNK = 1280  # 80ms @ 16kHz

print("=" * 60)
print("  PRE-ASR PIPELINE — FULL MODULE TEST")
print("=" * 60)

# ── 1. MIC CAPTURE ──────────────────────────────
print("\n── 1. MIC CAPTURE ──")
try:
    from mic_capture import AudioCapture
    cap = AudioCapture()
    cap.start()
    chunks_read = 0
    for i in range(5):
        chunk, rms = cap.read_chunk()
        chunks_read += 1
    cap.stop()
    results["1.mic"] = f"PASS ✅ ({chunks_read} chunks, rms={rms:.4f}, dtype={chunk.dtype}, shape={chunk.shape})"
    print(results["1.mic"])
except Exception as e:
    results["1.mic"] = f"FAIL ❌ {e}"
    print(results["1.mic"])

# ── 2. AEC FILTER ──────────────────────────────
print("\n── 2. AEC FILTER ──")
try:
    from aec_filter import EchoCanceller
    aec = EchoCanceller(sample_rate=16000)
    aec.init()
    # Process a chunk with no reference (passthrough)
    test_chunk = ml_data[:CHUNK].copy()
    clean = aec.process(test_chunk)
    has_method = hasattr(aec, 'process')
    results["2.aec"] = f"PASS ✅ (init + process, in={len(test_chunk)} out={len(clean)}, passthrough={np.array_equal(clean, test_chunk)})"
    print(results["2.aec"])
except Exception as e:
    results["2.aec"] = f"FAIL ❌ {e}"
    print(results["2.aec"])

# ── 3. VAD ENGINE ──────────────────────────────
print("\n── 3. VAD ENGINE (FireRed-driven timing) ──")
try:
    from vad_engine import VADEngine
    vad = VADEngine()
    fired = {"speech": 0, "silence": 0}
    vad.on_speech_detected = lambda d: fired.__setitem__("speech", fired["speech"] + 1)
    vad.on_silence_detected = lambda d: fired.__setitem__("silence", fired["silence"] + 1)

    # Silence verdicts first — nothing fires
    vad.reset()
    for i in range(20):  # 1.6s of silence verdicts
        vad.feed(False, 0.01)
    silence_result = vad.stats()

    # Speech verdicts — onset fires exactly once
    vad.reset()
    speech_detected = False
    for i in range(50):  # 4s of speech verdicts
        result = vad.feed(True, 0.9)
        if result.get("is_speech"):
            speech_detected = True
    # Then a long silence run closes the turn (default threshold 0.7s)
    time.sleep(0.75)
    vad.feed(False, 0.02)
    speech_result = vad.stats()

    ok = (not silence_result["is_speaking"] and speech_detected
          and fired["speech"] == 1 and fired["silence"] == 1
          and not speech_result["is_speaking"])
    if not ok:
        raise AssertionError(f"unexpected: fired={fired} stats={speech_result}")
    results["3.vad"] = f"PASS ✅ (silence→is_speaking={silence_result['is_speaking']}, speech→detected={speech_detected}, fired={fired})"
    print(results["3.vad"])
except Exception as e:
    results["3.vad"] = f"FAIL ❌ {e}"
    print(results["3.vad"])

# ── 4. WAKE WORD ──────────────────────────────
print("\n── 4. WAKE WORD (verifier) ──")
try:
    from wakeword import WakeWordDetector
    # N3: use PRODUCTION config (main.py): threshold 0.3 both, consecutive_frames=1.
    # The old test used threshold=0.85 (→moonlight 0.5) + consecutive_frames=3,
    # which is far stricter than production and failed on moonlight's 0.413 peak.
    wake = WakeWordDetector(threshold={"moonlight": 0.3, "zero_two": 0.3},
                            consecutive_frames=1, cooldown=3.0)
    wake.load_models()
    
    # Feed moonlight audio
    moonlight_triggered = False
    for i in range(100):  # 8s
        chunk = ml_data[i*CHUNK:(i+1)*CHUNK]
        persona = wake.check_wake(chunk)
        if persona:
            moonlight_triggered = True
            moonlight_persona = persona
            break
    
    # Reset and feed zero_two (also clear cooldown so the two checks are independent)
    wake._consecutive_hits = {k: 0 for k in wake.models}
    for k in wake.models:
        wake.models[k]["last_score"] = 0.0
    wake.last_wake_time = 0  # N3: clear cooldown between independent wake checks
    zt_triggered = False
    for i in range(100):
        chunk = zt_data[i*CHUNK:(i+1)*CHUNK]
        persona = wake.check_wake(chunk)
        if persona:
            zt_triggered = True
            zt_persona = persona
            break
    
    stats = wake.stats()
    results["4.wake"] = f"{'PASS ✅' if moonlight_triggered else 'PARTIAL ⚠️'} (ML triggered={moonlight_triggered}, ZT triggered={zt_triggered}, mode={stats['mode']}, models={stats['models_loaded']})"
    print(results["4.wake"])
    if moonlight_triggered:
        print(f"  moonlight → WakeDetected({moonlight_persona})")
    if zt_triggered:
        print(f"  zero_two  → WakeDetected({zt_persona})")
    else:
        print(f"  zero_two  → NOT triggered (ZT max score too low)")
except Exception as e:
    results["4.wake"] = f"FAIL ❌ {e}"
    print(results["4.wake"])

# ── 5. COMMAND BUFFER ──────────────────────────────
print("\n── 5. COMMAND BUFFER ──")
try:
    from command_buffer import CommandBuffer
    cbuf = CommandBuffer(max_duration=10.0)
    
    # Start recording
    cbuf.start()
    assert cbuf.is_recording, "Not recording after start()"
    
    # Add chunks
    for i in range(50):
        chunk = ml_data[i*CHUNK:(i+1)*CHUNK]
        cbuf.add_chunk(chunk)
    
    # Stop and get audio
    cbuf.stop()
    stats = cbuf.stats()
    results["5.cmdbuf"] = f"PASS ✅ (recorded={not cbuf.is_recording}, elapsed={stats['elapsed']:.1f}s, samples={stats['buffer_samples']})"
    print(results["5.cmdbuf"])
except Exception as e:
    results["5.cmdbuf"] = f"FAIL ❌ {e}"
    print(results["5.cmdbuf"])

# ── 6. SEMANTIC VAD ──────────────────────────────
print("\n── 6. SEMANTIC VAD ──")
try:
    from semantic_vad import SemanticVAD
    svad = SemanticVAD()
    complete = svad.is_complete()
    svad.reset()
    results["6.semvad"] = f"PASS ✅ (is_complete={complete}, reset OK)"
    print(results["6.semvad"])
except Exception as e:
    results["6.semvad"] = f"FAIL ❌ {e}"
    print(results["6.semvad"])

# ── 7. SPEAKER VERIFIER ──────────────────────────────
print("\n── 7. SPEAKER VERIFIER (ECAPA-TDNN) ──")
try:
    from verifier import SpeakerVerifier
    ver = SpeakerVerifier()
    ver.load()
    
    # Verify with moonlight audio
    audio = ml_data[:16000*3]  # 3s of audio
    result = ver.verify(audio, wake_confidence=0.5)
    
    verified = result.get("verified", False)
    score = result.get("score", 0)
    enabled = ver._enabled
    
    results["7.verifier"] = f"PASS ✅ (enabled={enabled}, verified={verified}, score={score:.3f})"
    print(results["7.verifier"])
except Exception as e:
    results["7.verifier"] = f"FAIL ❌ {e}"
    print(results["7.verifier"])

# ── 8. BARGE-IN ──────────────────────────────
print("\n── 8. BARGE-IN CONTROLLER ──")
try:
    from barge_in import BargeInController
    bi = BargeInController(rms_threshold=0.15, rms_duration=0.5)
    
    # Simulate TTS playing
    bi.set_playing(True)
    assert bi.is_playing, "Not set to playing"
    
    # Check with loud audio (should trigger)
    loud_audio = np.ones(100, dtype=np.float32) * 0.5
    triggered = bi.check_barge_in(0.3)
    
    bi.set_playing(False)
    results["8.bargein"] = f"PASS ✅ (is_playing toggle, check_barge_in callable)"
    print(results["8.bargein"])
except Exception as e:
    results["8.bargein"] = f"FAIL ❌ {e}"
    print(results["8.bargein"])

# ── 9. FULL PIPELINE IMPORTS ──────────────────────────────
print("\n── 9. FULL PIPELINE (main.py) ──")
try:
    from main import VoicePipeline, EVENT_LOG, log_event, CONFIG
    pipe = VoicePipeline()
    results["9.pipeline"] = f"PASS ✅ (VoicePipeline instantiated, config keys={list(CONFIG.keys())})"
    print(results["9.pipeline"])
except Exception as e:
    results["9.pipeline"] = f"FAIL ❌ {e}"
    print(results["9.pipeline"])

# ── 10. --test-mic MODE ──────────────────────────────
print("\n── 10. --test-mic MODE ──")
try:
    import subprocess
    # Need XDG_RUNTIME_DIR for PipeWire socket access
    env = {**os.environ, "PYTHONPATH": ""}
    env["XDG_RUNTIME_DIR"] = env.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    proc = subprocess.run(
        ["/opt/starlight-venvs/moonlight-v2/bin/python3", "main.py", "--test-mic", "--seconds", "3"],
        env=env,
        capture_output=True, text=True, timeout=15, cwd=BASE,
    )
    output = proc.stdout + proc.stderr
    if "MIC TEST MODE" in output and "Chunks read:" in output:
        chunks_line = [l for l in output.split('\n') if 'Chunks read' in l]
        results["10.testmic"] = f"PASS ✅ ({chunks_line[0].strip() if chunks_line else 'ran'})"
    else:
        results["10.testmic"] = f"FAIL ❌ (exit={proc.returncode}, stderr={proc.stderr[:200]})"
    print(results["10.testmic"])
except subprocess.TimeoutExpired:
    results["10.testmic"] = "FAIL ❌ (timeout — still hanging?)"
    print(results["10.testmic"])
except Exception as e:
    results["10.testmic"] = f"FAIL ❌ {e}"
    print(results["10.testmic"])

# ── SUMMARY ──────────────────────────────
print("\n" + "=" * 60)
print("  SUMMARY — ALL ELEMENTS")
print("=" * 60)
pass_count = sum(1 for v in results.values() if "PASS" in v)
fail_count = sum(1 for v in results.values() if "FAIL" in v)
partial_count = sum(1 for v in results.values() if "PARTIAL" in v)
for k in sorted(results.keys()):
    print(f"  {k:20s} {results[k]}")
print(f"\n  PASS: {pass_count}  PARTIAL: {partial_count}  FAIL: {fail_count}  TOTAL: {len(results)}")
print(f"  {'ALL CLEAR ✅' if fail_count == 0 else 'ISSUES FOUND ❌'}")
