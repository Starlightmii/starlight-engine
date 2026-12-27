"""Lifecycle, privacy and recovery tests using synthetic owner directories."""
import json
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import pytest

import hybrid_memory as hm
import memory_consolidator as mc
from test_hybrid_memory import turn, vault_note, write_archive, fake_llm


def session(tmp_path):
    return write_archive(tmp_path/"samples.jsonl", [turn("Discuss a cat.", "Nova.", ts=10.)])


def test_watcher_uses_last_success_and_recovers_after_failure(monkeypatch):
    mc.note_activity(0)
    hm.set_state("vault_synced_ts", 10)
    monkeypatch.setattr(mc, "_archive_mtime", lambda: 0)
    monkeypatch.setattr(hm, "sync_vault", lambda: pytest.fail("nightly job already synced"))
    outcomes = iter([{"ok":False}, {"ok":True,"consolidated":True}])
    monkeypatch.setattr(mc, "consolidate_once", lambda **kw: next(outcomes))
    cycle=lambda stamp:mc._idle_cycle(idle_seconds=150,auto_sync=True,now=stamp)
    assert cycle(50)["reason"]=="busy"
    assert cycle(151)=={"ok":False}
    assert cycle(152)["reason"]=="backoff"
    assert cycle(152+mc.RETRY_BACKOFF_S)["consolidated"]


def test_watcher_honors_busy_then_runs_real_background_tick(tmp_path,monkeypatch):
    monkeypatch.setenv("STARLIGHT_CONSOLIDATOR_AUTO","1")
    path=session(tmp_path)
    monkeypatch.setenv("STARLIGHT_MEMORY_ARCHIVE",str(path))
    called=threading.Event()
    def model(*a,**kw):
        called.set()
        return fake_llm(*a,**kw)
    monkeypatch.setattr(mc,"default_llm",model)
    def broken():
        raise RuntimeError("unavailable")
    monkeypatch.setattr(mc,"_BUSY_FN",broken)
    assert mc._idle_cycle(idle_seconds=0,auto_sync=False)["reason"]=="busy"
    assert not called.is_set()
    thread=mc.start_background(busy_fn=lambda:False,auto_sync=False,preload=False,interval=1,idle_seconds=0)
    try:
        assert thread.is_alive() and mc.start_background() is thread
        assert called.wait(4)
    finally:
        mc.reset_for_tests()
    assert not thread.is_alive()
    assert hm.stats()["episodes"]==1
    assert hm.get_state("consolidator_offset")==str(path.stat().st_size)


def test_concurrent_process_cannot_index_or_claim_same_offset(tmp_path):
    path=session(tmp_path)
    program="""import hybrid_memory as h, memory_consolidator as m, sys
assert h.sync_vault()['reason']=='busy'
r=m.consolidate_once(archive=sys.argv[1],force=True,llm=lambda *a,**k:None)
assert r['pending'] and r['reason']=='busy',r
"""
    with hm.maintenance_lock() as locked:
        assert locked
        subprocess.run([sys.executable,"-c",program,str(path)],timeout=10,check=True)
    assert mc.consolidate_once(force=True,archive=path,llm=fake_llm)["consolidated"]
    assert not mc.consolidate_once(force=True,archive=path,llm=fake_llm)["consolidated"]


def test_recheck_foreground_after_expensive_index(monkeypatch):
    states=iter([False,True])
    monkeypatch.setattr(mc,"_BUSY_FN",lambda:next(states))
    monkeypatch.setattr(hm,"sync_vault",lambda:{"ok":True})
    monkeypatch.setattr(mc,"consolidate_once",lambda **kw:pytest.fail("busy"))
    assert mc._idle_cycle(idle_seconds=0,auto_sync=True)["reason"]=="busy"


def test_partial_index_privacy_only_and_restore_same_content():
    path=vault_note(hm.vault_root(),"Wiki/Concepts/a.md","---\nprivate: false\n---\n# Nova\nAster.")
    vault_note(hm.vault_root(),"Wiki/Concepts/b.md","# Tree\nLeaf.")
    assert hm.sync_vault(embed=False)["indexed"]==2
    assert hm.recall("Aster",cloud=True)
    initial=hm.get_state("vault_synced_ts")
    path.write_text("# Nova\nAster.")
    change=hm.sync_vault(embed=False,max_files=1)
    assert change["updated"]==1 and change["superseded"]==0
    assert hm.get_state("vault_synced_ts")==initial
    assert not hm.recall("Aster",cloud=True) and hm.recall("Leaf")
    path.unlink()
    assert hm.sync_vault(embed=False)["superseded"]==1
    assert hm.sync_vault(embed=False)["superseded"]==0
    path.write_text("# Nova\nAster.")
    assert hm.sync_vault(embed=False)["updated"]==1
    assert hm.recall("Aster")[0]["private"]


def test_private_merges_and_replacements_are_sticky():
    r=hm.add_memory(title="Name",body="Aster.")
    hm.apply_op({"op":"MERGE","target_id":r["id"],"body":"private extra","private":True})
    assert not hm.recall("Aster",cloud=True)
    result=hm.apply_op({"op":"SUPERSEDE","target_id":r["id"],"body":"Nova."})
    assert result["memory"]["private"] and not hm.recall("Nova",cloud=True)
    assert hm.db_path().stat().st_mode & 0o777==0o600
    assert (hm.vault_root()/result["memory"]["markdown_path"]).stat().st_mode & 0o777==0o600


