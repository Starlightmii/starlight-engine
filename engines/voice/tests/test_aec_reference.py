import numpy as np
import pytest
import aec_filter as A

def filter_():
    a=A.EchoCanceller()
    a._fallback_mode="simple"
    return a

@pytest.mark.parametrize("dtype",[np.float32,np.float64,np.int16])
def test_aligned_reference_preserves_dtype_shape_and_is_consumed(dtype):
    a=filter_()
    reference=np.sin(np.arange(1280)*.1)*.3
    if dtype==np.int16:reference=np.rint(reference*32768)
    ref=reference.astype(dtype)
    a.set_reference(ref)
    out=a.process(ref)
    assert out.shape==ref.shape and out.dtype==ref.dtype
    assert np.linalg.norm(out.astype(float))<.45*np.linalg.norm(ref.astype(float))
    assert np.array_equal(a.process(ref),ref)
    assert a.stats()["processed_chunks"]==1

def test_wrong_length_and_stale_reference_do_not_modify_input(monkeypatch):
    a=filter_()
    t=[10.]
    monkeypatch.setattr(A.time,"monotonic",lambda:t[0])
    audio=np.full(1280,.15,np.float32)
    a.set_reference(audio[:320])
    assert np.array_equal(a.process(audio),audio)
    assert a.stats()["reference_state"]=="frame_mismatch"
    a.set_reference(audio)
    t[0]+=.7
    assert np.array_equal(a.process(audio),audio)
    assert a.stats()["reference_state"]=="stale_reference"

def test_unrelated_reference_and_disabled_filter_preserve_voice():
    a=filter_()
    n=np.arange(1280)
    audio=np.sin(n*.25).astype(np.float32)*.3
    a.set_reference(np.cos(n*.7).astype(np.float32)*.2)
    assert np.array_equal(a.process(audio),audio)
    a.enabled=False
    a.set_reference(audio)
    assert np.array_equal(a.process(audio),audio)
    assert a.stats()["reference_state"]=="disabled"
    assert a.stats()["mode"]=="none"

def test_no_reference_is_not_a_verified_canceller():
    a=filter_()
    stats=a.stats()
    assert stats["enabled"] and stats["reference_state"]=="waiting_reference"
    assert stats["reference_buffered"]==0 and stats["reference_age_ms"] is None
    assert stats["processed_chunks"]==0

def test_bad_webrtc_output_fails_open_without_shortening_frame():
    from types import SimpleNamespace
    a=filter_();a._fallback_mode="webrtc"
    a.aec=SimpleNamespace(process=lambda *args:np.ones(1))
    pcm=np.full(1280,2000,np.int16)
    a.set_reference(pcm)
    assert np.array_equal(a.process(pcm),pcm)
    assert a.stats()["reference_state"]=="processing_failed"


def test_delay_alignment_finds_a_window_crossing_reference_frames(monkeypatch):
    a=filter_()
    now=[10.]
    monkeypatch.setattr(A.time,"monotonic",lambda:now[0])
    ref=np.random.default_rng(15).normal(0,.12,2560).astype(np.float32)
    a.set_reference(ref[:1280])
    # Prime the history without suppressing unrelated input.
    a.process(np.zeros(1280,np.float32))
    now[0]+=.08
    a.set_reference(ref[1280:])
    delayed=ref[800:2080]*.4
    clean=a.process(delayed)
    assert np.linalg.norm(clean-clean.mean())<.03*np.linalg.norm(delayed-delayed.mean())
    assert np.isclose(clean.mean(),delayed.mean(),atol=1e-7)
    stat=a.stats()
    assert stat["suppressed_chunks"]==1
    assert stat["last_correlation"]>.99
    assert stat["alignment_offset_ms"]==30.
    # No additional reference must never reuse a stale match.
    assert np.array_equal(a.process(delayed),delayed)

def test_weak_reference_match_does_not_claim_suppression():
    a=filter_()
    rng=np.random.default_rng(37)
    ref=rng.normal(0,.1,1280).astype(np.float32)
    unrelated=rng.normal(0,.1,1280).astype(np.float32)
    a.set_reference(ref)
    assert np.array_equal(a.process(unrelated),unrelated)
    assert a.stats()["processed_chunks"]==1
    assert a.stats()["suppressed_chunks"]==0
    assert a.stats()["reference_state"]=="reference_unmatched"

def test_reference_history_cannot_bridge_a_gap_or_detach(monkeypatch):
    a=filter_()
    t=[10.]
    monkeypatch.setattr(A.time,"monotonic",lambda:t[0])
    rng=np.random.default_rng(9)
    ref=rng.normal(0,.12,1280).astype(np.float32)
    a.set_reference(ref);a.process(np.zeros_like(ref))
    t[0]+=.2
    a.set_reference(rng.normal(0,.1,1280).astype(np.float32))
    assert np.array_equal(a.process(ref),ref)
    a.clear_reference()
    assert not a._reference_history
    assert a.stats()["last_correlation"] is None


def test_reference_accounting_balances_all_accepted_frames(monkeypatch):
    a=filter_()
    now=[10.]
    monkeypatch.setattr(A.time,"monotonic",lambda:now[0])
    x=np.ones(1280,np.float32)*.1
    for _ in range(6):a.set_reference(x)
    assert a.stats()["reference_counts"]["evicted"]==2
    a.process(x)
    a.set_reference(x[:320]);a.process(x)
    a.set_reference(x);now[0]+=.8;a.process(x)
    a.set_reference(x);a.clear_reference()
    a.set_reference(np.array([float("nan")]))
    counts=a.stats()["reference_counts"]
    assert counts==dict(received=9,rejected=1,evicted=2,cleared=1,
                        stale=1,mismatch=1,consumed=4)
    assert counts["received"]==sum(counts[k] for k in ("evicted","cleared","stale","mismatch","consumed"))+a.stats()["reference_buffered"]

def test_detached_reference_cannot_apply_inflight_projection(monkeypatch):
    a=filter_()
    x=np.sin(np.arange(1280)*.1).astype(np.float32)*.2
    a.set_reference(x)
    original=a._process_simple
    def detach(mic,frames):
        result=original(mic,frames)
        a.clear_reference()
        return result
    monkeypatch.setattr(a,"_process_simple",detach)
    assert np.array_equal(a.process(x),x)
    stats=a.stats()
    assert stats["generation_discards"]==1 and stats["suppressed_chunks"]==0
    assert stats["reference_state"]=="waiting_reference"
