"""Test encrypted response recovery and the pre-dispatch admission fence."""
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys

import pytest
import durable_chat_receipts as D
from chat_receipts import Receipts

def test_exact_reply_recovered_after_restart(tmp_path):
    pytest.importorskip("cryptography")
    index=tmp_path/"old.json"
    ident="a"*32
    original={"status":"ok","response":"TEST_PRIVATE_ANSWER_942","agent":{"outcome":"completed","task_id":"b"*12}}
    c=D.DurableReceipts(index=index)
    assert c.ok and c.cipher is not None
    assert c.reserve(ident)=="accepted"
    c.finish(ident,200,original)
    c.close()
    for p in (c.path,c.folder/"response.key"):
        assert p.stat().st_mode&0o777==0o600
        assert b"TEST_PRIVATE_ANSWER_942" not in p.read_bytes()
    restored=D.DurableReceipts(index=index)
    assert restored.reserve(ident)=="duplicate"
    assert restored.lookup(ident)["result"]==original
    restored.close()

def test_killed_process_leaves_uncertain_fence(tmp_path):
    index=tmp_path/"old.json"
    module=Path(D.__file__).parent
    code="from durable_chat_receipts import DurableReceipts; import os,sys; c=DurableReceipts(index=sys.argv[1]); assert c.reserve('a'*32)=='accepted'; os._exit(23)"
    p=subprocess.run([sys.executable,"-c",code,str(index)],env={**os.environ,"PYTHONPATH":str(module)},timeout=10)
    assert p.returncode==23
    c=D.DurableReceipts(index=index)
    assert c.lookup("a"*32)["request_state"]=="interrupted"
    assert c.reserve("a"*32)=="duplicate"
    c.close()

def test_reply_expiry_preserves_id_fence(tmp_path,monkeypatch):
    clock=[100000.]
    monkeypatch.setattr(D,"REPLY_TTL",10)
    monkeypatch.setattr(D,"ID_TTL",100)
    c=D.DurableReceipts(index=tmp_path/"old.json",wall_clock=lambda:clock[0])
    ident="a"*32
    assert c.reserve(ident)=="accepted"
    c.finish(ident,200,{"response":"done","agent":{"outcome":"completed"}})
    clock[0]+=11
    assert c.lookup(ident)["request_state"]=="finished_metadata"
    assert c.reserve(ident)=="duplicate"
    clock[0]+=100
    assert c.lookup(ident) is None
    assert c.reserve(ident)=="accepted"
    c.close()

def test_old_index_migrated_without_overwrite(tmp_path):
    p=tmp_path/"old.json"; old=Receipts(index=p)
    assert old.reserve("a"*32)=="accepted"
    assert old.reserve("b"*32)=="accepted"
    old.finish("b"*32,200,{"response":"old","agent":{"outcome":"completed"}})
    original=p.read_bytes()
    c=D.DurableReceipts(index=p)
    assert c.reserve("a"*32)=="duplicate"
    assert c.lookup("a"*32)["request_state"]=="interrupted"
    assert c.lookup("b"*32)["request_state"]=="finished_metadata"
    assert p.read_bytes()==original
    c.close()

def test_second_writer_fails_closed_and_missing_key_keeps_metadata(tmp_path):
    p=tmp_path/"old.json";c=D.DurableReceipts(index=p)
    assert c.reserve("a"*32)=="accepted"
    other=D.DurableReceipts(index=p)
    assert not other.ok and other.reserve("b"*32)=="unavailable"
    c.finish("a"*32,200,{"response":"private","agent":{"outcome":"completed"}})
    c.close()
    key=c.folder/"response.key"
    if key.exists():key.unlink()
    restored=D.DurableReceipts(index=p)
    assert restored.reserve("a"*32)=="duplicate"
    assert restored.lookup("a"*32)["request_state"]=="finished_metadata"
    restored.close()

def test_body_budget_evicts_only_response_not_admission(tmp_path,monkeypatch):
    pytest.importorskip("cryptography")
    monkeypatch.setattr(D,"MAX_BODY_BYTES",200)
    c=D.DurableReceipts(index=tmp_path/"old.json")
    for i in "ab":
        assert c.reserve(i*32)=="accepted"
        c.finish(i*32,200,{"response":"x"*85,"agent":{"outcome":"completed"}})
    c.close()
    c=D.DurableReceipts(index=tmp_path/"old.json")
    assert c.lookup("a"*32)["request_state"]=="finished_metadata"
    assert c.lookup("b"*32)["request_state"]=="finished"
    assert c.reserve("a"*32)=="duplicate"
    c.close()
