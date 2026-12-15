from caption_session import CaptionSession


def test_captions_release_and_expire_without_stealing_the_mic():
    instant=[0.]
    session=CaptionSession(clock=lambda:instant[0])
    assert session.request("acquire","tui4:stt",busy=True)[0]==409
    code, grant=session.request("acquire","tui4:stt")
    assert code==200 and session.status()["active"]
    assert session.request("acquire","tui4:stt")[0]==409
    assert session.request("release","tui4:stt","stale-token")[0]==409
    instant[0]=6
    assert session.request("renew","tui4:stt",grant["token"])[0]==200
    instant[0]=15
    assert not session.status()["active"]
    assert session.request("release","tui4:stt",grant["token"])[0]==409
    _,next_grant=session.request("acquire","tui4:stt")
    assert next_grant["token"]!=grant["token"]
    assert session.request("release","tui4:stt",next_grant["token"])[0]==200
    assert not session.status()["active"]


def test_caption_capture_emits_final_without_calling_assistant(monkeypatch):
    import importlib.util
    import sys
    import threading
    from pathlib import Path
    from types import SimpleNamespace
    import numpy as np
    import voice_loop

    spec=importlib.util.spec_from_file_location("_test_caption_pipeline",Path(__file__).resolve().parents[1]/"main.py")
    m=importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules,spec.name,m)
    spec.loader.exec_module(m)
    session=CaptionSession()
    _,token=session.request("acquire","tui4:stt")
    monkeypatch.setattr(m,"CAPTIONS",session)
    monkeypatch.setattr(m,"_asr_live_on",lambda:True)
    monkeypatch.setattr(m,"_assistant_sleeping",lambda:False)
    def forbidden(*a,**k):
        raise AssertionError("caption invoked the assistant")
    monkeypatch.setattr(voice_loop,"VoiceLoop",forbidden)
    monkeypatch.setattr(voice_loop,"transcribe_audio",forbidden)
    final=[]
    proxy=m.VoicePipeline.__new__(m.VoicePipeline)
    proxy._tts_state_lock=threading.RLock()
    proxy._capture_generation=0
    proxy._caption_turn_token=token["token"]
    proxy.listen_all=False
    proxy._heard_speech=True
    proxy._asr_timed_out=False
    proxy.post_wake=True
    proxy.last_wake_persona="moonlight"
    proxy.verifier=SimpleNamespace(enabled=True)
    proxy.live_asr=SimpleNamespace(last_partial="listen lis",finish_latency_s=.25,finish=lambda **kw:"listen listen")
    proxy._live_asr_capture=(proxy._capture_generation,proxy.live_asr)
    proxy.publish_stt_final=lambda *row:final.append(row)
    calls=[]
    class Inline:
        def __init__(self,target,**kw):self.target=target
        def start(self):
            calls.append(1)
            self.target()
    monkeypatch.setattr(threading,"Thread",Inline)
    proxy._on_command_ready({"audio":np.full(12800,1700,dtype=np.int16),"duration":.8})
    assert calls and final==[("listen listen",250,"caption")]
    assert proxy.post_wake is False
