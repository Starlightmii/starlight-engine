"""Real filesystem tests for generic authorized owner file operations."""
import hashlib
import os
from pathlib import Path
import stat

import pytest

from brain import workspace
from desktop import host_files as H


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))


def test_absolute_and_relative_utf8_files_round_trip(tmp_path):
    target = tmp_path / "host" / "source.py"
    text = "print('Moonlight ★')\n"
    written = H.write(str(target), text)
    assert written["path"] == str(target) and written["verified"]
    assert written["written"] == len(text.encode())
    assert written["sha256"] == hashlib.sha256(text.encode()).hexdigest()
    read = H.read(str(target))
    assert read["content"] == text and read["sha256"] == written["sha256"]
    H.write("relative.py", text)
    assert (workspace.root() / "relative.py").read_text() == text
    assert H.path("~") == Path.home().resolve()


def test_write_never_overwrites_existing_file_or_dangling_link(tmp_path):
    target = tmp_path / "existing"
    target.write_text("owner edits")
    before = target.stat().st_ino
    with pytest.raises(ValueError, match="already exists"):
        H.write(str(target), "replacement")
    assert target.read_text() == "owner edits" and target.stat().st_ino == before
    link = tmp_path / "dangling"
    link.symlink_to(tmp_path / "missing")
    with pytest.raises(ValueError, match="already exists"):
        H.write(str(link), "replacement")
    assert link.is_symlink() and not (tmp_path / "missing").exists()


def test_file_appearing_during_write_is_preserved(tmp_path, monkeypatch):
    target = tmp_path / "new.txt"
    original = H._stage
    def stage(*args, **kwargs):
        temporary = original(*args, **kwargs)
        target.write_text("concurrent owner file")
        return temporary
    monkeypatch.setattr(H, "_stage", stage)
    with pytest.raises(H.FileConflict):
        H.write(str(target), "assistant file")
    assert target.read_text() == "concurrent owner file"
    assert not list(tmp_path.glob(".starlight-edit-*"))


def test_exact_edit_preserves_mode_and_matches_hash(tmp_path):
    target = tmp_path / "script.py"
    target.write_text("answer = 1\n")
    target.chmod(0o750)
    before = H.read(str(target))
    result = H.edit(str(target), "answer = 1", "answer = 2", before["sha256"])
    assert result["edited"] and result["verified"]
    assert target.read_text() == "answer = 2\n"
    assert stat.S_IMODE(target.stat().st_mode) == 0o750
    assert result["sha256"] == hashlib.sha256(target.read_bytes()).hexdigest()
    assert not list(tmp_path.glob(".starlight-edit-*"))


def test_edit_preserves_supported_extended_metadata(tmp_path):
    target = tmp_path / "file.txt"
    target.write_text("old")
    try:
        os.setxattr(target, "user.starlight-test", b"preserve me")
    except OSError:
        pytest.skip("Filesystem does not support user xattrs")
    H.edit(str(target), "old", "new")
    assert os.getxattr(target, "user.starlight-test") == b"preserve me"


def test_edit_does_not_add_attributes_from_temporary_file(tmp_path, monkeypatch):
    target = tmp_path / "source"
    target.write_text("old")
    original = H.os.open
    def open_with_attribute(name, flags, *args, **kwargs):
        descriptor = original(name, flags, *args, **kwargs)
        if str(name).startswith(".starlight-edit-") and flags & os.O_CREAT:
            os.setxattr(descriptor, "user.inherited-test", b"not on original")
        return descriptor
    monkeypatch.setattr(H.os, "open", open_with_attribute)
    H.edit(str(target), "old", "new")
    assert "user.inherited-test" not in os.listxattr(target)


