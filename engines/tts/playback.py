"""Ordered playback coordinator for GSV-TTS-Lite.

Why this exists
---------------
The client (engines/voice/voice_loop.py) synthesises a turn's sentences in
PARALLEL -- one thread per sentence, each POSTing /say with ``turn_id`` and
``seq``.  ``tts_speak``'s docstring has always claimed the server uses ``seq``
to "play parallel-synthesized sentences in the right order", but the Lite
server never implemented that reorder buffer.  Every /say therefore spawned
its own detached ``paplay``, so sentences raced each other to the sink
(first and last sentence audible simultaneously) and nothing could cancel a
segment that had already been handed to the audio device.

This module is the single authoritative playback owner:

    * at most ONE active ``paplay`` at a time, across all personas/turns
    * segments are released in ``seq`` order within a turn, so a fast
      synthesis of sentence 3 cannot jump ahead of a slow sentence 1
    * a turn can be cancelled, which kills the player and drops its queue
    * a dropped/failed segment cannot stall the turn forever (grace window)

Synthesis stays parallel -- that is the latency win. Only playback is
serialised, which is what the audio device requires.

Tests use a fake player, so nothing here needs a sound card.
"""
from __future__ import annotations

import subprocess
import os
import threading
import time
from collections import OrderedDict
from typing import Callable, Optional

GRACE_S = 6.0          # wait this long for a missing seq before skipping it
TURN_IDLE_TTL_S = 45.0  # forget a fully-drained turn after this long
CANCELLED_TTL_S = 600.0  # bounded legacy retry fence
MAX_CANCELLED = 4096


