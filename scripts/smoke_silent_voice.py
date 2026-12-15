#!/usr/bin/env python3
"""Silent regression test for the installed Moonlight audio and local LLM stack.

Synthesizes a harmless English question using the currently loaded Moonlight voice,
sends its WAV to Parakeet, runs the recognized text through an isolated VoiceLoop,
then synthesizes the answer without playing it. No microphone, speaker playback,
TTS model switch, cloud fallback or real conversation archive is used.
"""
from __future__ import annotations

import argparse
import asyncio
import io
import json
import os
from pathlib import Path
import re
import sys
import subprocess
import tempfile
import time
import urllib.request
import uuid
import wave
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "engines/voice"), str(ROOT / "engines"), str(ROOT)]
TTS = "http://127.0.0.1:9880"
ASR = "http://127.0.0.1:8780"
LLM = "http://127.0.0.1:8081/v1"
QUESTION = "What is seven plus five? Give me only the answer."
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def request(url, data=None, content_type=None, limit=2_000_000):
    headers = {"Content-Type": content_type} if content_type else {}
    with OPENER.open(urllib.request.Request(url, data=data, headers=headers), timeout=15) as response:
        content = response.read(limit + 1)
        if len(content) > limit:
            raise RuntimeError("Response exceeded smoke-test size limit")
        return content


def synthesize(text):
    health = json.loads(request(TTS + "/health"))
    if not health.get("ready") or "moonlight" not in health.get("voices_loaded", []):
        raise RuntimeError("Moonlight is not loaded; refusing to switch or load voices.")
    payload = {"text":text, "voice":"moonlight", "play":False, "file":False}
    start = time.perf_counter()
    wav = request(TTS + "/synthesize", json.dumps(payload).encode(), "application/json")
    elapsed = time.perf_counter() - start
    with wave.open(io.BytesIO(wav), "rb") as audio:
        duration = audio.getnframes() / audio.getframerate()
    if duration < 0.1:
        raise RuntimeError("TTS returned an unexpectedly short WAV")
    return wav, round(elapsed, 3), round(duration, 3)


def transcribe(wav):
    boundary = "starlight-smoke-" + uuid.uuid4().hex
    data = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"language\"\r\n\r\nen\r\n"
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"smoke.wav\"\r\n"
            "Content-Type: audio/wav\r\n\r\n").encode() + wav + f"\r\n--{boundary}--\r\n".encode()
    start = time.perf_counter()
    response = json.loads(request(ASR + "/v1/audio/transcriptions", data,
                                  "multipart/form-data; boundary=" + boundary))
    return response["text"], round(time.perf_counter() - start, 3)



async def transcribe_stream(wav):
    """Pace real PCM frames into the same loopback streaming endpoint as the mic."""
    import websockets
    pcm = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", "pipe:0", "-ac", "1", "-ar", "16000",
         "-f", "s16le", "pipe:1"], input=wav, capture_output=True,
        check=True, timeout=8,
    ).stdout
    if not 3200 < len(pcm) <= 400000:
        raise RuntimeError("Unexpected PCM duration.")
    chunk = 1280  # 40 ms at 16 kHz, mono s16le
    first_sent = commit = first_partial = None
    last_partial = ""
    dropped_frames = None
    async with websockets.connect("ws://127.0.0.1:8780/v1/asr/stream",
                                  open_timeout=5, close_timeout=1, max_size=1_000_000) as ws:
        await ws.send(json.dumps({"type":"session.start",
                                  "audio":{"encoding":"pcm_s16le","sample_rate":16000,"channels":1},
                                  "client":"starlight-silent-smoke"}))
        started = json.loads(await asyncio.wait_for(ws.recv(),5))
        if started.get("type") != "session.created":
            raise RuntimeError("ASR rejected the additional stream: " + str(started)[:200])
        async def send_audio():
            nonlocal first_sent, commit
            first_sent = time.perf_counter()
            for index in range(0,len(pcm),chunk):
                await ws.send(pcm[index:index+chunk])
                delay=first_sent+min(index+chunk,len(pcm))/32000-time.perf_counter()
                if delay>0:
                    await asyncio.sleep(delay)
            commit = time.perf_counter()
            await ws.send(json.dumps({"type":"input.commit"}))
        async def receive():
            nonlocal first_partial,last_partial,dropped_frames
            async for raw in ws:
                event = json.loads(raw)
                kind = event.get("type")
                if kind == "transcript.partial":
                    last_partial = (event.get("committed","") + " " + event.get("provisional","")).strip()
                    if last_partial and first_partial is None:
                        first_partial=time.perf_counter()
                if kind == "ack":
                    dropped_frames=max(dropped_frames or 0,int(event.get("dropped_frames",0)))
                if kind == "transcript.final":
                    return event,time.perf_counter()
                if kind in ("error","session.closed"):
                    raise RuntimeError("ASR stream did not complete: " + str(event)[:200])
            raise RuntimeError("ASR stream closed before final transcript.")
        sender = asyncio.create_task(send_audio())
        try:
            event,finished = await asyncio.wait_for(receive(), len(pcm)/32000+12)
            await asyncio.wait_for(sender,2)
        finally:
            if not sender.done():
                sender.cancel()
                await asyncio.gather(sender,return_exceptions=True)
    stats={"first_partial_s":round(first_partial-first_sent,3) if first_partial is not None else None,
           "commit_to_final_s":round(finished-commit,3) if commit and finished>=commit else None,
           "stream_total_s":round(finished-first_sent,3),"dropped_frames_reported":dropped_frames}
    return event["text"],stats


