"""F8 must show ASR results before reply generation."""
import time
from engines.voice.tui4.pages import stt as mod

def page():
    cls=next(v for v in vars(mod).values() if isinstance(v,type) and v.__module__==mod.__name__ and hasattr(v,"_monitor_tick"))
    return cls()

def test_final_before_llm_and_no_duplicate(monkeypatch):
    t=time.time()
    stats={"live_asr":{"active":True,"partial_count":1,"last_partial":"hello world",
                       "last_committed":"hello","last_provisional":"world"},
           "command_buffer":{"recording":True},"capture":{"rms":.03}}
    ev=[{"event":"STTFinal","timestamp":t,"data":{"transcript":"hello world","asr_ms":36}},
        {"event":"VoiceLoopComplete","timestamp":t+.1,"data":{"transcript":"hello world"}}]
    vals={"stats":stats,"asr_up":True,"core_up":True,"timeline":{"timeline":ev}}
    monkeypatch.setattr(mod.STORE,"get",lambda key,default=None:vals.get(key,default))
    monkeypatch.setattr(mod.STORE,"age",lambda k:.1)
    p=page();p._monitor_tick();p._monitor_tick()
    assert p._st.committed=="hello" and p._st.provisional=="world"
    assert len(p._st.finals)==1 and p._st.finals[0][0]=="hello world"
    ev.append({"event":"STTFinal","timestamp":t+1,"data":{"transcript":"hello world","asr_ms":41}})
    p._monitor_tick()
    assert len(p._st.finals)==2
    p._cleared_through=t+2
    p._st.finals.clear();p._seen_finals.clear()
    p._monitor_tick()
    assert not p._st.finals

def test_stale_telemetry_not_live(monkeypatch):
    vals={"stats":{"live_asr":{"active":True,"last_partial":"stale","partial_count":1}},
          "asr_up":True,"core_up":True}
    monkeypatch.setattr(mod.STORE,"get",lambda k,default=None:vals.get(k,default))
    monkeypatch.setattr(mod.STORE,"age",lambda k:10.)
    p=page();p._monitor_tick()
    assert not p._st.connected and not p._st.partial