class PlaybackCoordinator:
    """Serialises assistant audio: one active player, ordered per turn."""

    def __init__(self, play: Optional[Callable[[str], None]] = None,
                 grace_s: float = GRACE_S, idle_ttl_s: float = TURN_IDLE_TTL_S):
        self._play = play or _paplay
        self._grace = grace_s
        self._idle_ttl = idle_ttl_s
        self._cv = threading.Condition(threading.RLock())
        # global player ownership: exactly one live handle
        self._active: Optional[subprocess.Popen] = None
        self._active_turn: Optional[str] = None
        # Ownership is RESERVED under the lock before _play() is called.
        # Without this, two drains could both observe _active is None during
        # the window while spawn() was still running and start two players.
        self._reserved = False
        self._active_cancelled = False
        self._temporary = set()
        self._cancelled_turns = OrderedDict()
        self._cancel_overflow_until = 0.
        # True from the moment a segment is claimed until playback finishes.
        # wait_idle must see this: a claimed segment has already left _ready,
        # so "nothing queued" alone would report idle while audio is starting.
        self._busy = False
        self._worker: Optional[threading.Thread] = None
        # turn_id -> {"next": int, "ready": {seq: path}, "seen": set,
        #             "arrival": {seq: monotonic time}}
        self._turns: dict[str, dict] = {}
        self.stats = {
            "enqueued": 0, "played": 0, "cancelled": 0, "failed": 0,
            "skipped_gap": 0, "out_of_order": 0, "max_active_playbacks": 0,
            "active_playbacks": 0, "rejected_cancelled": 0,
        }

    # -- public API --------------------------------------------------------
    def _cleanup(self, path: str) -> None:
        if path in self._temporary:
            self._temporary.discard(path)
            try:
                os.unlink(path)
            except OSError:
                pass

    def _prune_cancelled(self, now):
        while self._cancelled_turns:
            ident, expires = next(iter(self._cancelled_turns.items()))
            if expires > now:
                break
            self._cancelled_turns.pop(ident)

    def _remember_cancelled(self, ident):
        now = time.monotonic()
        self._prune_cancelled(now)
        self._cancelled_turns.pop(ident, None)
        if len(self._cancelled_turns) >= MAX_CANCELLED:
            # Never silently reopen a recently cancelled legacy turn when
            # the bounded registry fills. Fail closed until entries expire.
            self._cancel_overflow_until = now + CANCELLED_TTL_S
            return
        self._cancelled_turns[ident] = now + CANCELLED_TTL_S

    def is_cancelled(self, turn_id):
        if turn_id is None:
            return False
        with self._cv:
            now = time.monotonic()
            self._prune_cancelled(now)
            return (now < self._cancel_overflow_until
                    or turn_id in self._cancelled_turns)

    def submit(self, turn_id: str, seq: int, path: str, *, temporary: bool = False) -> bool:
        """Register a segment; reject duplicate retries without leaking files."""
        with self._cv:
            if self.is_cancelled(turn_id):
                self.stats["rejected_cancelled"] += 1
                if temporary and path not in self._temporary:
                    self._temporary.add(path)
                    self._cleanup(path)
                return False
            if temporary:
                self._temporary.add(path)
            t = self._turns.setdefault(
                turn_id, {"next": 0, "ready": {}, "seen": set(), "ts": time.monotonic()})
            if seq < t["next"] or seq in t["ready"]:
                self.stats["out_of_order"] += 1
                self._cleanup(path)
                return False
            t["ts"] = time.monotonic()
            t["ready"][seq] = path
            t["seen"].add(seq)
            t.setdefault("arrival", {})[seq] = time.monotonic()
            self.stats["enqueued"] += 1
            self._ensure_worker()
            self._cv.notify_all()
            return True

    def cancel(self, turn_id: Optional[str] = None) -> None:
        """Drop pending segments and interrupt the player without waiting on its lock."""
        proc = None
        with self._cv:
            victims = list(self._turns) if turn_id is None else [turn_id]
            if turn_id is None and self._active_turn is not None and self._active_turn not in victims:
                victims.append(self._active_turn)
            for vid in victims:
                self._remember_cancelled(vid)
                t = self._turns.pop(vid, None)
                if t:
                    self.stats["cancelled"] += len(t["ready"])
                    for path in t["ready"].values():
                        self._cleanup(path)
            if self._busy and (turn_id is None or self._active_turn == turn_id):
                if not self._active_cancelled:
                    self.stats["cancelled"] += 1
                self._active_cancelled = True
                proc = self._active
                # _run owns busy/reserved until the actual child has exited.
            self._cv.notify_all()
        if proc is not None:
            _terminate(proc)

    def wait_idle(self, timeout: float = 30.0) -> bool:
        """Block until nothing is queued or playing. Test/shutdown helper."""
        end = time.monotonic() + timeout
        with self._cv:
            while (self._active is not None or self._reserved or self._busy
                   or any(t["ready"] for t in self._turns.values())):
                left = end - time.monotonic()
                if left <= 0:
                    return False
                self._cv.wait(left)
            return True

    def snapshot(self) -> dict:
        with self._cv:
            return {
                "busy": self._busy,
                "active_playbacks": self.stats["active_playbacks"],
                "max_active_playbacks": self.stats["max_active_playbacks"],
                "active_turn": self._active_turn,
                "pending": {k: len(v["ready"]) for k, v in self._turns.items()
                            if v["ready"]},
                # A turn waiting on a not-yet-arrived sequence is still
                # "playing" from the client's point of view: without this,
                # GET /playing could report idle in the synthesis gap and the
                # voice loop would re-open the mic mid-reply.
                "waiting_gap": self._has_gap(),
                **{k: v for k, v in self.stats.items()
                   if k not in ("active_playbacks", "max_active_playbacks")},
            }

    # -- internals ---------------------------------------------------------
    def _reap(self) -> None:
        """Reap finished turns so the dict cannot grow without bound."""
        now = time.monotonic()
        for vid, t in list(self._turns.items()):
            if not t["ready"] and (now - t["ts"]) > self._idle_ttl:
                self._turns.pop(vid, None)

    def _ensure_worker(self) -> None:
        """Start the single drain worker. MUST be called under the lock:
        concurrent submit() calls would otherwise each observe a dead worker
        and start their own, defeating single-owner playback entirely."""
        if self._worker is not None and self._worker.is_alive():
            return
        self._worker = threading.Thread(
            target=self._loop, name="tts-playback", daemon=True)
        self._worker.start()

    def _next_playable(self):
        """Under lock: pick the (turn, seq) to play next.

        Fairness: the eligible segment with the EARLIEST arrival time wins,
        so a turn that has been waiting cannot be starved by a later turn.
        Returns (turn_id, seq, path) or None.
        """
        best = None
        for vid, t in self._turns.items():
            nxt = t["next"]
            if nxt in t["ready"]:
                arr = t.get("arrival", {}).get(nxt, t["ts"])
                if best is None or arr < best[0]:
                    best = (arr, vid, nxt)
        if best is not None:
            _arr, vid, seq = best
            path = self._turns[vid]["ready"].pop(seq)
            self._turns[vid]["next"] = seq + 1
            self._turns[vid]["ts"] = time.monotonic()
            self._turns[vid].get("arrival", {}).pop(seq, None)
            return vid, seq, path
        return None

    def _has_gap(self) -> bool:
        """True when some turn is waiting on a segment that never arrived."""
        for t in self._turns.values():
            if t["seen"] and t["next"] not in t["ready"] \
                    and max(t["seen"]) > t["next"]:
                return True
        return False

    def _loop(self) -> None:
        """THE playback owner. One iteration = at most one segment played."""
        while True:
            with self._cv:
                item = self._next_playable()
                if item is None:
                    if self._has_gap():
                        # Bounded wait, then skip the hole so one failed
                        # synthesis cannot silence the rest of the turn.
                        deadline = min(
                            (t["ts"] + self._grace for t in self._turns.values()
                             if t["seen"] and t["next"] not in t["ready"]
                             and max(t["seen"]) > t["next"]),
                            default=time.monotonic() + self._grace)
                        left = deadline - time.monotonic()
                        if left <= 0:
                            for t in self._turns.values():
                                if t["seen"] and t["next"] not in t["ready"] \
                                        and max(t["seen"]) > t["next"]:
                                    self.stats["skipped_gap"] += 1
                                    # One grace period for one contiguous
                                    # missing range, not one wait per index.
                                    target = min(t["ready"])
                                    self.stats["skipped_gap"] += target - t["next"] - 1
                                    t["next"] = target
                                    t["ts"] = time.monotonic()
                            continue
                        self._cv.wait(min(max(left, 0.01), 0.1))
                    else:
                        # Nothing playable and no holes. Stay alive and idle:
                        # exiting here races with submit() (a notify can land
                        # between the idle check and the exit, leaving a
                        # submitted segment with nobody to play it).
                        self._reap()
                        self._cv.wait(0.1)
                    continue
                turn_id, _seq, path = item
                self._active_turn = turn_id
                self._active_cancelled = False
                self._reserved = True   # claim BEFORE spawning
                self._busy = True
            self._run(turn_id, path)

    def _run(self, turn_id: str, path: str) -> None:
        proc = None
        try:
            with self._cv:
                if self._active_cancelled or tts_cancelled(turn_id):
                    return
                self.stats["active_playbacks"] = 1
                self.stats["max_active_playbacks"] = max(
                    self.stats["max_active_playbacks"], 1)
            proc = self._play(path)
            with self._cv:
                self._active = proc
                self._reserved = False
                cancelled = self._active_cancelled or tts_cancelled(turn_id)
                self._cv.notify_all()
            if cancelled:
                _terminate(proc)
            # Do NOT hold the condition while waiting. /stop and /playing
            # must respond during audio, not after the entire clip finishes.
            rc = None
            if proc is not None:
                try:
                    rc = proc.wait(timeout=180)
                except TypeError:  # lightweight fake players in unit tests
                    rc = proc.wait()
                except subprocess.TimeoutExpired:
                    proc.kill()
                    rc = proc.wait()
            with self._cv:
                if not self._active_cancelled and not tts_cancelled(turn_id):
                    if rc in (0, None):
                        self.stats["played"] += 1
                    else:
                        self.stats["failed"] += 1
        except Exception:
            with self._cv:
                self.stats["failed"] += 1
        finally:
            with self._cv:
                self._cleanup(path)
                self._active = None
                self._active_turn = None
                self._reserved = False
                self._busy = False
                self.stats["active_playbacks"] = 0
                self._cv.notify_all()


