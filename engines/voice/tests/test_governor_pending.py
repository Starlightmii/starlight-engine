import vram_budget as v

def test_pending_context_is_not_restarted_while_busy(monkeypatch):
    state={"voices":1,"ctx":8192,"applied_ctx":16384,"last_budget_probe":100,"last_applied_probe":100}
    monkeypatch.setattr(v,"STATE",state)
    monkeypatch.setattr(v.time,"monotonic",lambda:100)
    monkeypatch.setattr(v,"_llm_idle_s",lambda:120)
    monkeypatch.setattr(v,"_slots_idle",lambda:False)
    monkeypatch.setattr(v,"_restart_llm",lambda: (_ for _ in ()).throw(AssertionError("busy")))
    assert v.reconcile(1) is None
    monkeypatch.setattr(v,"_slots_idle",lambda:True)
    monkeypatch.setattr(v,"_restart_llm",lambda:True)
    assert v.reconcile(1)["applied"]=="restart_requested"

def test_failed_context_write_is_not_committed(monkeypatch):
    monkeypatch.setattr(v,"STATE",{"voices":-1,"ctx":None})
    monkeypatch.setattr(v,"applied_context",lambda:16384)
    monkeypatch.setattr(v,"budget",lambda voices:{"ctx_tokens":8192,"asr":True})
    monkeypatch.setattr(v,"write_env",lambda ctx:False)
    assert v.reconcile(1) is None
    assert v.STATE["ctx"] is None and v.STATE["write_failed"]

def test_atomic_env(monkeypatch,tmp_path):
    path=tmp_path/"ctx.env"
    monkeypatch.setattr(v,"ENV_FILE",str(path))
    assert v.write_env(8192)
    assert path.read_text()=="LLAMA_ARG_CTX_SIZE=8192\n"
    assert list(tmp_path.iterdir())==[path]


def test_manual_context_override_disables_governor(monkeypatch):
    from types import SimpleNamespace
    monkeypatch.setattr(v,"_MANAGED_CHECK",{"at":-1000.0,"allowed":False})
    cmd="ActiveState=active\nExecStart=/usr/bin/llama-server -c 32768\nEnvironmentFiles="+str(v.ENV_FILE)
    monkeypatch.setattr(v.subprocess,"run",lambda *a,**k:SimpleNamespace(stdout=cmd))
    assert v.managed_context_allowed() is False


def test_environment_managed_context_allowed(monkeypatch):
    from types import SimpleNamespace
    monkeypatch.setattr(v,"_MANAGED_CHECK",{"at":-1000.0,"allowed":False})
    cmd="ActiveState=active\nExecStart=/usr/bin/llama-server -np 1\nEnvironmentFiles="+str(v.ENV_FILE)
    monkeypatch.setattr(v.subprocess,"run",lambda *a,**k:SimpleNamespace(stdout=cmd))
    assert v.managed_context_allowed() is True