@pytest.mark.parametrize("old", ["", "missing", "repeat"])
def test_ambiguous_or_missing_exact_replacement_does_not_change_file(tmp_path, old):
    target = tmp_path / "source"
    target.write_text("repeat repeat")
    before = target.stat().st_ino
    with pytest.raises(ValueError):
        H.edit(str(target), old, "new")
    assert target.read_text() == "repeat repeat" and target.stat().st_ino == before


def test_stale_hash_and_changed_source_do_not_replace_user_edits(tmp_path, monkeypatch):
    target = tmp_path / "source"
    target.write_text("old value")
    with pytest.raises(H.FileConflict, match="source hash"):
        H.edit(str(target), "old", "new", "0" * 64)
    original = H._stage
    def stage(*args, **kwargs):
        temporary = original(*args, **kwargs)
        target.write_text("new owner content")
        return temporary
    monkeypatch.setattr(H, "_stage", stage)
    with pytest.raises(H.FileConflict, match="before edit"):
        H.edit(str(target), "old", "new")
    assert target.read_text() == "new owner content"
    assert not list(tmp_path.glob(".starlight-edit-*"))


def test_change_in_atomic_exchange_window_is_restored(tmp_path, monkeypatch):
    target = tmp_path / "source"
    target.write_text("original")
    original = H._exchange
    calls = []
    def exchange(fd, left, right):
        calls.append(1)
        if len(calls) == 1:
            target.write_text("concurrent owner edit")
        return original(fd, left, right)
    monkeypatch.setattr(H, "_exchange", exchange)
    with pytest.raises(H.FileOutcomeUncertain) as caught:
        H.edit(str(target), "original", "assistant edit")
    assert target.read_text() == "concurrent owner edit"
    assert caught.value.recovery_path is None
    assert len(calls) == 2
    assert not list(tmp_path.glob(".starlight-edit-*"))


def test_change_after_exchange_retains_both_versions(tmp_path, monkeypatch):
    target = tmp_path / "source"
    target.write_text("original")
    original = H._exchange
    def exchange(fd, left, right):
        result = original(fd, left, right)
        target.write_text("owner changed the new file")
        return result
    monkeypatch.setattr(H, "_exchange", exchange)
    with pytest.raises(H.FileOutcomeUncertain) as caught:
        H.edit(str(target), "original", "assistant edit")
    assert target.read_text() == "owner changed the new file"
    assert caught.value.recovery_path
    assert Path(caught.value.recovery_path).read_text() == "original"


def test_symlink_edit_updates_target_without_replacing_link(tmp_path):
    target = tmp_path / "target"
    target.write_text("old")
    link = tmp_path / "link"
    link.symlink_to(target)
    result = H.edit(str(link), "old", "new")
    assert link.is_symlink() and target.read_text() == "new"
    assert result["path"] == str(target)


def test_read_and_write_limits_and_binary_fifo_validation(tmp_path):
    target = tmp_path / "long.txt"
    target.write_text("x" * (H.MAX_RESULT + 1))
    result = H.read(str(target))
    assert result["truncated"] and len(result["content"]) == H.MAX_RESULT
    assert result["bytes"] == H.MAX_RESULT + 1
    with pytest.raises(ValueError, match="limit"):
        H.write(str(tmp_path / "too-large"), "x" * (H.MAX_FILE + 1))
    assert not (tmp_path / "too-large").exists()
    target.write_bytes(b"\xff")
    with pytest.raises(UnicodeError):
        H.read(str(target))
    fifo = tmp_path / "fifo"
    os.mkfifo(fifo)
    with pytest.raises(ValueError, match="regular"):
        H.read(str(fifo))


def test_listing_is_bounded_and_shows_directories(tmp_path):
    folder = tmp_path / "listing"
    folder.mkdir()
    (folder / "subfolder").mkdir()
    (folder / "source.py").write_text("pass")
    assert H.ls(str(folder))["entries"] == ["source.py", "subfolder/"]
    for number in range(105):
        (folder / f"entry-{number}").touch()
    result = H.ls(str(folder))
    assert len(result["entries"]) == H.MAX_ENTRIES and result["truncated"]