# Hook the voice loop installs so /stop can cancel real playback.
_CANCEL_CHECK: Callable[[str], bool] = lambda _t: False


def tts_cancelled(turn_id: str) -> bool:
    try:
        return bool(_CANCEL_CHECK(turn_id))
    except Exception:  # noqa: BLE001
        return False


def set_cancel_check(fn: Callable[[str], bool]) -> None:
    global _CANCEL_CHECK
    _CANCEL_CHECK = fn or (lambda _t: False)


def _paplay(path: str):
    # Both services must opt in. A missing/stale route is never advertised
    # as echo-cancelled; a live explicit sink is selected per segment.
    argv=["paplay","--client-name=Starlight TTS","--stream-name=starlight.tts.reference.v1"]
    if os.getenv("STARLIGHT_EXPERIMENTAL_NATIVE_AEC")=="1":
        import sys
        from pathlib import Path
        audio_dir=str(Path(__file__).resolve().parents[1]/"audio")
        if audio_dir not in sys.path:sys.path.insert(0,audio_dir)
        from native_aec import playback_target
        target=playback_target()
        if target:argv.append("--device="+target)
    argv.append(path)
    return subprocess.Popen(argv,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)


def _terminate(proc) -> None:
    if proc is None:
        return
    for sig in ("terminate", "kill"):
        try:
            getattr(proc, sig)()
            break
        except Exception:  # noqa: BLE001
            continue


_COORD: Optional[PlaybackCoordinator] = None


def coordinator() -> PlaybackCoordinator:
    global _COORD
    if _COORD is None:
        _COORD = PlaybackCoordinator()
    return _COORD


def reset_coordinator() -> None:
    global _COORD
    if _COORD is not None:
        _COORD.cancel()
    _COORD = None
