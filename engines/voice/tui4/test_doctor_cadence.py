"""Doctor scheduling/painting contracts, without actual service probes."""
import time
from .pages import doctor as D

def row(name="engine"):
    return {"name":name,"level":"ok","msg":"ready","src":"fixture","detail":"",
            "unit":"","flags":set(),"t":time.time()}

def test_single_flight_for_all_refresh_sources(monkeypatch):
    page=D.DoctorPage()
    starts=[]
    monkeypatch.setattr(page,"_recheck_worker",lambda:starts.append("start"))
    monkeypatch.setattr(page,"_visible",lambda:True)
    monkeypatch.delenv("TUI4_FROZEN",raising=False)
    page.tick_refresh()
    page.recheck()
    page.action_recheck()
    page.tick_refresh()
    assert starts==["start"] and page._sweeping
    page._sweep_done()
    assert not page._sweeping
    page.recheck()
    assert starts==["start","start"]

def test_hidden_cadence_and_visible_immediate_refresh(monkeypatch):
    page=D.DoctorPage()
    clock=[100.]
    monkeypatch.setattr(D.time,"monotonic",lambda:clock[0])
    page._last_sweep_at=100.
    monkeypatch.delenv("TUI4_FROZEN",raising=False)
    visibility=[False]
    monkeypatch.setattr(page,"_visible",lambda:visibility[0])
    starts=[]
    monkeypatch.setattr(page,"_recheck_worker",lambda:starts.append(clock[0]))
    for t in (105.,110.,125.,129.):
        clock[0]=t
        page.tick_refresh()
    assert not starts
    clock[0]=130.
    page.tick_refresh()
    page._sweep_done()
    assert starts==[130.]
    visibility[0]=True
    clock[0]=131.
    page.tick_refresh()
    assert starts==[130.,131.]

def test_partial_only_paints_before_first_complete_sweep(monkeypatch):
    page=D.DoctorPage()
    monkeypatch.delenv("TUI4_FROZEN",raising=False)
    visibility=[False]
    monkeypatch.setattr(page,"_visible",lambda:visibility[0])
    paints=[]
    monkeypatch.setattr(page,"_paint",lambda:paints.append(len(page._rows)))
    page._commit_final([row("engine"),row("asr")],[],{})
    assert len(page._rows)==2 and not paints
    page._commit([row("engine")],partial=True)
    assert len(page._rows)==2 and not paints
    page._commit_final([row("engine"),row("asr"),row("tts")],[],{})
    assert len(page._rows)==3 and not paints
    visibility[0]=True
    monkeypatch.setattr(page,"_recheck_worker",lambda:None)
    page.on_show()
    assert paints==[3] and page._sweeping
    page._commit([row("engine")],partial=True)
    assert paints==[3] and len(page._rows)==3

def test_first_progress_and_selection_survive_refresh_and_late_results(monkeypatch):
    page = D.DoctorPage()
    monkeypatch.setattr(page, "_visible", lambda: True)
    monkeypatch.setattr(page, "_paint", lambda: None)
    monkeypatch.setenv("TUI4_FROZEN", "1")
    page._commit([row("one")], partial=True)
    assert [r["name"] for r in page._rows] == ["one"]
    page._commit_final([row("one"), row("two")], [], {})
    page._cursor, page._navigated = 1, True
    page._commit([row("fast")], partial=True)
    assert page._rows[page._cursor]["name"] == "two"
    page._commit_final([row("three"), row("two"), row("one")], [], {})
    assert page._rows[page._cursor]["name"] == "two"
    page.services_changed()
    page._commit_final([row("outdated")], [], {})
    assert page._rows[page._cursor]["name"] == "two"
    page._last_sweep_at = page._changed_at + .1
    page._commit_final([row("updated")], [], {})
    assert page._rows[0]["name"] == "updated"

def test_progressive_probe_publications_are_bounded(monkeypatch):
    # A burst of 14 fast probes should cause at most an initial and a final
    # publication, rather than 14 table reconstructions.
    page=D.DoctorPage()
    class Widget:
        app=object()
        _units={}
        _commit=object()
        _commit_final=object()
        _sysmon_alerts=lambda self:[]
        _unit_exists=lambda self,u:True
    page=Widget()
    monkeypatch.setattr(D,"CHECKS",[(str(i),lambda:("ok","ok","fixture","","")) for i in range(14)])
    monkeypatch.setattr(D.time,"monotonic",lambda:1.)
    publications=[]
    monkeypatch.setattr(D,"call_ui",lambda app,fn,*a,**k:publications.append((fn,a,k)))
    D.DoctorPage._sweep(page)
    assert len(publications)==2
    assert publications[0][0] is page._commit and publications[0][2]=={"partial":True}
    assert publications[-1][0] is page._commit_final and len(publications[-1][1][0])==14
