from pathlib import Path
import sys
import pytest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"scripts"))
import storage_guard as S

def test_low_root_space_blocks_bulk_write(monkeypatch,tmp_path):
    monkeypatch.setattr(S,"free_bytes",lambda path:5*S.GIB)
    target=tmp_path/"new"/"model"
    with pytest.raises(RuntimeError,match="root free"):
        S.require_space(target,1*S.GIB)
    assert not target.exists()

def test_capacity_guard_never_creates_destination(monkeypatch,tmp_path):
    monkeypatch.setattr(S,"free_bytes",lambda path:30*S.GIB)
    target=tmp_path/"missing"/"file"
    assert S.require_space(target,1*S.GIB)["root_reserve_bytes"]==8*S.GIB
    assert not target.exists()
