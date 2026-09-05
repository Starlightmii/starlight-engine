"""Unit tests for engines/asr/streaming.py — Tier A sliding-window streaming.

Pure logic: no model, no GPU, no network. The FakeTranscriber records every
call's byte length so tests assert EXACTLY what audio the GPU would see.

Run:  '/run/media/starlight/Data Storage/MOONLIGHT V2/.venv/bin/python3' -m pytest engines/asr/test_streaming.py -x
GPU gate (sets ASR_TEST_GPU=1): same command with ASR_TEST_GPU=1.
"""
import os
import sys
import wave

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from streaming import StreamingSession, HALF_WINDOW_REUSED  # noqa: E402


class FakeTranscriber:
    """records len(pcm_bytes) per call, returns fake text"""

    def __init__(self):
        self.calls = []  # list of byte-lengths

    def __call__(self, pcm_bytes):
        self.calls.append(len(pcm_bytes))
        return f"text{len(self.calls)}"


def mk_session(fake, **kw):
    d = dict(transcriber=fake, sample_rate=16000, window_s=10.0,
             min_partial_s=0.5, cadence_s=1.2)
    d.update(kw)
    return StreamingSession(**d)


def frame(seconds=0.2, sr=16000):
    return b"\x00\x01" * int(seconds * sr)  # even-length PCM


# ── partial emission rules ───────────────────────────────────────────────────

def test_partial_below_min_is_skipped():
    f = FakeTranscriber()
    s = mk_session(f)
    s.feed(frame(0.3))  # 300 ms < 500 ms min
    assert s.partial() is None
    assert f.calls == []


def test_partial_at_min_emits():
    f = FakeTranscriber()
    s = mk_session(f)
    s.feed(frame(0.6))  # ≥ min, ≥ nothing fed before
    assert s.partial() == "text1"
    assert f.calls == [19200]  # 0.6 s × 16000 × 2 — whole buffer (buffer < window)


def test_partial_respects_cadence():
    f = FakeTranscriber()
    s = mk_session(f)
    s.feed(frame(0.6))
    assert s.partial() == "text1"
    s.feed(frame(0.2))  # only 200 ms more — below 1.2 s cadence
    assert s.partial() is None
    assert f.calls == [19200]
    for _ in range(6):  # 1.2 s more
        s.feed(frame(0.2))
    assert s.partial() == "text2"
    assert f.calls == [19200, 64000]  # 0.6 + 1.4 = 2.0 s × 32000


def test_partial_unchanged_text_returns_none():
    class Same(FakeTranscriber):
        def __call__(self, pcm):
            FakeTranscriber.__call__(self, pcm)
            return "always the same"

    f = Same()
    s = mk_session(f)
    s.feed(frame(0.6))
    assert s.partial() == "always the same"
    for _ in range(6):
        s.feed(frame(0.2))
    assert s.partial() is None  # transcriber RAN, text unchanged → no send
    assert len(f.calls) == 2


def test_partial_window_slices_long_buffer():
    f = FakeTranscriber()
    s = mk_session(f)
    s.feed(frame(12.0))  # 12 s > 10 s window
    s.partial()
    assert f.calls == [320000]  # exactly 10 s × 16000 × 2 — the TAIL, not 384000


# ── finish() rules ───────────────────────────────────────────────────────────

def test_finish_empty_returns_empty():
    f = FakeTranscriber()
    s = mk_session(f)
    assert s.finish() == ""
    assert f.calls == []


def test_finish_full_buffer_without_partial():
    f = FakeTranscriber()
    s = mk_session(f)
    s.feed(frame(1.0))
    assert s.finish() == "text1"
    assert f.calls == [32000]  # full buffer, one call


def test_finish_reuses_when_tail_unchanged():
    f = FakeTranscriber()
    s = mk_session(f)
    s.feed(frame(2.0))  # ≤ window
    assert s.partial() == "text1"
    assert s.finish() == "text1"  # REUSE — no second GPU call
    assert f.calls == [64000]


def test_finish_transcribes_full_after_new_bytes():
    f = FakeTranscriber()
    s = mk_session(f)
    s.feed(frame(2.0))
    s.partial()
    s.feed(frame(0.4))  # new bytes after the partial
    assert s.finish() == "text2"
    assert f.calls == [64000, 76800]  # window call, then FULL 2.4 s buffer


def test_finish_transcribes_full_when_window_truncated():
    f = FakeTranscriber()
    s = mk_session(f)
    s.feed(frame(12.0))  # > window: partial saw only last 10 s
    s.partial()
    assert s.finish() == "text2"
    assert f.calls == [320000, 384000]  # window call, then FULL 12 s buffer


def test_reuse_only_when_window_covered_everything():
    # buffer > window at partial time, then silence to finish → still full call
    f = FakeTranscriber()
    s = mk_session(f)
    s.feed(frame(11.0))
    s.partial()
    assert f.calls == [320000]
    assert s.finish() == "text2"  # not reused — window missed the first 1 s
    assert f.calls == [320000, 352000]


def test_odd_byte_frame_is_trimmed():
    f = FakeTranscriber()
    s = mk_session(f)
    s.feed(frame(0.6) + b"\x00")  # odd length
    s.partial()
    assert f.calls == [19200]  # trimmed to even before the transcriber


def test_reset_clears_state():
    f = FakeTranscriber()
    s = mk_session(f)
    s.feed(frame(0.6))
    s.partial()
    s.reset()
    assert s.finish() == ""
    assert f.calls == [19200]
    s.feed(frame(0.6))
    assert s.partial() == "text2"  # fresh state, min gate applies again


# ── GPU integration gate (opt-in) ────────────────────────────────────────────

def test_gpu_streaming_matches_offline():
    if os.environ.get("ASR_TEST_GPU") != "1":
        print("skip (ASR_TEST_GPU!=1)")
        return
    import numpy as np
    import torch
    from nemo.collections.asr.models import ASRModel

    wav_path = "/home/starlight/tmp/asrbench/ref_full.wav"
    with wave.open(wav_path) as w:
        assert (w.getframerate(), w.getnchannels(), w.getsampwidth()) == (16000, 1, 2)
        pcm = w.readframes(w.getnframes())

    model = ASRModel.restore_from(
        "/opt/starlight-venvs/models/parakeet-unified-en-0.6b/parakeet-unified-en-0.6b.nemo",
        map_location="cpu",
    ).to(device="cuda", dtype=torch.float16).eval()

    import streaming as st
    session = mk_session(st.make_nemo_transcriber(lambda: model))

    CH = 3200
    fed = 0
    for i in range(0, len(pcm) - CH, CH):
        session.feed(pcm[i:i + CH])
        fed += CH
        session.partial()
    session.feed(pcm[len(pcm) - (len(pcm) % CH or CH):])
    fed += len(pcm) - (fed + CH * ((len(pcm) - CH - 1) // CH) if False else 0)
    final_streamed = session.finish()

    audio = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0
    hyp = model.transcribe([audio], batch_size=1, num_workers=0)
    final_offline = st._text_from_hypothesis(hyp)
    print(f"streamed: {final_streamed!r}")
    print(f"offline : {final_offline!r}")
    assert final_streamed.strip() == final_offline.strip(), "streamed final must equal offline"
    assert len(final_offline) > 20, "sanity: ref text non-empty"


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    failed = 0
    for fn in fns:
        try:
            fn()
            print(f"PASS {fn.__name__}")
        except AssertionError as e:
            failed += 1
            print(f"FAIL {fn.__name__}: {e}")
    raise SystemExit(1 if failed else 0)