def test_atomic_create_eexist_is_known_precommit_and_preserves_owner_file(tmp_path, monkeypatch):
    target = tmp_path / "new-source"
    link = H.os.link
    def competing_link(*args, **kwargs):
        target.write_text("owner won the race")
        return link(*args, **kwargs)
    monkeypatch.setattr(H.os, "link", competing_link)
    with pytest.raises(H.FileConflict) as caught:
        H.write(str(target), "assistant source")
    assert not isinstance(caught.value, H.FileOutcomeUncertain)
    assert target.read_text() == "owner won the race"
    assert not list(tmp_path.glob(".starlight-edit-*"))


def test_write_readback_value_error_is_uncertain_after_actual_creation(tmp_path, monkeypatch):
    target = tmp_path / "created"
    def failed_readback(*args, **kwargs):
        raise ValueError("injected verification failure")
    monkeypatch.setattr(H, "_read_at", failed_readback)
    with pytest.raises(H.FileOutcomeUncertain) as caught:
        H.write(str(target), "source already committed")
    assert target.read_text() == "source already committed"
    assert not isinstance(caught.value, ValueError)
    assert caught.value.execution_uncertain and caught.value.execution_started
    assert caught.value.stage == "post_commit" and caught.value.path == str(target)
    assert caught.value.retry_original is False
    assert isinstance(caught.value.__cause__, ValueError)


@pytest.mark.parametrize("action", ["write", "edit", "rewrite"])
def test_directory_sync_error_after_commit_is_uncertain(tmp_path, monkeypatch, action):
    target = tmp_path / "source"
    if action in ("edit", "rewrite"):
        target.write_text("original")
    fsync = H.os.fsync
    def fail_directory(fd):
        if stat.S_ISDIR(os.fstat(fd).st_mode):
            raise OSError("injected directory sync failure")
        return fsync(fd)
    monkeypatch.setattr(H.os, "fsync", fail_directory)
    with pytest.raises(H.FileOutcomeUncertain) as caught:
        if action == "write":
            H.write(str(target), "replacement")
        elif action == "rewrite":
            H.write(str(target), "replacement", expected_sha256=H.read(str(target))["sha256"])
        else:
            H.edit(str(target), "original", "replacement")
    assert target.read_text() == "replacement"
    assert isinstance(caught.value.__cause__, OSError)
    assert caught.value.error_code == "file_outcome_uncertain"
    if action in ("edit", "rewrite"):
        assert Path(caught.value.recovery_path).read_text() == "original"


def test_whole_file_write_after_read_preserves_mode_owner_and_hash(tmp_path):
    target=tmp_path/"page.html"
    target.write_text("<h1>owner version</h1>\n")
    target.chmod(0o640)
    before=target.stat()
    observed=H.read(str(target))
    source="<!doctype html><title>New page ★</title>\n"
    result=H.write(str(target),source,expected_sha256=observed["sha256"])
    after=target.stat()
    assert target.read_text()==source
    assert result["replaced"] and result["verified"]
    assert result["written"]==result["bytes"]==len(source.encode())
    assert result["sha256"]==hashlib.sha256(source.encode()).hexdigest()
    assert (after.st_uid,after.st_gid,stat.S_IMODE(after.st_mode))==(
        before.st_uid,before.st_gid,0o640)
    assert not list(tmp_path.glob(".starlight-edit-*"))


def test_whole_file_write_preserves_extended_metadata(tmp_path):
    target=tmp_path/"source"
    target.write_text("old")
    try:
        os.setxattr(target,"user.starlight-test",b"preserve replacement metadata")
    except OSError:
        pytest.skip("Filesystem does not support user xattrs")
    source_hash=H.read(str(target))["sha256"]
    H.write(str(target),"entirely new source",expected_sha256=source_hash)
    assert os.getxattr(target,"user.starlight-test")==b"preserve replacement metadata"


