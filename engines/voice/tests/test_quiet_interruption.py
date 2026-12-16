"""Sample-driven quiet interruption, real pipeline ownership, and job isolation."""
import importlib.util
from pathlib import Path
from collections import deque
from types import SimpleNamespace
import threading
import numpy as np
import pytest

from turn_taking import QuietInterruptGate
import voice_loop as V

def frame(value=0,n=1280):
    return np.full(n,value,dtype=np.int16)

def test_old_utterance_tail_never_interrupts():
    g=QuietInterruptGate()
    for _ in range(20):assert g.feed(frame(9),True) is None
    assert not g.armed
    assert g.feed(frame(),False) is None
    assert g.feed(frame(9),True) is None
    assert not g.armed

def test_fresh_speech_handoff_preserves_pre_roll_without_duplicate():
    g=QuietInterruptGate()
    for v in (1,2):assert g.feed(frame(v),False) is None
    assert g.armed
    for v in (3,4):assert g.feed(frame(v),True) is None
    pre=g.feed(frame(5),True)
    assert [int(c[0]) for c in pre]==[1,2,3,4]
    assert [len(c) for c in pre]==[1280]*4
    assert g.feed(frame(6),True) is None

def test_timing_is_sample_based_and_buffer_bounded():
    g=QuietInterruptGate()
    for _ in range(100):assert g.feed(frame(n=320),False) is None
    assert g.lead_samples<=2560
    for _ in range(11):assert g.feed(frame(2,n=320),True) is None
    assert g.feed(frame(3,n=320),True) is not None
    g.reset()
    assert g.feed(frame(n=4000),True) is None and not g.armed

def test_short_blip_cannot_accumulate():
    g=QuietInterruptGate()
    for _ in range(2):g.feed(frame(),False)
    for _ in range(10):
        assert g.feed(frame(1),True) is None
        assert g.feed(frame(),False) is None
    assert g.voiced==0

@pytest.fixture
def pipeline(monkeypatch):
    spec=importlib.util.spec_from_file_location("_quiet_pipeline_test",Path(V.__file__).with_name("main.py"))
    m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
    monkeypatch.setattr(m,"_tts_playing_watchdog",lambda:None)
    monkeypatch.setattr(m,"_assistant_sleeping",lambda:False)
    monkeypatch.setattr(m,"_asr_live_on",lambda:True)
    monkeypatch.setattr(m,"_selected_tts_base",lambda:"http://speech-fixture.invalid")
    monkeypatch.setattr(m,"_trace_begin",lambda:None)
    monkeypatch.setattr(m,"_trace_mark",lambda *a,**kw:None)
    monkeypatch.setattr(m.CAPTIONS,"token",lambda:None)
    events=[];cut=[];cut_done=threading.Event()
    monkeypatch.setattr(m,"log_event",lambda name,event:events.append((name,event)))
    def cancel(turn,**kw):
        cut.append(turn);cut_done.set()
    monkeypatch.setattr(V,"tts_cancel_playback",cancel)
    m.CONFIG["mic_muted"]=False
    m.CONFIG["vad"]["enabled"]=True
    p=m.VoicePipeline.__new__(m.VoicePipeline)
    p._tts_state_lock=threading.RLock();p._tts_lease=None
    p._tts_endpoint=None
    p._asr_switch_lock=threading.RLock();p._live_asr_capture=None
    p._tts_playing_since=0;p._tts_stop_time=0;p._capture_generation=7
    p._quiet_interrupts=0;p.post_wake=True;p.listen_all=True
    p._pre_roll=deque([frame(99)]);p._tap_chunks=None
    p.barge_in=m.BargeInController()
    started=[];asr=[]
    p.cmd_buf=SimpleNamespace(is_recording=False,start=lambda pre_buffer:started.append(pre_buffer))
    p.semantic_vad=SimpleNamespace(reset=lambda:None)
    p.backchannel=SimpleNamespace(reset=lambda:None,is_muted=lambda:False)
    p.live_asr=SimpleNamespace(
        active=False, backend="fixture", _thread=None, on_partial=None,
        last_partial="", cancel=lambda:None,
        send_chunk=lambda c:asr.append(int(c[0])),
    )
    def start():
        asr.append("start")
        p.live_asr.active=True
        return True
    p.live_asr.start=start
    # Exercise the actual pipeline handoff while isolating backend selection,
    # gate loading, worker startup and the microphone from this ownership test.
    def next_start(current, on_partial=None):
        current.on_partial=on_partial
        return current, current.start()
    import live_asr
    monkeypatch.setattr(live_asr,"next_start",next_start)
    return m,p,events,cut,cut_done,started,asr

def arm(p):
    for x in (1,2):assert not p._check_quiet_interrupt(frame(x),False)

