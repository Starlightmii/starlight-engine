import pytest
from speech_behavior import extract_tags,validate,effective_speed

def test_explicit_delivery_is_metadata_not_spoken_words():
    text,b=extract_tags("[happy] [fast] That's wonderful!")
    assert text=="That's wonderful!" and b=={"emotion":"happy","delivery":"brisk"}
    assert extract_tags("[unrelated] hello")==("[unrelated] hello",{})
    assert extract_tags("The word [happy] stays here.")==("The word [happy] stays here.",{})

def test_behavior_bounds():
    assert validate({"emotion":"sad","delivery":"slow"})=={"emotion":"concerned","delivery":"measured"}
    for bad in (True,float("nan"),.1,8,"1.2"):
        with pytest.raises(ValueError):validate({"speed":bad})
    assert effective_speed(1.15,"measured")<1.15<effective_speed(1.15,"brisk")
    assert effective_speed(1.15,"brisk",1.0)==1.0


def test_native_voice_behavior_uses_selected_endpoint_and_verified_receipt(monkeypatch):
    import io,json
    import speech_behavior_client as C
    import tts_endpoints
    from brain import universal as U
    monkeypatch.setattr(tts_endpoints,"get_tts_config",lambda:{"base_url":"http://fixture.invalid:9988"})
    seen=[]
    def request(req,timeout):
        assert req.full_url=="http://fixture.invalid:9988/behavior"
        seen.append(json.loads(req.data))
        return io.BytesIO(json.dumps({"ok":True,"voice":"zero_two","current":{"emotion":"happy","delivery":"measured","speed":.9},"persistence":"process"}).encode())
    monkeypatch.setattr(C.urllib.request,"urlopen",request)
    args=U.validate("assistant",{"action":"voice_behavior","emotion":"happy","delivery":"slow","speed_percent":90})
    assert C.command(args,"zero_two")["verified"]
    assert seen==[{"voice":"zero_two","emotion":"happy","delivery":"measured","speed":.9}]
    with pytest.raises(ValueError):U.validate("assistant",{"action":"sleep","delivery":"slow"})
    with pytest.raises(ValueError):U.validate("assistant",{"action":"voice_behavior"})
