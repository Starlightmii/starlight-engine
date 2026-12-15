"""Bounded opt-in live NVIDIA and synthetic audio probe for Starlight.

Never opens a microphone, plays sound, writes audio, invokes host tools, sends
a cloud request, swaps a resident voice or changes a setting. Run with the
voice interpreter and --run. --overlap measures concurrent local inference.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import io
import json
import os
from pathlib import Path
import sys
import threading
import time
import wave

import requests

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/"engines"),str(ROOT/"engines/voice"),str(ROOT)]
from brain import provider,repair_admission
import gpu_admission
import gpu_telemetry

VOICE="http://127.0.0.1:8760"
ASR="http://127.0.0.1:8780"
TTS="http://127.0.0.1:9880"
SENTENCE="The library opens every morning at nine."


def fetch(url,**kwargs):
    with requests.Session() as client:
        client.trust_env=False
        result=client.request("POST" if kwargs else "GET",url,allow_redirects=False,
                              timeout=(2,12),**kwargs)
        if result.status_code!=200:
            raise RuntimeError("Endpoint HTTP "+str(result.status_code))
        return result


def idle():
    state=fetch(VOICE+"/providers").json()
    stats=fetch(VOICE+"/stats").json()
    speech=fetch(TTS+"/health").json()
    decoder=fetch(ASR+"/health/ready").json()
    gpu=gpu_telemetry.sample()
    if (state["running_tasks"] or stats.get("post_wake") or stats["barge_in"]["is_playing"]
            or stats.get("live_asr",{}).get("active") or stats.get("stt_session",{}).get("active")
            or stats.get("tts_endpoint")!=TTS or stats.get("asr_endpoint")!="ws://127.0.0.1:8780/v1/asr/stream"
            or not speech.get("ready") or len(speech.get("voices_loaded",[]))!=1
            or not gpu_admission.playback_idle(speech.get("playback"))
            or decoder.get("state")!="ready" or not decoder.get("worker_alive") or decoder.get("queue_depth")
            or not repair_admission.check()["admitted"] or not gpu or gpu["free_mib"]<gpu_admission.RECOVER_MIB):
        raise RuntimeError("deferred_busy_or_low_headroom")
    return state,speech,decoder,gpu


def run(overlap):
    state,speech,decoder,gpu=idle()
    voice=speech["voices_loaded"][0]
    if voice not in ("moonlight","zero_two"):
        raise RuntimeError("deferred_custom_voice")
    route=provider.configured("local")
    current=state["providers"]["local"]
    if (route.base!="http://127.0.0.1:8081/v1" or route.base!=current["base_url"]
            or route.model!=current["model"] or not route.llama_cpp):
        raise RuntimeError("deferred_unknown_route")
    result={"resident":voice,"model":route.model,"asr":decoder.get("model"),
            "precision":decoder.get("precision"),"streaming":decoder.get("streaming"),
            "gpu":gpu,"samples":{},"sample_interval_ms":25}
    def measure(name,fn):
        rows=[]
        done=threading.Event()
        def sampler():
            while not done.is_set():
                sample=gpu_telemetry.sample()
                if sample:rows.append((time.monotonic(),sample))
                done.wait(.025)
        thread=threading.Thread(target=sampler,daemon=True)
        start=time.monotonic()
        thread.start()
        try:
            value=fn()
        finally:
            done.set()
            thread.join(1)
        if not rows:
            raise RuntimeError("missing_sample")
        result["samples"][name]={"duration_ms":round((time.monotonic()-start)*1000,1),
            "count":len(rows),"min_free_mib":min(row["free_mib"] for _,row in rows),
            "peak_used_mib":max(row["used_mib"] for _,row in rows),
            "max_util_pct":max(row["util_pct"] for _,row in rows),
            "max_gap_ms":round(max((b[0]-a[0] for a,b in zip(rows,rows[1:])),default=0)*1000,1)}
        return value
    def synth():
        if fetch(TTS+"/health").json()["voices_loaded"]!=[voice]:
            raise RuntimeError("deferred_resident_changed")
        data=fetch(TTS+"/synthesize",json={"text":SENTENCE,"voice":voice,"play":False,"file":False}).content
        with wave.open(io.BytesIO(data)) as wav:
            if wav.getnframes()<wav.getframerate()//4 or wav.getnchannels()!=1:
                raise RuntimeError("bad_synthetic_audio")
            result["audio_seconds"]=round(wav.getnframes()/wav.getframerate(),2)
        return data
    def transcribe():
        answer=fetch(ASR+"/v1/audio/transcriptions",files={"file":("synthetic.wav",audio,"audio/wav")},
                     data={"response_format":"verbose_json","language":"en"}).json()
        if not answer["text"].strip():
            raise RuntimeError("empty_transcription")
        result["transcript_nonempty"]=True
        result["matched_keywords"]=sum(w in answer["text"].lower() for w in ("library","opens","morning"))
    def inference():
        with provider.interruptible(lambda:False):
            response=route.request_stream([{"role":"user","content":"Write one short sentence about sunlight."}],
                                         [],False,80,10)
        result["generation_finished"]=response["finish_reason"]=="stop"
        result["first_content_ms"]=response.get("stream_metrics",{}).get("first_content_delta_ms")
    audio=measure("synthesis",synth)
    idle()
    measure("recognition",transcribe)
    idle()
    measure("language",inference)
    if overlap:
        idle()
        def concurrent():
            with ThreadPoolExecutor(max_workers=3) as pool:
                jobs=[pool.submit(fn) for fn in (inference,transcribe,synth)]
                for job in jobs:job.result()
        measure("overlap",concurrent)
    final=fetch(TTS+"/health").json()
    result["oom_retries_delta"]=final["oom_retries"]-speech["oom_retries"]
    result["min_free_mib"]=min(s["min_free_mib"] for s in result["samples"].values())
    result["optional_prepare_margin_mib"]=result["min_free_mib"]-gpu_admission.RECOVER_MIB
    result["remaining_after_low_watermark_mib"]=result["min_free_mib"]-gpu_admission.LOW_MIB
    return result


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run",action="store_true")
    parser.add_argument("--overlap",action="store_true")
    args=parser.parse_args()
    if not args.run:parser.error("Requires --run for a live in-memory probe")
    try:
        print(json.dumps(run(args.overlap),indent=2))
    except Exception as exc:
        error=str(exc) if type(exc) is RuntimeError else type(exc).__name__
        print(json.dumps({"error":error}))
        sys.exit(1)