def test_pipeline_interrupt_targets_only_own_turn_and_rearms_capture(pipeline):
    m,p,events,cut,cut_done,started,asr=pipeline
    lease=p.claim_tts_playback(11)
    assert p.speech_turn_status()["phase"]=="thinking"
    arm(p)
    for x in (3,4):assert not p._check_quiet_interrupt(frame(x),True)
    assert p._check_quiet_interrupt(frame(5),True)
    assert cut_done.wait(1)
    assert cut==[11] and lease.cancelled.is_set()
    assert p._capture_generation==8 and p.post_wake and not p.barge_in.is_playing
    assert [int(c[0]) for c in started[0]]==[1,2,3,4]
    assert asr==["start",1,2,3,4]
    assert p._live_asr_capture==(8,p.live_asr)
    assert p._heard_speech and not p._asr_timed_out
    assert events[-1][1]["phase"]=="thinking"
    assert p.speech_turn_status()["quiet_interrupts"]==1
    assert not p.mark_tts_submitted(lease)
    assert not p.release_tts_playback(lease)

def test_stale_quiet_handoff_and_audio_submission_are_fenced(pipeline):
    m,p,events,cut,cut_done,started,asr=pipeline
    a=p.claim_tts_playback(11)
    b=p.claim_tts_playback(22)
    assert not p._on_barge_in({"phase":"thinking"},expected_quiet_lease=a,pre_buffer=[])
    assert p.mark_tts_submitted(b)
    assert p.speech_turn_status()["phase"]=="audio_possible"
    assert not p._on_barge_in({"phase":"thinking"},expected_quiet_lease=b,pre_buffer=[])
    for _ in range(20):assert not p._check_quiet_interrupt(frame(4),True)
    assert not events and not cut and not started
    assert not b.cancelled.is_set()
    assert not p.mark_tts_submitted(a)
    assert p.release_tts_playback(b)

def test_typed_muted_and_backchannel_states_reset_gate(pipeline):
    m,p,events,cut,cut_done,started,asr=pipeline
    p.claim_tts_playback(11,listen=False)
    for _ in range(8):assert not p._check_quiet_interrupt(frame(),False)
    lease=p.claim_tts_playback(22)
    arm(p)
    m.CONFIG["mic_muted"]=True
    assert not p._check_quiet_interrupt(frame(2),True)
    assert not lease.quiet_gate.armed
    m.CONFIG["mic_muted"]=False
    arm(p)
    p.backchannel.is_muted=lambda:True
    assert not p._check_quiet_interrupt(frame(3),True)
    assert not lease.quiet_gate.armed and not cut
    p.release_tts_playback(lease)

def test_idle_vad_endpoint_does_not_release_reserved_turn(pipeline):
    m,p,events,cut,cut_done,started,asr=pipeline
    lease=p.claim_tts_playback(11)
    p._on_silence({"duration":1})
    assert p.post_wake and not lease.cancelled.is_set()
    p.release_tts_playback(lease)
    p._on_silence({"duration":1})
    assert not p.post_wake

@pytest.mark.skipif(not Path("/usr/bin/bwrap").is_file(),reason="Bubblewrap required")
def test_thinking_interrupt_does_not_cancel_independent_job(pipeline,monkeypatch,tmp_path):
    from brain import task_runtime as T, workspace_jobs as J
    for k in ("XDG_DATA_HOME","XDG_STATE_HOME","XDG_CONFIG_HOME"):
        monkeypatch.setenv(k,str(tmp_path))
    model=SimpleNamespace(name="local",model="fixture")
    path=tmp_path/"history"
    m,p,events,cut,cut_done,started,asr=pipeline
    with T.turn("a"*12,"Run fixture","moonlight",path):
        T.bind(model);op=T.begin("workspace_process",{"action":"start"})
        r=J.start("sleep 1; printf INDEPENDENT_OK",timeout=5)
        assert r["running"]
        ident=r["job_id"];T.finish(op,"observed",r);T.complete("partial")
    try:
        lease=p.claim_tts_playback(33)
        arm(p)
        for _ in range(2):assert not p._check_quiet_interrupt(frame(8),True)
        assert p._check_quiet_interrupt(frame(8),True)
        assert lease.cancelled.is_set() and cut_done.wait(1)
        with T.turn("b"*12,"Inspect fixture","zero_two",path):
            T.bind(model)
            end=J.control("status",ident,2000)
            assert end["status"]=="completed" and end["output"]=="INDEPENDENT_OK"
            assert T.Store().job(T.scope_key(path),ident)["status"]=="completed"
    finally:
        with J._LOCK:job=J._JOBS.get(ident)
        if job:
            job.cancel.set();assert job.done.wait(5)
            with J._LOCK:J._JOBS.pop(ident,None)


