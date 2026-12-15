"""Fake driver and process tables. No host GPU, memory allocation or microphone."""
import json
from types import SimpleNamespace
import pytest
import gpu_telemetry as g
import gpu_admission as a


@pytest.mark.parametrize("used", [4000, 4320])
def test_driver_reservation_is_never_double_counted(used):
    m = g._Memory(total=6144*g._MIB,reserved=320*g._MIB,free=1824*g._MIB,used=used*g._MIB)
    r=g._memory(m,g._Utilization(88,76))
    assert r["used_mib"]==4000 and r["free_mib"]==1824
    assert r["reserved_mib"]==320 and r["util_pct"]==88
    m.free-=1
    assert g._memory(m,g._Utilization())["free_mib"]==1823
    with pytest.raises(ValueError): g._memory(m,g._Utilization(101,2))
    m.used=1
    with pytest.raises(ValueError): g._memory(m,g._Utilization())


def test_single_monitor_sample_only_publishes_roles(monkeypatch):
    rows={345:1000.,456:1200.,567:800.,789:11.}
    fake=SimpleNamespace(device=lambda:{"used_mib":3020},processes=lambda:rows)
    monkeypatch.setattr(g,"_get",lambda:fake)
    monkeypatch.setattr(g,"_category",{345:"asr",456:"llm",567:"tts",789:"other"}.__getitem__)
    monkeypatch.setattr(a.subprocess,"check_output",lambda *a,**k:pytest.fail("extra process"))
    stats=a.gpu_sample()
    assert stats["parts"]==[("llm",1200),("asr",1000),("tts",800),("other",11)]
    assert "345" not in json.dumps(stats)
    rows[345]=4000
    assert "parts" not in a.gpu_sample()
    def denied():
        raise OSError()
    fake.processes=denied
    assert a.gpu_sample()=={"source":"nvml","used_mib":3020}


def test_process_is_local_bounded_and_expires(monkeypatch):
    now=[11.]
    pid=[901]
    calls=[]
    def observe(wanted):
        calls.append(wanted)
        return {901:1400,902:55}
    monkeypatch.setattr(g,"_get",lambda:SimpleNamespace(processes=observe))
    monkeypatch.setattr(g,"_cached_process",None)
    monkeypatch.setattr(g,"time",SimpleNamespace(monotonic=lambda:now[0]))
    monkeypatch.setattr(g,"os",SimpleNamespace(getpid=lambda:pid[0]))
    assert g.own_process()["process_mib"]==1400
    now[0]+=.6
    assert g.own_process()["process_age_s"]==.6
    pid[0]=902
    assert g.own_process()["process_mib"]==55
    now[0]+=1
    assert g.own_process()["process_age_s"]==0
    pid[0]=900
    assert g.own_process()["process_mib"] is None
    assert calls==[{901},{902},{902},{900}]


@pytest.mark.parametrize("data,ok",[("3000,1200,6144,12",True),("100,7000,6144,12",False),
                                     ("200,4,6144,1\\n300,6,6144,2",False),("n/a",False)])
def test_fallback_declines_ambiguous_hardware(monkeypatch,data,ok):
    monkeypatch.setattr(g,"resource_sample",lambda:None)
    monkeypatch.setattr(a.subprocess,"check_output",lambda *args,**kw:data)
    row=a.gpu_sample()
    assert bool(row)==ok
    if ok:assert row["source"]=="nvidia-smi" and row["free_mib"]==1200
