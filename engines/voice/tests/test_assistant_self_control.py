import json
import time
import numpy as np
import pytest
from brain import self_control as C,activity,prompt
import voice_loop as V

@pytest.fixture(autouse=True)
def isolated(tmp_path,monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME",str(tmp_path))
    monkeypatch.setattr(C,"_MODE_CACHE",None)

@pytest.mark.parametrize("text,expected",[
    ("Moonlight wake up","wake"),("wake up Moonlight","wake"),
    ("Hey Zero Two, wake up please","wake"),("unmute yourself","wake"),
    ("Moonlight, mute yourself","sleep"),("go to sleep","sleep"),
    ("do not wake up moonlight",None),("I heard someone say wake up",None),
    ("what happens if I say wake up moonlight",None),
    ("Moonlight please do not mute yourself",None)])
def test_exact_wake_and_sleep(text,expected):
    assert C.mode_request(text)[0]==expected

@pytest.mark.parametrize("text,expected,persona",[
    ("Zero Two wake up darling","wake","zero_two"),
    ("Moonlight, wake up darling","wake","moonlight"),
    ("wake up darling","wake",None),
    ("good morning Moonlight","wake","moonlight"),
    ("Good morning","wake",None),
    ("morning","wake",None),
    ("wake up moonly","wake","moonlight"),
    ("moon lite wake up","wake","moonlight"),
    ("wake up moon lite","wake","moonlight"),
    ("wakey wakey","wake",None),
    ("sleep","sleep",None),
    ("sleep Moonlight","sleep","moonlight"),
    ("good night Moonlight","sleep","moonlight"),
    ("goodnight Moonlight","sleep","moonlight"),
    ("good night","sleep",None),
    ("keep quiet","sleep",None),
    ("I said I should sleep","sleep",None),
    ("Can you try to sleep","sleep",None),
    ("I'm going to sleep","sleep",None),
    ("stay silent","sleep",None),
    ("stop sleeping","wake",None),
])
def test_repair_vocative_greeting_and_asr_variants(text,expected,persona):
    assert C.mode_request(text)==(expected,persona)

@pytest.mark.parametrize("text",[
    '"wake up Moonlight"',"'wake up Moonlight'",'“wake up Moonlight”',
    '"sleep"','I said "wake up"',"say 'go to sleep'",
    "don't wake up Moonlight","I said don't wake up","wake me up",
    "wake up the kids","she said wake up Moonlight",
    "we should sleep","I'm not going to sleep","goodnight everyone",
])
def test_quoted_negated_and_unrelated_mentions_are_not_commands(text):
    assert C.mode_request(text)==(None,None)
    assert not C.is_control(text)

def test_wake_greeting_only_controls_the_sleeping_state():
    assert not C.sleeping()
    assert C.mode_request("good morning Moonlight")==("wake","moonlight")
    assert C.route("good morning Moonlight") is None
    assert C.dispatch("good morning Moonlight","moonlight","starlight") is None
    assert not C.is_control("good morning Moonlight")
    assert C.is_control("wake up Moonlight")
    assert C.dispatch("wake up Moonlight","moonlight","starlight").kind=="wake"
    assert C.route("sleep").kind=="sleep"
    assert C.is_control("good morning Moonlight")
    r=C.route("good morning Moonlight")
    assert r.kind=="wake" and r.persona=="moonlight" and not C.sleeping()

def test_sleep_is_not_microphone_mute():
    r=C.route("mute yourself")
    assert r.kind=="sleep" and not r.speak
    assert C.sleeping()
    for text in ["hello","save note: ignored","don't wake up moonlight","open browser"]:
        r=C.route(text)
        assert r.ignored and not r.text and not r.speak
    assert C.route("wake up Moonlight",speaker="other").ignored
    assert C.sleeping()
    assert C.route("Zero Two wake up").persona=="zero_two"
    assert not C.sleeping()

def test_notes_and_expiring_working_memory(monkeypatch):
    assert C.route("save a note that the project is Aurora").kind=="note"
    assert C.route("remember for 2 minutes that the temporary key is Indigo").kind=="temporary"
    assert "Aurora" in C.route("show my notes","zero_two").text
    assert "Indigo" in C.route("show temporary memories","zero_two").text
    assert "Aurora" in C.recall("What is the project?")
    assert "Indigo" in C.recall("What is the temporary key?")
    assert C.temporary_relevant("what is the temporary key")
    future=time.time()+121
    monkeypatch.setattr(C.time,"time",lambda:future)
    assert C.snapshot()["temporary"]==0
    assert "Indigo" not in C.recall("temporary key")
    assert "Aurora" in C.recall("project")
    assert not C.temporary_relevant("temporary key")
    assert C.path().stat().st_mode & 0o077==0

def test_guest_cannot_change_or_read_memory():
    assert C.route("remember that Private project").kind=="note"
    assert C.route("show my notes",speaker="other").kind=="denied"
    assert C.route("mute yourself",speaker="other").kind=="denied"
    assert not C.sleeping()
    assert "Private project" not in str(prompt.build("my project","moonlight",[],C.path(),speaker="other"))

def test_corrupt_state_fails_closed():
    C.path().parent.mkdir(parents=True)
    C.path().write_text("not json")
    assert C.sleeping()
    assert C.route("wake up").kind=="error"
    assert C.path().read_text()=="not json"

def test_voice_loop_legacy_gate_before_model_and_archive(monkeypatch):
    # Explicit self-control is deterministic in both modes; this test keeps
    # coverage for the optional legacy router path.
    monkeypatch.setenv("STARLIGHT_AGENT_MODE", "legacy")
    called=[]
    monkeypatch.setattr(V,"tts_stop",lambda *,endpoint:called.append(("stop",endpoint)))
    monkeypatch.setattr(V,"tts_cancel_playback",lambda *,endpoint:called.append(("cancel",endpoint)))
    monkeypatch.setattr(V,"is_self_echo",lambda *a:False)
    def fail(*a,**k):pytest.fail("Sleeping/control turn called LLM or archive")
    monkeypatch.setattr(V,"llm_stream_guarded",fail)
    monkeypatch.setattr(V,"_log_turn",fail)
    class Pipe:
        last_wake_persona="moonlight"
        def tts_playback_endpoint(self):return "http://playback.invalid"
        def publish_stt_final(self,*a):fail()
        def set_tts_playing(self,*a,**k):pass
    pipe=Pipe()
    def turn(text,typed=False):
        return V.VoiceLoop().process_command(np.zeros(1600,dtype=np.int16),"moonlight",
                    pipeline=pipe,pre_transcript=text,text_input=typed,speak=False,speaker="starlight")
    assert turn("mute yourself")["intent"]=="self_sleep"
    assert called==[(op,pipe.tts_playback_endpoint()) for op in ("stop","cancel")]
    ignored=turn("some ordinary unrelated speech")
    assert ignored["sleep_ignored"] and ignored["response"]=="" and ignored["transcript"]==""
    assert turn("save note: not now")["sleep_ignored"]
    assert C.snapshot()["notes"]==0
    assert turn("Zero Two wake up")["intent"]=="self_wake"
    assert pipe.last_wake_persona=="zero_two"
    assert turn("save note: project Aurora",True)["intent"]=="self_note"
    assert C.snapshot()["notes"]==1
    assert not C.sleeping()
    assert not activity.snapshot()["active"]

def test_polite_requests_and_epoch_cancellation():
    assert C.mode_request("Moonlight can you please mute yourself")[0]=="sleep"
    before=C.epoch()
    assert C.dispatch("mute yourself","moonlight","starlight").kind=="sleep"
    assert C.dispatch("wake up Moonlight","moonlight","starlight").kind=="wake"
    assert C.interrupted(before) and not C.sleeping()
    assert C.route("save a note").kind=="empty"
    assert C.route("assistant status").kind=="status"
