#!/usr/bin/env python3
"""End-to-end pipeline test using voice sample files (no live mic needed).

Feeds moonlight_16k.wav and zero_two_16k.wav through the pipeline
and checks that WakeDetected fires for the correct persona.
"""
import os, sys, time, json, threading, numpy as np
os.environ["PYTHONPATH"] = ""
BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)
os.chdir(BASE)

from main import VoicePipeline, EVENT_LOG, log_event
from scipy.io import wavfile

# Read voice samples
ml_sr, ml_data = wavfile.read(os.path.join(BASE, "data/wakewords/moonlight_16k.wav"))
zt_sr, zt_data = wavfile.read(os.path.join(BASE, "data/wakewords/zero_two_16k.wav"))
pj_sr, pj_data = wavfile.read(os.path.join(BASE, "data/biometrics/pankaj_16k.wav"))

print(f"moonlight_16k.wav: {ml_sr}Hz, {len(ml_data)} samples ({len(ml_data)/ml_sr:.1f}s)")
print(f"zero_two_16k.wav: {zt_sr}Hz, {len(zt_data)} samples ({len(zt_data)/zt_sr:.1f}s)")
print(f"pankaj_16k.wav: {pj_sr}Hz, {len(pj_data)} samples ({len(pj_data)/pj_sr:.1f}s)")

# Create pipeline (don't start mic capture — we'll feed chunks manually)
pipeline = VoicePipeline()

# Load modules (no mic capture)
pipeline.wake.load_models()
pipeline.verifier.load()

print(f"\nWake mode: {pipeline.wake._mode}")
print(f"Wake threshold: {pipeline.wake.threshold}")
print(f"Consecutive frames: {pipeline.wake.consecutive_frames}")
print(f"Verifier enabled: {pipeline.verifier._enabled}")

CHUNK_SIZE = 1280  # 80ms at 16kHz

def reset_wake():
    pipeline.wake._consecutive_hits = {k: 0 for k in pipeline.wake.models}
    for k in pipeline.wake.models:
        pipeline.wake.models[k]["last_score"] = 0.0
    # Clear rolling buffer and cooldown so each test is independent
    pipeline.wake._audio_buffer = np.array([], dtype=np.int16)
    pipeline.wake._chunks_since_inference = 0
    pipeline.wake.last_wake_time = 0.0
    pipeline.wake.last_scores = {k: 0.0 for k in pipeline.wake.models}

def feed_audio(audio_int16, label):
    """Feed audio through VAD + wake detector, return events."""
    events = []
    chunks = len(audio_int16) // CHUNK_SIZE
    max_scores = {k: 0.0 for k in pipeline.wake.models}
    vad_speech_count = 0
    for i in range(chunks):
        chunk = audio_int16[i*CHUNK_SIZE:(i+1)*CHUNK_SIZE]
        # VAD: FireRed gate decides, VADEngine times the turn end
        # (single feed per chunk — check_wake below only READS the verdict)
        pipeline.vad_gate.process_chunk(chunk.astype(np.float32) / 32768.0)
        vad_result = pipeline.vad.feed(
            pipeline.vad_gate.in_speech, pipeline.vad_gate.last_prob)
        vad_state = vad_result["is_speech"]
        if vad_state:
            vad_speech_count += 1
        # Wake — ONNX mode runs on ALL chunks (rolling buffer), verifier mode VAD-gated
        persona = None
        if pipeline.wake._mode == "onnx":
            persona = pipeline.wake.check_wake(chunk)
        elif vad_state:
            persona = pipeline.wake.check_wake(chunk)
        if persona:
            events.append({
                "chunk": i,
                "time": i * 0.080,
                "persona": persona,
                "type": "WakeDetected"
            })
        # Track max scores
        for k in pipeline.wake.models:
            s = pipeline.wake.models[k].get("last_score", 0)
            if s > max_scores[k]:
                max_scores[k] = s
    scores = pipeline.wake.stats()["last_scores"]
    return events, scores, max_scores, chunks, vad_speech_count

# Test 1: moonlight
print(f"\n{'='*60}")
print(f"TEST 1: Feed 'moonlight_16k.wav' → expect WakeDetected(moonlight)")
print(f"{'='*60}")
reset_wake()
events, scores, max_scores, n_chunks, vad_count = feed_audio(ml_data, "moonlight")
print(f"Chunks: {n_chunks}, VAD speech frames: {vad_count}")
print(f"WakeDetected events: {len(events)}")
for evt in events:
    print(f"  [{evt['time']:.2f}s] WakeDetected({evt['persona']}) ✅")
print(f"Final scores: {json.dumps(scores)}")
print(f"Max scores: {json.dumps({k: round(v,4) for k,v in max_scores.items()})}")
ml_pass = len(events) > 0 and events[0]["persona"] == "moonlight"

# Test 2: zero_two
print(f"\n{'='*60}")
print(f"TEST 2: Feed 'zero_two_16k.wav' → expect WakeDetected(zero_two)")
print(f"{'='*60}")
reset_wake()
events, scores, max_scores, n_chunks, vad_count = feed_audio(zt_data, "zero_two")
print(f"Chunks: {n_chunks}, VAD speech frames: {vad_count}")
print(f"WakeDetected events: {len(events)}")
for evt in events:
    print(f"  [{evt['time']:.2f}s] WakeDetected({evt['persona']}) ✅")
print(f"Final scores: {json.dumps(scores)}")
print(f"Max scores: {json.dumps({k: round(v,4) for k,v in max_scores.items()})}")
zt_pass = len(events) > 0 and events[0]["persona"] == "zero_two"

# Test 3: pankaj (negative)
print(f"\n{'='*60}")
print(f"TEST 3: Feed 'pankaj_16k.wav' → expect NO WakeDetected")
print(f"{'='*60}")
reset_wake()
events, scores, max_scores, n_chunks, vad_count = feed_audio(pj_data, "pankaj")
print(f"Chunks: {n_chunks}, VAD speech frames: {vad_count}")
print(f"WakeDetected events: {len(events)} (expected 0)")
for evt in events:
    print(f"  [{evt['time']:.2f}s] WakeDetected({evt['persona']}) ← FALSE TRIGGER ❌")
print(f"Max scores: {json.dumps({k: round(v,4) for k,v in max_scores.items()})}")
pj_pass = len(events) == 0

# Summary
print(f"\n{'='*60}")
print(f"SUMMARY")
print(f"{'='*60}")
print(f"moonlight.wav → {'PASS ✅' if ml_pass else 'FAIL ❌'}")
print(f"zero_two.wav   → {'PASS ✅' if zt_pass else 'FAIL ❌'}")
print(f"pankaj.wav     → {'PASS ✅ (no trigger)' if pj_pass else 'FAIL ❌ (false trigger)'}")
all_pass = ml_pass and zt_pass and pj_pass
print(f"\nOverall: {'ALL PASS ✅✅✅' if all_pass else 'ISSUES FOUND'}")
