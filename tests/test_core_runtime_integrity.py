import asyncio
from core.event_bus import EventBus,SystemStatus,ASRFinal,TAG_ASR_FINAL,TAG_SYSTEM_STATUS
from core import toggles

def test_event_bus_nested_publish_and_preloop_subscriber():
    b=EventBus()
    observed=[]
    async def cb(event):
        await b.publish(SystemStatus(msg="ready"))
    b.subscribe(TAG_ASR_FINAL,cb)
    b.subscribe(TAG_SYSTEM_STATUS,lambda ev:observed.append(ev.msg))
    asyncio.run(asyncio.wait_for(b.publish(ASRFinal(text="test")),timeout=1))
    assert observed==["ready"]
    assert b.metrics()["events_delivered"]==2

def test_toggle_registration_requires_no_nested_loop(monkeypatch):
    monkeypatch.setattr(toggles,"_reload_hooks",{})
    cb=lambda value: None
    async def run():
        toggles.on_toggle("local",cb)
    asyncio.run(run())
    assert toggles._reload_hooks["local"]==[cb]
