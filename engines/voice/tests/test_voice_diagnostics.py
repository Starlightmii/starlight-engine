from voice_diagnostics import VoiceDiagnostics


def test_incomplete_and_typed_measurements_not_invented():
    state=VoiceDiagnostics()
    assert state.snapshot()["latest"] is None
    state.record("too_short",capture_ms=260,now=100)
    snap=state.snapshot()
    assert snap["recent_audio_turns"]==1
    assert snap["latest"]=={"ts":100,"outcome":"too_short","stage_ms":{"capture_ms":260}}
    assert snap["alerts"][0]["key"]=="too_short"


def test_measured_stage_aliases_and_slow_alerts():
    state=VoiceDiagnostics()
    state.record("complete",capture_ms=1800,endpoint_ms=530,source="batch_retry",since_ready_ms=2200,
                 stages={"asr_ms":935,"llm_ttft_ms":640,"first_audio_queued_ms":2165,
                         "transcript":"private sample","tts_first_sentence_ms":float("nan")},retried=True,now=200)
    snap=state.snapshot()
    assert snap["latest"]["stage_ms"]=={"capture_ms":1800,"endpoint_ms":530,"end_to_end_ms":2200,
                                         "asr_ms":935,"first_reply_ms":640,"first_audio_out_ms":2165}
    assert snap["latest"]["capture_end_reason"]=="vad_silence"
    assert snap["latest"]["asr_source"]=="batch_retry"
    assert [item["key"] for item in snap["alerts"]]==["asr_ms","asr_retry"]
    assert "private sample" not in repr(snap)


def test_ring_is_bounded():
    state=VoiceDiagnostics()
    for i in range(100):
        state.record("error",now=i)
    totals=state.snapshot()
    assert totals["recent_audio_turns"]==24
    assert len(totals["alerts"])==16
    assert totals["alerts"][0]["ts"]==99


def test_diagnostics_http_returns_real_settings_and_does_not_require_audio(monkeypatch):
    import json
    import threading
    import urllib.request
    from types import SimpleNamespace
    from http.server import ThreadingHTTPServer
    import importlib.util
    import sys
    from pathlib import Path

    path=Path(__file__).resolve().parents[1]/"main.py"
    spec=importlib.util.spec_from_file_location("_voice_diagnostics_test_main",path)
    engine=importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules,spec.name,engine)
    spec.loader.exec_module(engine)
    fake=SimpleNamespace(capture=SimpleNamespace(running=True,rms_meter=.023,peak_meter=.17,
                            native_rate=48000,target_rate=16000,chunks_per_sec=12.4),
                         vad=SimpleNamespace(speech_threshold=.55,silence_threshold=.9),
                         vad_gate=SimpleNamespace(mean_frame_ms=.42))
    monkeypatch.setattr(engine,"PIPELINE",fake)
    monkeypatch.setattr(engine,"_asr_config_block",lambda:{"backend":"service","state_file":"private path"})
    state=VoiceDiagnostics()
    monkeypatch.setattr(engine,"VOICE_DIAGNOSTICS",state)
    monkeypatch.setattr(sys.modules["voice_diagnostics"],"VOICE_DIAGNOSTICS",state)
    with ThreadingHTTPServer(("127.0.0.1",0),engine.DebugHandler) as httpd:
        worker=threading.Thread(target=httpd.serve_forever,kwargs={"poll_interval":.02},daemon=True)
        worker.start()
        try:
            url=f"http://127.0.0.1:{httpd.server_port}/voice/diagnostics"
            with urllib.request.urlopen(url,timeout=3) as r:
                payload=json.load(r)
            assert payload["latest"] is None and payload["alerts"]==[]
            assert payload["input"]["native_rate"]==48000
            assert payload["vad"]["silence_ms"]==900 and payload["vad"]["mean_frame_ms"]==.42
            assert payload["asr"]["backend"]=="service"
            assert "private path" not in json.dumps(payload)
        finally:
            httpd.shutdown()
            worker.join()


def test_recognizer_backend_failure_is_not_a_silent_mic(monkeypatch):
    import urllib.error
    import numpy as np
    import live_asr
    import voice_loop
    monkeypatch.setattr(live_asr,"get_asr_config",lambda:{"backend":"service","service_http":"http://127.0.0.1:8780"})
    def busy(*args,**kwargs):
        raise urllib.error.HTTPError("http://127.0.0.1:8780",503,"Unavailable",None,None)
    monkeypatch.setattr(voice_loop,"_transcribe_service_http",busy)
    result=voice_loop.VoiceLoop().process_command(np.zeros(16000,dtype=np.int16),"moonlight",
                                                  speak=False,speaker="starlight")
    assert result["asr_backend_unavailable"] and result["error"]
    events=[e["event"] for e in result["timeline"]]
    assert "asr_backend_unavailable" in events and "asr_empty" not in events
    state=VoiceDiagnostics()
    state.record("asr_backend_unavailable")
    alert=state.snapshot()["alerts"][0]
    assert alert["level"]=="error" and alert["key"]=="asr_backend_unavailable"


def test_batch_http_time_is_bounded_and_null_is_not_transcribed(monkeypatch):
    import json
    import urllib.request
    import numpy as np
    import pytest
    import voice_loop
    seen=[]
    class Reply:
        def __enter__(self):return self
        def __exit__(self,*exc):pass
        def read(self,n):return json.dumps({"text":None}).encode()
    def send(request,timeout):
        seen.append(timeout)
        return Reply()
    monkeypatch.setattr(urllib.request,"urlopen",send)
    with pytest.raises(ValueError,match="no valid text"):
        voice_loop._transcribe_service_http("http://127.0.0.1:8780",np.zeros(3200,dtype=np.int16),16000)
    assert seen==[12]


def test_batch_vocabulary_matches_service_json_and_limits(monkeypatch):
    from email.parser import BytesParser
    from email import policy
    import io
    import json
    import numpy as np
    import voice_loop

    words = ['Zero Two', 'Moonlight', 'A "quote"', 'नमस्ते'] + [f'item{i}' for i in range(108)]
    monkeypatch.setenv("ASR_VOCABULARY", "  , " + ("x" * 41) + ", " + ", ".join(words))

    def send(request, timeout):
        header = request.get_header("Content-type")
        data = BytesParser(policy=policy.default).parsebytes(
            f"Content-Type: {header}\r\n\r\n".encode() + request.data)
        fields = {part.get_param("name", header="content-disposition"):
                  part.get_payload(decode=True) for part in data.iter_parts()}
        assert fields["file"].startswith(b"RIFF")
        assert fields["model"] == b"parakeet-unified-en-0.6b"
        assert json.loads(fields["x_vocabulary"]) == words[:100]
        return io.BytesIO(b'{"text":"hello"}')

    monkeypatch.setattr(voice_loop.urllib.request, "urlopen", send)
    assert voice_loop._transcribe_service_http(
        "http://127.0.0.1:8780", np.zeros(1600, dtype=np.int16), 16000) == "hello"