def test_whole_file_write_rejects_stale_hash_before_staging(tmp_path,monkeypatch):
    target=tmp_path/"source"
    target.write_text("original")
    observed=H.read(str(target))
    target.write_text("new owner content")
    inode=target.stat().st_ino
    monkeypatch.setattr(H,"_stage",lambda *a,**kw:pytest.fail("stale replacement staged"))
    with pytest.raises(H.FileConflict,match="source hash") as caught:
        H.write(str(target),"assistant source",expected_sha256=observed["sha256"])
    assert not isinstance(caught.value,H.FileOutcomeUncertain)
    assert target.read_text()=="new owner content" and target.stat().st_ino==inode


@pytest.mark.parametrize("before,after",[("","new source"),("old source",""),("","")])
def test_whole_file_write_handles_empty_content(tmp_path,before,after):
    target=tmp_path/"source"
    target.write_text(before)
    target.chmod(0o600)
    observed=H.read(str(target))
    result=H.write(str(target),after,expected_sha256=observed["sha256"])
    assert target.read_text()==after and result["verified"]
    assert result["sha256"]==hashlib.sha256(after.encode()).hexdigest()
    assert result["bytes"]==len(after.encode())
    assert result["replaced"] is (before!=after)
    assert result["written"]==(len(after.encode()) if before!=after else 0)
    assert stat.S_IMODE(target.stat().st_mode)==0o600


def test_whole_file_write_does_not_recreate_deleted_read_target(tmp_path,monkeypatch):
    target=tmp_path/"source"
    target.write_text("original")
    observed=H.read(str(target))
    target.unlink()
    monkeypatch.setattr(H,"_stage",lambda *a,**kw:pytest.fail("deleted target recreated"))
    with pytest.raises(H.FileConflict,match="no longer exists"):
        H.write(str(target),"assistant source",expected_sha256=observed["sha256"])
    assert not target.exists()


@pytest.mark.parametrize("digest",["bad","F"*64,True])
def test_whole_file_write_rejects_invalid_hash_without_creation(tmp_path,digest):
    target=tmp_path/"missing-parent"/"source"
    with pytest.raises(ValueError,match="lowercase SHA-256"):
        H.write(str(target),"source",expected_sha256=digest)
    assert not target.parent.exists()


def test_whole_file_write_rechecks_source_before_commit(tmp_path,monkeypatch):
    target=tmp_path/"source"
    target.write_text("original")
    observed=H.read(str(target))
    stage=H._stage
    def concurrent_change(*args,**kwargs):
        temporary=stage(*args,**kwargs)
        target.write_text("concurrent owner content")
        return temporary
    monkeypatch.setattr(H,"_stage",concurrent_change)
    with pytest.raises(H.FileConflict,match="before edit") as caught:
        H.write(str(target),"assistant source",expected_sha256=observed["sha256"])
    assert not isinstance(caught.value,H.FileOutcomeUncertain)
    assert target.read_text()=="concurrent owner content"
    assert not list(tmp_path.glob(".starlight-edit-*"))


def test_whole_file_write_retains_uncertainty_and_versions_after_exchange(tmp_path,monkeypatch):
    target=tmp_path/"source"
    target.write_text("original")
    observed=H.read(str(target))
    exchange=H._exchange
    def changed_after_commit(fd,left,right):
        result=exchange(fd,left,right)
        target.write_text("owner changed replacement")
        return result
    monkeypatch.setattr(H,"_exchange",changed_after_commit)
    with pytest.raises(H.FileOutcomeUncertain) as caught:
        H.write(str(target),"assistant source",expected_sha256=observed["sha256"])
    assert target.read_text()=="owner changed replacement"
    assert Path(caught.value.recovery_path).read_text()=="original"
    assert caught.value.execution_started and caught.value.execution_uncertain
    assert caught.value.retry_original is False
