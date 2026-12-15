"""Speech queue, interruption, and ownership without physical audio."""
import json
import threading
import time
from types import SimpleNamespace
import urllib.request

import pytest

from speech_scheduler import SentenceBuffer, SpeechTurn, TurnWatch
import voice_loop as V
import turn_trace as TT

def test_streaming_sentence_buffer_preserves_decimal_and_bounds():
    b=SentenceBuffer()
    assert b.feed("It is 2.")==[]
    assert b.feed("5 seconds. Next ")==["It is 2.5 seconds."]
    assert b.flush()==["Next "]
    assert max(map(len,b.feed("a"*1000)+b.flush()))<=240

def test_final_answer_supersedes_pending_progress_and_preserves_order():
    entered=threading.Event();release=threading.Event();calls=[]
    def send(text,seq):
        calls.append((text,seq))
        if seq==0:
            entered.set();assert release.wait(2)
        return {"played":True}
    q=SpeechTurn(send,lambda:False)
    q.submit("Working.",progress=True)
    assert entered.wait(1)
    try:
        q.submit("Still working.",progress=True)
        q.submit("Here is the result.")
        q.submit("It is verified.")
        q.submit("Obsolete update.",progress=True)
        q.finish()
    finally:release.set()
    assert q.wait(2)
    assert calls==[("Working.",0),("Here is the result. It is verified.",1)]
    assert q.snapshot()["dropped_progress"]==2
    assert q.snapshot()["queued"]==2

def test_bounded_queue_does_not_block_text_producer():
    release=threading.Event();entered=threading.Event();calls=[]
    def send(text,seq):
        entered.set();release.wait(2);calls.append(seq)
        return {"played":True}
    q=SpeechTurn(send,lambda:False,max_chars=80,max_pending=2)
    q.submit("First answer.")
    assert entered.wait(1)
    try:
        start=time.monotonic()
        for i in range(1000):q.submit("Another long answer fragment.")
        assert time.monotonic()-start<.5
        assert q.snapshot()["pending"]<=2 and q.snapshot()["limited"]
        q.finish()
    finally:release.set()
    assert q.wait(2)
    assert calls==list(range(len(calls)))

def test_cancellation_during_send_discards_all_tail_audio():
    entered=threading.Event();release=threading.Event();cancel=threading.Event();calls=[]
    def send(text,seq):
        calls.append(seq);entered.set();release.wait(2)
        return {"played":True}
    q=SpeechTurn(send,cancel.is_set)
    q.submit("First sentence.")
    assert entered.wait(1)
    q.submit("Tail sentence.")
    cancel.set();q.stop();release.set()
    assert q.wait(2)
    assert calls==[0] and q.snapshot()["queued"]==0

def test_ambiguous_send_error_is_not_replayed():
    calls=[]
    def send(text,seq):
        calls.append(seq);raise TimeoutError()
    q=SpeechTurn(send,lambda:False)
    q.submit("First.")
    q.submit("Second.")
    q.finish()
    assert q.wait(1)
    assert calls==[0] and q.snapshot()["error"]

def test_server_cancellation_reported():
    q=SpeechTurn(lambda *a:{"played":False,"status":"cancelled"},lambda:False)
    q.submit("Sentence.")
    q.finish()
    assert q.wait(1)
    assert q.snapshot()["remote_cancelled"] and q.snapshot()["queued"]==0

def test_turn_watch_never_blocks_producer_on_remote_probe():
    entered=threading.Event();release=threading.Event();stopped=threading.Event()
    def probe():
        entered.set();release.wait(2);return True
    w=TurnWatch(probe,lambda:False,stopped.set)
    try:
        assert entered.wait(1)
        start=time.monotonic()
        assert not w.cancelled()
        assert time.monotonic()-start<.05
        release.set()
        assert stopped.wait(1) and w.cancelled()
    finally:release.set();w.close()

def test_old_trace_cannot_mark_or_close_new_turn(tmp_path,monkeypatch):
    monkeypatch.setenv("TURN_TRACE_PATH",str(tmp_path/"trace.jsonl"))
    TT.begin_turn({"turn_id":"old"});TT.mark("wake",turn_key="old")
    TT.begin_turn({"turn_id":"new"});TT.mark("wake",turn_key="new")
    assert TT.mark("play_end",turn_key="old") is None
    assert TT.end_turn(turn_key="old") is None
    assert TT.current_key()=="new"
    assert TT.end_turn(turn_key="new")["turn"]=="new"

def test_managed_http_send_never_resumes_or_retries(monkeypatch):
    from brain import self_control as C
    monkeypatch.setattr(C,"sleeping",lambda:False)
    monkeypatch.setattr(V,"tts_mode_off",lambda:False)
    monkeypatch.setattr(V,"tts_register_spoken",lambda *a:None)
    calls=[]
    def fail(req,timeout=0):
        calls.append(req.full_url);raise TimeoutError()
    monkeypatch.setattr(urllib.request,"urlopen",fail)
    monkeypatch.setattr(V,"_tts_resume",lambda:pytest.fail("global resume"))
    monkeypatch.setattr(V,"_tts_recover",lambda *a:pytest.fail("restart"))
    result=V.tts_speak("Hello","qiqi",turn_id=123,seq=0,cancelled=lambda:False)
    assert result["status"]=="error" and len(calls)==1 and calls[0].endswith("/say")
    assert V.tts_speak("Hello","qiqi",turn_id=None,seq=0,cancelled=lambda:False)["status"]=="error"
    assert len(calls)==1

def test_pending_playback_is_not_idle(monkeypatch):
    class Response:
        def __init__(self,v):self.v=v
        def read(self):return json.dumps(self.v).encode()
        def __enter__(self):return self
        def __exit__(self,*a):return False
    responses=[{"playing":False,"pending_segments":1,"remaining_s":.01},{"playing":False,"pending_segments":0}]
    monkeypatch.setattr(urllib.request,"urlopen",lambda *a,**kw:Response(responses.pop(0)))
    assert V.tts_wait_done(timeout=1)
    assert not responses

def test_playback_lease_rejects_stale_release(monkeypatch):
    import importlib.util
    from pathlib import Path
    spec=importlib.util.spec_from_file_location("_speech_pipeline_test",Path(V.__file__).with_name("main.py"))
    m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
    monkeypatch.setattr(m,"_tts_playing_watchdog",lambda:None)
    p=m.VoicePipeline.__new__(m.VoicePipeline)
    p._tts_state_lock=threading.RLock()
    p._tts_lease=None
    p._tts_playing_since=0
    p.cmd_buf=SimpleNamespace(is_recording=False)
    p.barge_in=m.BargeInController()
    a=p.claim_tts_playback(111)
    b=p.claim_tts_playback(222)
    assert a.cancelled.is_set() and not b.cancelled.is_set()
    assert not p.release_tts_playback(a) and p.barge_in.is_playing
    assert p.release_tts_playback(b) and not p.barge_in.is_playing
    assert not b.cancelled.is_set()
