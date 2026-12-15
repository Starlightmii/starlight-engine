"""Regression checks for actual KV cache type and explicit stability cap."""
import vram_budget as vb
import json
from unittest.mock import patch

def test_live_metadata_uses_same_cache_type_price(monkeypatch):
    monkeypatch.setattr(vb,"llm_running",lambda:True)
    monkeypatch.setattr(vb,"_llm_metadata",lambda:(42,256))
    monkeypatch.setattr(vb,"_policy_mb",lambda:vb.ASR_MB+vb.TTS_VOICE_MB+vb.LLM_BASE_MB+250)
    monkeypatch.setattr(vb,"context_limit",lambda:16384)
    b=vb.budget(1,asr=True)
    expected=max(vb.CTX_MIN,min(vb.CTX_BASE,int(250*2**20/vb.kv_bytes_per_token(42,256))))
    assert b["ctx_tokens"]==expected

def test_context_cap_is_respected(monkeypatch):
    monkeypatch.setattr(vb,"llm_running",lambda:False)
    monkeypatch.setattr(vb,"_policy_mb",lambda:9000)
    monkeypatch.setattr(vb,"context_limit",lambda:8192)
    assert vb.budget(1,asr=True)["ctx_tokens"]==8192

def test_cache_parser_ignores_comments(tmp_path):
    p=tmp_path/"unit.service"
    p.write_text("# old -ctk q4_0 -ctv q4_0\nExecStart=llama-server -ctk q8_0 -ctv q8_0\n")
    assert vb.kv_type_from_unit(str(p))==("q8_0","q8_0")
