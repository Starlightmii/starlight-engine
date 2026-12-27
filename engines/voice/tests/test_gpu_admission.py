"""Admission, hysteresis, stale telemetry and one optional worker."""
import sys
import threading
import time
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
from gpu_admission import Governor,LOW_MIB,RECOVER_MIB,COLD_MIB,FRESH_SECONDS


def sample(g,free,*,ready=True,guard=True,loaded=("moonlight",),busy=False):
    g.observe({"free_mib":free,"total_mib":6144,"used_mib":6144-(free or 0),"util_pct":10},
              {"engine":"gsv_lite","cuda_free_mb":free,"ready":ready,"status":"ok",
               "voice_aliases":{"qiqi":"moonlight","moonlight":"moonlight","zero_two":"zero_two"},
               "voices_loaded":list(loaded),"speculative_preload_guard":guard,
               "playback":{"busy":busy,"active_playbacks":int(busy),"pending":{},"waiting_gap":False}})


def test_warm_alias_and_low_vram_skip_without_post():
    g=Governor();sample(g,951)
    assert g.consider("qiqi")=="resident"
    assert g.request("qiqi",1,lambda *a:None)=="resident"
    assert g.request("zero_two",1,lambda *a:None)=="pressure"
    assert not g.allow_prepare("qiqi",1)
    assert g.snapshot()["counts"]=={"resident":2,"pressure":1,"prepare_pressure":1}


def test_hysteresis_and_unknown_or_stale():
    now=[0.]
    g=Governor(clock=lambda:now[0])
    sample(g,RECOVER_MIB)
    assert g.snapshot()["pressure"]
    sample(g,RECOVER_MIB)
    assert not g.snapshot()["pressure"]
    sample(g,LOW_MIB+1)
    assert not g.snapshot()["pressure"] and not g.allow_prepare("qiqi",1)
    sample(g,LOW_MIB-1)
    assert g.snapshot()["pressure"]
    sample(g,None)
    assert g.snapshot()["free_mib"] is None
    sample(g,COLD_MIB);sample(g,COLD_MIB)
    now[0]=FRESH_SECONDS+1
    assert g.request("zero_two",2,lambda *a:None)=="unknown"
    assert g.snapshot()["pressure"] and not g.snapshot()["fresh"]


def test_one_worker_and_no_unscoped_cold_swap():
    g=Governor();sample(g,COLD_MIB);sample(g,COLD_MIB)
    assert g.consider("zero_two")=="no_turn"
    entered=threading.Event();release=threading.Event();done=threading.Event()
    calls=[]
    def send(v,t):
        calls.append((v,t));entered.set();release.wait(2);done.set()
        return {"status":"resource_deferred"}
    try:
        assert g.request("zero_two",9,send)=="admit"
        assert entered.wait(1)
        assert g.request("zero_two",10,send)=="busy"
        assert not g.allow_prepare("qiqi",9)
    finally:release.set()
    assert done.wait(1)
    deadline=time.monotonic()+1
    while g.snapshot()["optional_inflight"] and time.monotonic()<deadline:time.sleep(.005)
    assert not g.snapshot()["optional_inflight"]
    assert g.request("zero_two",9,send)=="duplicate"
    assert calls==[("zero_two",9)]


def test_server_capability_and_playback_required():
    g=Governor()
    sample(g,COLD_MIB,guard=False);sample(g,COLD_MIB,guard=False)
    assert g.request("zero_two",1,lambda *a:None)=="unsupported"
    sample(g,COLD_MIB,busy=True)
    assert g.request("zero_two",1,lambda *a:None)=="busy"
    assert not g.allow_prepare("qiqi",1)
    assert g.request("unknown",1,lambda *a:None)=="unknown_voice"


def test_load_invalidates_old_headroom_and_residency():
    g=Governor();sample(g,COLD_MIB);sample(g,COLD_MIB)
    assert g.request("zero_two",1,lambda *a:{"status":"loaded"})=="admit"
    deadline=time.monotonic()+1
    while g.snapshot()["optional_inflight"] and time.monotonic()<deadline:time.sleep(.005)
    assert not g.snapshot()["fresh"]
    assert g.consider("qiqi")=="unknown"


def test_actual_free_is_conservative_minimum():
    g=Governor()
    g.observe({"free_mib":2500},{"cuda_free_mb":700})
    assert g.snapshot()["free_mib"]==700 and g.snapshot()["pressure"]


def test_slow_poll_and_pause_restart_hysteresis():
    now = [5.]
    g = Governor(clock=lambda: now[0])
    sample(g, COLD_MIB)
    sample(g, COLD_MIB)
    assert not g.snapshot()["pressure"]
    now[0]+=FRESH_SECONDS+1
    assert g.snapshot()["gpu"] == {}
    sample(g, COLD_MIB)
    assert g.snapshot()["pressure"] and not g.snapshot()["cold_preload_ready"]
    g.observe({"free_mib": COLD_MIB}, {"cuda_free_mb": COLD_MIB}, sampled_at=now[0]+1)
    assert not g.snapshot()["fresh"]
    g.observe({"free_mib": COLD_MIB}, {"cuda_free_mb": COLD_MIB}, sampled_at=now[0]-FRESH_SECONDS-1)
    assert not g.snapshot()["fresh"]
    g.observe({"free_mib": COLD_MIB}, {"cuda_free_mb": COLD_MIB}, sampled_at=now[0]-.8)
    info=g.snapshot()
    assert info["sample_age_s"]==.8 and info["sample_sequence"]==4


def test_native_ggml_health_telemetry_admits_resident_voices():
    g = Governor()
    native_health = {
        "ok": True,
        "ready": True,
        "status": "ok",
        "engine": "starlight-gsv2-ggml",
        "voices_loaded": ["qiqi", "zero_two"],
    }
    gpu = {"free_mib": 4800, "total_mib": 6144, "used_mib": 1344, "util_pct": 5}
    g.observe(gpu, native_health)
    g.observe(gpu, native_health)
    snap = g.snapshot()
    assert snap["fresh"] and not snap["pressure"] and snap["free_mib"] == 4800
    assert snap["resident"] == ["qiqi", "zero_two"]
    assert g.consider("moonlight") == "resident"
    assert g.consider("zero_two") == "resident"
    assert g.allow_prepare("moonlight", 1) is True