def local_reply(transcript):
    import numpy as np
    import voice_loop as v
    import local_inference
    from brain import provider, self_control, universal
    p = provider.Provider("local", LLM, "moonlight-minicpm5-2b",
                          context=local_inference.context_size(LLM + "/chat/completions"), bundled=True)
    # Disallow all model-selected tools except the arithmetic tool. This is a
    # test question, not a real request to change the machine or read its data.
    execute = universal.execute
    def restricted(name, *args, **kwargs):
        return execute(name, *args, **kwargs) if name == "calculator" else {
            "error":"This silent audio test only permits the calculator."}
    with tempfile.TemporaryDirectory(prefix="starlight-voice-smoke-") as t:
        env = {"XDG_CONFIG_HOME": t, "XDG_DATA_HOME": t, "XDG_STATE_HOME": t,
               "STARLIGHT_AGENT_MODE":"universal", "STARLIGHT_LLM_MODE":"local"}
        with patch.dict(os.environ, env), patch.object(provider,"configured",lambda _:p), \
             patch.object(universal,"execute",restricted), \
             patch.object(v,"CONVO_LOG_PATH",str(Path(t)/"isolated-history.jsonl")), \
             patch.object(v,"_SHARED_HISTORY",{}), patch.object(self_control,"_MODE_CACHE",None), \
             patch.object(v,"tts_stop",lambda:None), patch.object(v,"tts_cancel_playback",lambda *a:None):
            start = time.perf_counter()
            result = v.VoiceLoop().process_command(
                np.zeros(1600,dtype=np.int16), "moonlight", pre_transcript=transcript,
                text_input=True, speak=False, speaker="starlight")
            elapsed = round(time.perf_counter() - start, 3)
    if result.get("error") or not result.get("response"):
        raise RuntimeError("The local voice loop returned no answer.")
    return result["response"], elapsed


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--report", type=Path)
    parser.add_argument("--stream", action="store_true", help="Pace PCM into the live WebSocket instead of batch ASR")
    parser.add_argument("--compare-batch", action="store_true", help="Also transcribe the same input with batch ASR")
    parser.add_argument("--strict-transcript", action="store_true", help="Fail if ASR drops the final requested instruction")
    args = parser.parse_args()
    wav, input_tts, input_audio = synthesize(QUESTION)
    if args.stream:
        transcript, asr = asyncio.run(transcribe_stream(wav))
    else:
        transcript, asr_s = transcribe(wav)
        asr = {"batch_asr":asr_s}
    if not (re.search(r"\b(seven|7)\b", transcript, re.I) and
            re.search(r"\b(five|5)\b", transcript, re.I)):
        raise RuntimeError("Recognized question lost one of its operands: " + transcript[:120])
    def retained(text):
        return bool(re.search(r"\bgive\s+me\s+only\s+the\s+answer\b", text, re.I))
    batch = None
    if args.stream and args.compare_batch:
        batch_text,batch_seconds=transcribe(wav)
        batch={"transcript":batch_text,"seconds":batch_seconds,"instruction_retained":retained(batch_text)}
    reply, llm_s = local_reply(transcript)
    if not re.search(r"\b(12|twelve)\b", reply, re.I):
        raise RuntimeError("Unexpected local answer: " + reply[:120])
    _, output_tts, output_audio = synthesize(reply)
    fidelity = retained(transcript)
    passed = fidelity or not args.strict_transcript
    result = {"passed":passed, "transcript":transcript, "answer":reply,
        "instruction_retained":fidelity, "same_audio_batch":batch, "seconds":{
        "input_tts":input_tts, **asr, "voice_loop_on_transcript":llm_s,
        "output_tts":output_tts, "input_wav_duration":input_audio, "output_wav_duration":output_audio},
        "physical_mic":False, "speaker_playback":False}
    out = json.dumps(result,ensure_ascii=False,indent=2) + "\n"
    if args.report:
        args.report.write_text(out)
    print(out,end="")
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