def test_native_audio_interrupt_preserves_prefix_and_targets_lease(pipeline):
    m,p,events,cut,done,started,asr=pipeline
    p.capture=SimpleNamespace(native_aec_active=lambda:True)
    lease=p.claim_tts_playback(31)
    assert p.mark_tts_submitted(lease)
    assert not p._check_native_interrupt(frame(10),False,.005)
    assert not p._check_native_interrupt(frame(11),True,.04)
    assert p._check_native_interrupt(frame(12),True,.04)
    assert done.wait(1) and cut==[31] and lease.cancelled.is_set()
    assert [int(c[0]) for c in started[0]]==[11]
    assert asr==["start",11]
    assert p.speech_turn_status()["native_interrupts"]==1
    assert events[-1][1]["phase"]=="native_audio"

def test_native_audio_gate_rejects_noise_blips_mute_and_stale_lease(pipeline):
    m,p,events,cut,done,started,asr=pipeline
    p.capture=SimpleNamespace(native_aec_active=lambda:True)
    a=p.claim_tts_playback(31)
    assert p.mark_tts_submitted(a)
    for _ in range(5):
        assert not p._check_native_interrupt(frame(1),False,.2)
        assert not p._check_native_interrupt(frame(2),True,.003)
    assert not p._check_native_interrupt(frame(3),True,.03)
    m.CONFIG["mic_muted"]=True
    assert not p._check_native_interrupt(frame(4),True,.03)
    assert a.native_gate.voiced==0
    m.CONFIG["mic_muted"]=False
    b=p.claim_tts_playback(32)
    assert p.mark_tts_submitted(b)
    assert not p._on_barge_in({"phase":"native_audio"},expected_native_lease=a,pre_buffer=[])
    assert not cut and not b.cancelled.is_set()
    p.release_tts_playback(b)


def test_confirmed_quiet_gap_interrupts_but_pending_or_stale_audio_never_does(pipeline,monkeypatch):
    m,p,events,cut,done,started,asr=pipeline
    now=[100.0]
    monkeypatch.setattr(m.time,"monotonic",lambda:now[0])
    lease=p.claim_tts_playback(51)
    assert p.mark_tts_submitted(lease)
    for _ in range(8):
        assert not p._check_quiet_interrupt(frame(),False)
        assert not p._check_quiet_interrupt(frame(9),True)
    assert not lease.quiet_gate.armed
    assert p.finish_tts_submission(lease,{"played":True})
    import io,json
    def status(req,timeout):
        return io.BytesIO(json.dumps({"playing":False,"busy":False,"pending_segments":0,"waiting_gap":False}).encode())
    monkeypatch.setattr(m.urllib.request,"urlopen",status)
    p.observe_tts_playback(lease)
    now[0]+=.4
    p.observe_tts_playback(lease)
    assert p.speech_turn_status()["phase"]=="quiet_gap"
    arm(p)
    # A second submission invalidates even a fully armed quiet gate.
    assert p.mark_tts_submitted(lease)
    assert not p._check_quiet_interrupt(frame(9),True)
    assert not lease.quiet_gate.armed
    assert p.finish_tts_submission(lease,{"played":True})
    p.observe_tts_playback(lease)
    now[0]+=.4
    p.observe_tts_playback(lease)
    arm(p)
    now[0]+=1
    assert not p._check_quiet_interrupt(frame(9),True)
    assert not lease.quiet_gate.armed
    # Fresh verified idle -> preserved leading samples and actual speech.
    p.observe_tts_playback(lease)
    now[0]+=.4
    p.observe_tts_playback(lease)
    arm(p)
    for x in (3,4):assert not p._check_quiet_interrupt(frame(x),True)
    assert p._check_quiet_interrupt(frame(5),True)
    assert done.wait(1) and cut==[51]
    assert events[-1][1]["phase"]=="quiet_gap"


def test_busy_or_unavailable_playback_observation_never_arms_quiet_gate(pipeline,monkeypatch):
    m,p,events,cut,done,started,asr=pipeline
    import io,json
    now=[100.0]
    monkeypatch.setattr(m.time,"monotonic",lambda:now[0])
    lease=p.claim_tts_playback(52)
    assert p.mark_tts_submitted(lease)
    assert p.finish_tts_submission(lease,{"played":True})
    for state in ({"playing":True,"busy":True,"pending_segments":0,"waiting_gap":False},
                  {"playing":False,"busy":False,"pending_segments":1,"waiting_gap":False},
                  {"playing":False}):
        monkeypatch.setattr(m.urllib.request,"urlopen",lambda *a,**kw:io.BytesIO(json.dumps(state).encode()))
        p.observe_tts_playback(lease)
        now[0]+=.5
        for _ in range(4):
            assert not p._check_quiet_interrupt(frame(),False)
            assert not p._check_quiet_interrupt(frame(10),True)
    assert not cut and not lease.cancelled.is_set()
    p.release_tts_playback(lease)
