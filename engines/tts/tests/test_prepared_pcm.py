"""Turn-scoped speculative PCM, tested without GPU or real playback."""
import json
import sys
import threading
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
import pytest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import lite_server as S
from prepared_pcm import PreparedPCM,fingerprint,eligible_text,MAX_PCM,TTL

def test_single_use_exact_match_expiry_and_size():
    now=[0.0]
    c=PreparedPCM(clock=lambda:now[0]);key=b"one";pcm=b"\x00\x01"*10
    assert c.put(key,pcm,32000)
    assert c.take(b"two") is None and c.take(key) is None
    assert c.put(key,pcm,32000)
    assert c.take(key)==(pcm,32000) and c.take(key) is None
    assert c.put(key,pcm,32000)
    now[0]=TTL
    assert c.take(key) is None
    assert not c.put(key,b"a"*(MAX_PCM+2),32000)
    assert not c.put(key,b"a",32000)
    assert not c.put(key,pcm,1)

def test_exact_fingerprint_and_conservative_text():
    text="The Moon reflects sunlight."
    key=fingerprint(1,"moonlight",text,{"speed":1})
    for args in ((2,"moonlight",text,{"speed":1}),
                 (1,"zero_two",text,{"speed":1}),
                 (1,"moonlight",text+" ",{"speed":1}),
                 (1,"moonlight",text,{"speed":2})):
        assert fingerprint(*args)!=key
    assert eligible_text(text)
    assert not eligible_text("<think>Do not use this.</think>")
    assert not eligible_text("A"*97)

@pytest.fixture
def live(monkeypatch,tmp_path):
    synth=[];play=[];writes=[]
    class Coordinator:
        def __init__(self):
            self.cancelled=set()
        def submit(self,*args,**kwargs):
            if self.is_cancelled(args[0]):return False
            play.append(args);return True
        def is_cancelled(self,ident):return ident in self.cancelled
        def cancel(self,ident=None):
            if ident is not None:self.cancelled.add(ident)
        def snapshot(self):return {"busy":False}
    ref=tmp_path/"ref_audio";ref.mkdir()
    (ref/"ref.wav").write_bytes(b"ref")
    monkeypatch.setattr(S,"_PREPARE_ENABLED",True)
    monkeypatch.setattr(S,"_cuda_free_mib",lambda:2048)
    monkeypatch.setattr(S,"_PREPARED",PreparedPCM())
    monkeypatch.setattr(S,"_turn_id",1234)
    monkeypatch.setattr(S,"_prepare_attempt_turn",None)
    monkeypatch.setattr(S,"_speech_started_turn",None)
    monkeypatch.setattr(S,"_STATE",{"model":object(),"ready":True,"voices_loaded":["moonlight"],
                        "enabled":{"moonlight":True},"synth_count":0})
    monkeypatch.setattr(S,"_COORD",Coordinator())
    monkeypatch.setattr(S,"OUT_DIR",tmp_path/"audio")
    monkeypatch.setattr(S,"_voice_dir",lambda voice:tmp_path)
    monkeypatch.setattr(S,"_cfg_for",lambda voice:{"ref_text":"reference"})
    monkeypatch.setattr(S,"_sample_kwargs",lambda voice:{})
    monkeypatch.setattr(S,"_SAMPLE_OVERRIDE",{})
    monkeypatch.setattr(S,"_BEHAVIOR_OVERRIDE",{})
    monkeypatch.setattr(S,"ensure_loaded",lambda voice:{"ok":True})
    def infer(tts,text,args):
        synth.append(("prepare",text));return (b"\x00\x01"*16,32000),None
    def regular(tts,text,args,cancelled):
        synth.append(("normal",text));return b"\x01\x02"*16,32000
    monkeypatch.setattr(S,"_infer_one",infer)
    monkeypatch.setattr(S,"_infer_bounded",regular)
    monkeypatch.setattr(S,"_write_wav",lambda path,pcm,sr:writes.append((path,pcm,sr)))
    http=ThreadingHTTPServer(("127.0.0.1",0),S.Handler);http.daemon_threads=True
    thread=threading.Thread(target=http.serve_forever,daemon=True);thread.start()
    def post(path,**body):
        req=urllib.request.Request(f"http://127.0.0.1:{http.server_port}"+path,
                    data=json.dumps(body).encode(),headers={"Content-Type":"application/json"})
        with urllib.request.urlopen(req,timeout=2) as r:return json.load(r)
    yield post,synth,play,writes
    http.shutdown();http.server_close();thread.join(2)

TEXT="The Moon reflects sunlight."
def prepare(post,text=TEXT,turn=1234):
    return post("/say",text=text,voice="moonlight",turn_id=turn,prepare=True,play=False,file=False)
def commit(post,text=TEXT,turn=1234,seq=0):
    return post("/say",text=text,voice="moonlight",turn_id=turn,seq=seq,play=True,file=False)

def test_prepare_silent_and_exact_commit_reuses_pcm(live):
    post,synth,play,writes=live
    assert prepare(post)["prepared"]
    assert synth==[("prepare",TEXT)] and not play and not writes
    assert S._STATE["synth_count"]==0
    result=commit(post)
    assert result["prepared_hit"] and result["played"]
    assert len(play)==len(writes)==1 and len(synth)==1
    assert not commit(post,seq=1)["prepared_hit"] and len(synth)==2

