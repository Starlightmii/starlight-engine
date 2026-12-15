"""Server-side guard uses fresh CUDA headroom under the synthesis lock."""
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
import pytest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import lite_server as S

@pytest.fixture
def guard(monkeypatch):
    calls=[]
    monkeypatch.setattr(S,"_STATE",{"ready":True,"voices_loaded":["moonlight"],
                        "enabled":{"moonlight":True,"zero_two":True}})
    monkeypatch.setattr(S,"_turn_id",123)
    monkeypatch.setattr(S,"_speech_started_turn",None)
    monkeypatch.setattr(S,"_preload_attempt_turn",None)
    monkeypatch.setattr(S,"_cuda_free_mib",lambda:951)
    idle={"busy":False,"active_playbacks":0,"pending":{},"waiting_gap":False}
    monkeypatch.setattr(S,"_COORD",SimpleNamespace(snapshot=lambda:idle))
    monkeypatch.setattr(S,"ensure_loaded",lambda voice:(calls.append(voice) or {"ok":True,"cached":False}))
    return calls,idle

def test_low_headroom_no_cold_swap_and_resident_noop(guard):
    calls,_=guard
    assert S._speculative_preload("zero_two",123)["status"]=="resource_deferred"
    assert S._speculative_preload("moonlight",123)["status"]=="resident"
    assert not calls

def test_fresh_turn_required_and_only_one_attempt(guard,monkeypatch):
    calls,_=guard
    monkeypatch.setattr(S,"_cuda_free_mib",lambda:2500)
    assert S._speculative_preload("zero_two","123")["status"]=="invalid_turn"
    assert S._speculative_preload("zero_two",122)["status"]=="cancelled"
    assert S._speculative_preload("zero_two",123)["status"]=="loaded"
    assert S._speculative_preload("zero_two",123)["status"]=="superseded"
    assert calls==["zero_two"]

def test_busy_lock_playback_and_required_speech_block_optional(guard,monkeypatch):
    calls,idle=guard
    monkeypatch.setattr(S,"_cuda_free_mib",lambda:2500)
    entered=threading.Event();release=threading.Event()
    def hold():
        with S._LOCK:entered.set();release.wait(2)
    t=threading.Thread(target=hold);t.start()
    try:
        assert entered.wait(1)
        assert S._speculative_preload("zero_two",123)["status"]=="busy"
    finally:release.set();t.join(2)
    idle["busy"]=True
    assert S._speculative_preload("zero_two",123)["status"]=="busy"
    idle["busy"]=False;S._speech_started_turn=123
    assert S._speculative_preload("zero_two",123)["status"]=="superseded"
    assert not calls

def test_unknown_cuda_memory_and_disabled_voice_fail_closed(guard,monkeypatch):
    calls,_=guard
    monkeypatch.setattr(S,"_cuda_free_mib",lambda:None)
    assert S._speculative_preload("zero_two",123)["status"]=="resource_deferred"
    S._STATE["enabled"]["zero_two"]=False
    assert S._speculative_preload("zero_two",123)["status"]=="disabled"
    assert not calls