def test_noop_and_unknown_targets_are_never_destructive(tmp_path,monkeypatch):
    first=hm.add_memory(title="A",body="Alpha")
    second=hm.add_memory(title="B",body="Beta")
    for value in [True, first["id"]+.5, "1.0"]:
        assert hm.apply_op({"op":"DROP","target_id":value})["skipped"]
    assert hm.apply_op({"op":"NOOP","target_id":first["id"]})["skipped"]
    monkeypatch.setattr(mc,"_candidate_memories",lambda *a:[first])
    def proposed(*a,**kw):
        return json.dumps({"episode":"One.","ops":[
            {"op":"NOOP","target_id": first["id"]},
            {"op":"DROP","target_id": second["id"]}]})
    assert mc.consolidate_once(archive=session(tmp_path),force=True,llm=proposed)["ok"]
    assert hm.stats()["active_memories"]==2
    assert hm.recent_episodes(cloud=True)==[]


def test_no_silent_loss_when_a_batch_exceeds_prompt_budget(tmp_path):
    path=write_archive(tmp_path/"large",[
        turn(f"Item{k} "+"x"*550,"y"*700,ts=k+10.) for k in range(17)])
    cursor=0
    seen=[]
    while cursor<path.stat().st_size:
        result=mc._read_batch(path,cursor)
        assert result["next_offset"]>cursor
        cursor=result["next_offset"]
        prompt=mc._build_messages(result["turns"],[])[1]["content"]
        for item in result["turns"]:
            mark=item["user"].split()[0]
            assert mark+" " in prompt
            seen.append(mark)
    assert seen==[f"Item{k}" for k in range(17)]


def test_long_record_cannot_stall_read_or_inject_partial_json(tmp_path,monkeypatch):
    monkeypatch.setattr(mc,"MAX_LINE_BYTES",512)
    monkeypatch.setattr(mc,"MAX_READ_BYTES",1024)
    tail=json.dumps(turn("must skip","invalid trailer")).encode()+b"\n"
    path=tmp_path/"oversize"
    path.write_bytes(b"x"*1536+tail+json.dumps(turn("next","valid line")).encode()+b"\n")
    first=mc._read_batch(path,0)
    assert not first["turns"] and first["next_offset"]==1024
    second=mc._read_batch(path,first["next_offset"])
    assert [row["user"] for row in second["turns"]]==["next"]


def test_background_no_nonlocal_sending_or_incomplete_replies(monkeypatch):
    from brain import provider
    remote=SimpleNamespace(name="local",base="https://remote.invalid/v1",
                           request=lambda *a:pytest.fail("private archive left loopback"))
    monkeypatch.setattr(provider,"configured",lambda mode:remote)
    with pytest.raises(mc.ConsolidationError,match="loopback"):
        mc.default_llm([])
    remote.base="http://127.0.0.1:8081/v1"
    remote.request=lambda *a:{"finish_reason":"length","message":{"content":"{}"}}
    with pytest.raises(mc.ConsolidationError,match="Incomplete"):
        mc.default_llm([])


def test_cli_reports_sync_failure_and_keeps_episode_text_out_of_journal(monkeypatch,capsys):
    monkeypatch.setattr(hm,"sync_vault",lambda:{"ok":False,"error":"missing"})
    assert mc.main(["--sync-vault","--json"])==1
    capsys.readouterr()
    monkeypatch.setattr(mc,"consolidate_all",lambda **kw:{"ok":True,"results":[{"episode":"sensitive"}]})
    assert mc.main(["--all"])==0
    assert "sensitive" not in capsys.readouterr().out


@pytest.mark.parametrize("failure", ["missing", "partial", "io"])
def test_vault_failure_does_not_starve_archive(monkeypatch, failure):
    mc.note_activity(0)
    monkeypatch.setattr(mc, "_archive_mtime", lambda: 0)
    attempts = []
    def sync():
        attempts.append(1)
        if len(attempts) > 1:
            return {"ok": True}
        if failure == "io":
            raise OSError("offline")
        return {"ok": False, "unreadable": int(failure == "partial")}
    monkeypatch.setattr(hm, "sync_vault", sync)
    monkeypatch.setattr(mc, "consolidate_once", lambda **kw: {"ok": True, "consolidated": True})
    now = time.time()
    for at in (now, now + 1):
        assert mc._idle_cycle(idle_seconds=0, auto_sync=True, now=at)["consolidated"]
        assert mc.watcher_status()["vault_retry_s"] > 0
        assert mc.watcher_status()["retry_s"] == 0
    assert len(attempts) == 1
    assert mc._idle_cycle(idle_seconds=0, auto_sync=True, now=now + 181)["consolidated"]
    assert len(attempts) == 2
    assert mc.watcher_status()["vault_retry_s"] == 0


def test_unreadable_note_is_kept_local_without_claiming_success():
    path = vault_note(hm.vault_root(), "Wiki/Concepts/solo.md", "---\nprivate: false\n---\n# Nova\nAster.")
    assert hm.sync_vault(embed=False)["ok"]
    old = hm.get_state("vault_synced_ts")
    assert hm.recall("Aster", cloud=True)
    path.write_bytes(b"")
    report = hm.sync_vault(embed=False)
    assert not report["ok"] and report["unreadable"] == 1
    assert report["superseded"] == 0 and hm.get_state("vault_synced_ts") == old
    assert hm.recall("Aster") and not hm.recall("Aster", cloud=True)
