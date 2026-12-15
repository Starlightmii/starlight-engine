"""Exercise a running player rather than a fake whose wait exits immediately."""
import threading
import time
import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import playback as pb

class BlockingPlayer:
    def __init__(self):
        self.started=threading.Event()
        self.done=threading.Event()
    def __call__(self,path):
        self.started.set()
        return self
    def wait(self,timeout=None):
        assert self.done.wait(timeout or 3)
        return -15
    def terminate(self): self.done.set()
    kill=terminate

def test_status_and_cancellation_work_during_playback(tmp_path):
    player=BlockingPlayer()
    c=pb.PlaybackCoordinator(play=player)
    wav=tmp_path/"temporary.wav";wav.write_bytes(b"fake")
    assert c.submit("turn",0,str(wav),temporary=True)
    assert player.started.wait(1)
    t=time.monotonic()
    assert c.snapshot()["busy"]
    assert time.monotonic()-t<.2
    c.cancel("turn")
    assert c.wait_idle(1)
    assert time.monotonic()-t<1
    assert not wav.exists()
    assert c.stats["played"]==0

def test_duplicate_pending_does_not_overwrite(tmp_path):
    player=BlockingPlayer()
    c=pb.PlaybackCoordinator(play=player)
    p=tmp_path/"first.wav";p.write_bytes(b"1")
    dup=tmp_path/"duplicate.wav";dup.write_bytes(b"2")
    assert c.submit("turn",1,str(p),temporary=True)
    assert not c.submit("turn",1,str(dup),temporary=True)
    assert p.exists() and not dup.exists()
    c.cancel()
    assert not p.exists()


def test_late_cancelled_segment_is_removed_and_never_played(tmp_path):
    player=BlockingPlayer()
    c=pb.PlaybackCoordinator(play=player)
    c.cancel("obsolete")
    wav=tmp_path/"late.wav";wav.write_bytes(b"fake")
    assert not c.submit("obsolete",0,str(wav),temporary=True)
    assert not wav.exists()
    assert not player.started.is_set()
    assert c.stats["rejected_cancelled"]==1

def test_cancel_all_rejects_late_segments_of_known_turns(tmp_path):
    player=BlockingPlayer()
    c=pb.PlaybackCoordinator(play=player)
    assert c.submit("old",0,"first")
    assert player.started.wait(1)
    c.cancel()
    assert c.wait_idle(1)
    assert not c.submit("old",1,"late")
    assert c.stats["played"]==0

def test_one_grace_for_an_entire_missing_sequence_range():
    played=[]
    c=pb.PlaybackCoordinator(play=lambda path:played.append(path),grace_s=.03)
    assert c.submit("turn",100,"last")
    assert c.wait_idle(.8)
    assert played==["last"] and c.stats["skipped_gap"]==100