def test_mismatch_and_cancel_cannot_play_prepared_audio(live):
    post,synth,play,writes=live
    assert prepare(post)["prepared"]
    result=commit(post,"A different final sentence.")
    assert not result["prepared_hit"] and synth[-1][0]=="normal"
    assert prepare(post)["status"]=="superseded"
    old_turn=post("/begin_turn")["turn_id"]
    assert prepare(post,turn=old_turn)["prepared"]
    new_turn=post("/begin_turn")["turn_id"]
    assert not commit(post,turn=old_turn)["played"]
    assert not commit(post,turn=new_turn)["prepared_hit"]

def test_preparation_rejects_playback_and_cold_voice(live):
    post,synth,play,writes=live
    with pytest.raises(urllib.error.HTTPError) as err:
        post("/say",text=TEXT,voice="moonlight",turn_id=1234,prepare=True,play=True,file=False)
    assert err.value.code==400
    S._STATE["voices_loaded"]=[]
    assert prepare(post)["status"]=="cold"
    assert not synth and not play and not writes

def test_one_attempt_per_turn_and_no_late_prepare(live):
    post,synth,play,writes=live
    assert prepare(post)["prepared"]
    assert prepare(post)["status"]=="superseded"
    assert len(synth)==1 and not play
    new_turn=post("/begin_turn")["turn_id"]
    assert commit(post,turn=new_turn)["played"]
    assert prepare(post,turn=new_turn)["status"]=="superseded"
    assert len(synth)==2

def test_busy_synth_lock_skips_preparation(live):
    post,synth,play,writes=live
    with S._LOCK:
        assert prepare(post)["status"]=="busy"
    assert not synth and not play and not writes
    assert prepare(post)["prepared"]

def test_configuration_change_invalidates_prepared_audio(live):
    post,synth,play,writes=live
    assert prepare(post)["prepared"]
    assert post("/config",voice="moonlight",temperature=0.7)["ok"]
    assert not commit(post)["prepared_hit"]
    assert len(synth)==2


@pytest.mark.parametrize("named",[False,True])
def test_inflight_unsequenced_or_legacy_speech_cannot_resume_after_stop(live,monkeypatch,named):
    post,synth,play,writes=live
    began=threading.Event()
    release=threading.Event()
    received=[]
    def blocked(tts,text,args,cancelled):
        began.set()
        assert release.wait(1.5)
        return b"\x01\x02"*16,32000
    monkeypatch.setattr(S,"_infer_bounded",blocked)
    def request():
        received.append(post("/say",text=TEXT,voice="moonlight",play=True,file=False,
                             turn_id="legacy" if named else None))
    t=threading.Thread(target=request)
    t.start()
    try:
        assert began.wait(1)
        if named:post("/playback/cancel",turn_id="legacy")
        else:post("/stop")
    finally:
        release.set();t.join(2)
    assert received and received[0]["status"]=="cancelled"
    assert not play and not writes
    if named:
        assert post("/say",text=TEXT,voice="moonlight",play=True,file=False,turn_id="legacy")["status"]=="cancelled"

def test_invalid_sequence_is_rejected_before_synthesis(live):
    post,synth,play,writes=live
    for seq in (-1,1.5,True,"bad"):
        with pytest.raises(urllib.error.HTTPError) as err:
            commit(post,seq=seq)
        assert err.value.code==400
    assert not synth and not play and not writes

def test_behavior_api_applies_real_reference_and_pace(live,monkeypatch,tmp_path):
    from types import SimpleNamespace
    post,synth,play,writes=live
    calls=[]
    def plan(text,**kw):
        assert kw["persona_id"]=="moonlight"
        e=kw["requested_emotion"] or "neutral"
        return SimpleNamespace(emotion=e,to_dict=lambda:{"emotion":e,"style_profile_id":"moonlight."+e,"text":text})
    monkeypatch.setattr(S,"_get_planner",lambda:SimpleNamespace(plan=plan))
    style=tmp_path/"expressive.wav";style.write_bytes(b"fixture")
    monkeypatch.setattr(S,"_resolve_for_tts",lambda p:{"prompt_audio_path":str(style),"prompt_audio_text":"reference style"})
    monkeypatch.setattr(S,"_infer_bounded",lambda model,text,args,cancelled:(calls.append(dict(args)) or b"\\x01\\x02"*16,32000))
    result=post("/behavior",voice="moonlight",emotion="happy",delivery="slow")
    assert result["current"]=={"emotion":"happy","delivery":"measured"}
    a=post("/say",text="A joyful hello.",voice="moonlight",play=False,file=False)
    assert a["behavior"]["emotion"]=="happy" and a["behavior"]["speed"]<1.15
    assert calls[-1]["spk_audio_path"]==str(tmp_path/"ref_audio/ref.wav")
    assert calls[-1]["prompt_audio_path"]==str(style)
    assert "text" not in S._STATE["last_emotion"]
    fast=post("/say",text="A joyful hello.",voice="moonlight",delivery="fast",play=False,file=False)
    assert fast["behavior"]["speed"]>1.15
    assert calls[-1]["speed"]==fast["behavior"]["speed"]
    assert post("/behavior",voice="moonlight",reset=True)["current"]["delivery"]=="conversational"
    for payload in ({"speed":10},{"delivery":"made-up"},{"emotion":"made-up"}):
        with pytest.raises(urllib.error.HTTPError) as err:post("/behavior",voice="moonlight",**payload)
        assert err.value.code==400
