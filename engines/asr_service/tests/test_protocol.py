import pytest

from asr_service import protocol as P


def _start(**audio):
    base = {"encoding": "pcm_s16le", "sample_rate": 16000, "channels": 1}
    base.update(audio)
    return {"type": "session.start", "audio": base, "vocabulary": ["Starlight"]}


def test_session_start_ok():
    ok, code, msg = P.validate_session_start(_start())
    assert ok and code is None and msg is None


@pytest.mark.parametrize("bad", [
    None, {}, {"type": "wrong"},
    _start(sample_rate=48000), _start(channels=2), _start(encoding="pcm_f32le"),
])
def test_session_start_rejects(bad):
    ok, code, _ = P.validate_session_start(bad)
    assert not ok
    assert code in (P.BAD_REQUEST, P.UNSUPPORTED_PARAMETER)


def test_session_start_vocabulary_validation():
    msg = _start()
    msg["vocabulary"] = "not-a-list"
    assert P.validate_session_start(msg)[0] is False
    msg["vocabulary"] = ["x" * 41]
    assert P.validate_session_start(msg)[0] is False
    msg["vocabulary"] = ["ok", "Starlight"]
    assert P.validate_session_start(msg)[0] is True


def test_session_update_validation():
    assert P.validate_session_update({"type": "session.update", "vocabulary": ["a"]})[0]
    assert not P.validate_session_update({"type": "session.update", "vocabulary": 1})[0]
    assert not P.validate_session_update({"type": "nope"})[0]


@pytest.mark.parametrize("text,committed,provisional", [
    ("", "", ""),
    ("   ", "", ""),
    ("Hello", "", "Hello"),
    ("Turn on the assis", "Turn on the", "assis"),
    ("Turn on the ", "Turn on the", ""),
    ("one two", "one", "two"),
])
def test_split(text, committed, provisional):
    assert P.split_committed_provisional(text) == (committed, provisional)


def test_committed_never_shrinks_as_text_grows():
    partials = ["Turn", "Turn on the", "Turn on the assis", "Turn on the assistant."]
    prev = ""
    for t in partials:
        committed, _ = P.split_committed_provisional(t)
        P.check_append_only(prev, committed)
        prev = committed


def test_append_only_violation():
    with pytest.raises(P.AppendOnlyViolation):
        P.check_append_only("turn on the", "turn the")


def test_error_shape():
    e = P.error_obj(P.BUSY, "stream busy", retryable=True, request_id="req_1")
    assert e == {"error": {"code": "busy", "message": "stream busy",
                           "retryable": True, "request_id": "req_1"}}
    w = P.error_event(P.BACKLOG, "behind", retryable=True)
    assert w["type"] == "error" and w["code"] == "backlog" and w["retryable"] is True


def test_event_builders_and_ids():
    part = P.partial_event("utt_1", 4, "Turn on the", "assis", 16480)
    assert part["type"] == "transcript.partial" and part["seq"] == 4
    fin = P.final_event("utt_1", "Turn on the assistant.", 15320, 17720,
                        {"commit_to_final_ms": 62, "first_partial_ms": 410}, "flush")
    assert fin["timing"]["finalizer"] == "flush" and fin["text"].endswith(".")
    assert P.new_id("ses").startswith("ses_") and P.new_id("a") != P.new_id("a")


def test_audio_ms():
    assert P.audio_ms(16000) == 1000
    assert P.audio_ms(320) == 20
