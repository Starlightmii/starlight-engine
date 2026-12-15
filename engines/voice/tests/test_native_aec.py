"""Opt-in route, private manifest and playback ownership tests."""
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace
import pytest
sys.path.insert(0,str(Path(__file__).resolve().parents[2]/"audio"))
import native_aec as A

@pytest.fixture
def runtime(monkeypatch,tmp_path):
    tmp_path.chmod(0o700)
    monkeypatch.setenv("XDG_RUNTIME_DIR",str(tmp_path))
    monkeypatch.setenv(A.FLAG,"1")
    return tmp_path

def manifest(route):
    return {"token":route.token,"source":route.source,"sink":route.sink,
            "owner_pid":os.getpid(),"owner_start":A._identity(os.getpid()),
            "sidecar_pid":os.getpid(),"sidecar_start":A._identity(os.getpid())}

def write(row):
    p=A._directory()/"route.json"
    p.write_text(json.dumps(row));p.chmod(0o600)
    return p

def test_disabled_and_missing_manifest(runtime,monkeypatch):
    assert A.playback_target() is None
    r=A.NativeRoute("fixture.mic");write(manifest(r))
    assert A.playback_target()==r.sink
    monkeypatch.delenv(A.FLAG)
    assert A.playback_target() is None

def test_stale_or_forged_route_rejected(runtime):
    r=A.NativeRoute("fixture.mic");row=manifest(r)
    p=write({**row,"sidecar_start":"stale"})
    assert A.playback_target() is None
    write({**row,"sink":"unrelated.sink"})
    assert A.playback_target() is None
    write(row);p.chmod(0o644)
    assert A.playback_target() is None
    p.unlink()
    target=runtime/"other";target.write_text(json.dumps(row));target.chmod(0o600)
    p.symlink_to(target)
    assert A.playback_target() is None

def test_non_monitor_required():
    for source in ("fixture.monitor","bad name","starlight aec","",None):
        with pytest.raises(ValueError):A.NativeRoute(source)

def test_ready_only_published_and_matching_cleanup(runtime):
    r=A.NativeRoute("fixture.mic");r.folder=A._directory()
    with pytest.raises(RuntimeError):r.activate()
    assert A.playback_target() is None
    r.child=SimpleNamespace(pid=os.getpid(),poll=lambda:None,terminate=lambda:None,wait=lambda timeout:0)
    r.activate()
    assert A.playback_target()==r.sink and r.active()
    r.close()
    assert A.playback_target() is None and not r.active()

def test_graph_failure_never_publishes_and_releases_lock(runtime,monkeypatch):
    monkeypatch.setattr(A,"_defaults",lambda:("fixture.mic","fixture.sink"))
    monkeypatch.setattr(A,"_names",lambda kind:{"fixture.mic"} if kind=="sources" else {"fixture.sink"})
    monkeypatch.setattr(A,"binary",lambda:runtime/"missing")
    for _ in range(2):
        r=A.NativeRoute("fixture.mic")
        with pytest.raises(RuntimeError,match="not built"):r.start()
        assert r.lockfd is None and not r.active() and A.playback_target() is None

def test_playback_explicit_target_only_when_enabled(runtime,monkeypatch):
    sys.path.insert(0,str(Path(__file__).resolve().parents[2]/"tts"))
    import playback
    calls=[]
    monkeypatch.setattr(playback.subprocess,"Popen",lambda argv,**kw:calls.append(argv))
    r=A.NativeRoute("fixture.mic");write(manifest(r))
    playback._paplay("fixture.wav")
    prefix=["paplay","--client-name=Starlight TTS","--stream-name=starlight.tts.reference.v1"]
    assert calls[-1]==prefix+["--device="+r.sink,"fixture.wav"]
    monkeypatch.delenv(A.FLAG)
    playback._paplay("fixture.wav")
    assert calls[-1]==prefix+["fixture.wav"]


def test_native_graph_watchdog_detects_disconnected_master(runtime,monkeypatch):
    r=A.NativeRoute("fixture.mic",master_sink="fixture.sink")
    r.published=True
    r.child=SimpleNamespace(poll=lambda:None)
    monkeypatch.setattr(A,"_names",lambda kind:{r.source} if kind=="sources" else {r.sink})
    monkeypatch.setattr(A,"_links",lambda:{("fixture.mic",r.capture_node),(r.playback_node,"fixture.sink")})
    assert r.graph_ready()
    monkeypatch.setattr(A,"_links",lambda:{("fixture.mic",r.capture_node)})
    assert not r.graph_ready()
