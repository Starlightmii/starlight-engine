"""Phase 2 delivery, routing, authorization and small-model contracts."""
import json
import pytest
import numpy as np

from brain import frontend, universal, spark_context, self_control
from brain import provider
from desktop import os_control
import persona
import voice_controls
import voice_loop
import wake_lock


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    for name in ("XDG_STATE_HOME", "XDG_DATA_HOME", "XDG_CONFIG_HOME"):
        monkeypatch.setenv(name, str(tmp_path))
    monkeypatch.setenv("STARLIGHT_AGENT_MODE", "universal")
    monkeypatch.setattr(persona, "_SESSION", None)
    monkeypatch.setattr(persona, "_PRE_CAT", None)
    monkeypatch.setattr(os_control, "play_sound", lambda *_: False)
    monkeypatch.setattr(wake_lock, "_DEFAULT", None)
    frontend.reset_for_tests()
    universal.reset_meta()
    yield
    frontend.reset_for_tests()


@pytest.mark.parametrize("text,expected", [
    ("turn off your STT engine", {"action":"toggle_engine","component":"stt","enabled":False}),
    ("turn off your speech to text engine to save VRAM", {"action":"toggle_engine","component":"stt","enabled":False}),
    ("turn STT back on", {"action":"toggle_engine","component":"stt","enabled":True}),
    ("Turn T.T.S. off.", {"action":"toggle_engine","component":"tts","enabled":False}),
    ("switch off the LLM", {"action":"toggle_engine","component":"llm","enabled":False}),
    ("enable ASR", {"action":"toggle_engine","component":"stt","enabled":True}),
    ("go to power save mode", {"action":"power_mode","mode":"power_save"}),
    ("Switch to balanced mode", {"action":"power_mode","mode":"balanced"}),
    ("Please turn on boost mode", {"action":"power_mode","mode":"boost"}),
    ("power status", {"action":"power_mode","mode":"status"}),
    ("don't move or say anything until I say blue lights", {"action":"wake_lock","phrase":"blue lights"}),
    ("Stay quiet until I say ‘Blue Horizon’", {"action":"wake_lock","phrase":"Blue Horizon"}),
    ("switch to Jarvis mode", {"action":"set_persona","persona":"jarvis"}),
    ("act like a cat", {"action":"set_persona","persona":"cat"}),
    ("turn off cat mode", {"action":"set_persona","persona":"cat_off"}),
    ("switch to zero two", {"action":"set_persona","persona":"zero_two"}),
])
def test_parse_and_route(text, expected):
    assert frontend.classify(text) == "quick"
    assert voice_controls.parse(text) == expected
    assert self_control.is_control(text)
    assert universal.validate("assistant", expected) == expected
    routed = spark_context.routed_schemas(text, universal.CATALOG)
    assert [s["function"]["name"] for s in routed] == ["assistant"]
    params = routed[0]["function"]["parameters"]
    assert set(params["properties"]) == set(params["required"]) == expected.keys()
    assert params["properties"]["action"]["enum"] == [expected["action"]]
    assert len(universal.BY_NAME["assistant"]["properties"]["action"]["enum"]) >= 10
    if "phrase" in expected:
        assert expected["phrase"] not in json.dumps(routed)


def test_spark_never_widens_a_narrow_assistant_repair():
    original = next(s for s in universal.CATALOG if s["function"]["name"] == "assistant")
    schema = spark_context.routed_schemas("act like a cat", [original])
    assert not spark_context.routed_schemas("turn on boost mode", schema)
    assert spark_context.routed_schemas("switch to jarvis mode", schema) == schema


@pytest.mark.parametrize("text", [
    "don't turn off STT", "why turn off STT?", "explain what power save mode means",
    "I said 'act like a cat' in the report", "stop the music", "switch to a different browser",
    "if I say turn on boost mode", "write a story about Jarvis", "turn on boost and delete it",
])
def test_no_partial_or_quoted_control(text):
    assert voice_controls.parse(text) is None


@pytest.mark.parametrize("bad", [
    {"action":"toggle_engine", "enabled":"false","component":"tts"},
    {"action":"power_mode","enabled":True,"mode":"power_save"},
    {"action":"wake_lock","phrase":" "},
    {"action":"toggle_engine","component":"shell","enabled":True},
    {"action":"voice_behavior","mode":"boost"},
    {"action":"set_persona","phrase":"cat"},
    {"action":"set_persona","persona":"shell"},
])
def test_strict_validation(bad):
    with pytest.raises(ValueError):
        universal.validate("assistant", bad)


@pytest.mark.parametrize("preset", ["jarvis","cat"])
def test_prompt_has_separate_roles_and_no_persona_in_tools(preset, tmp_path, monkeypatch):
    persona.set_preset(preset)
    monkeypatch.setattr(frontend, "_owner_context", lambda *a, **kw: ["saved fact"])
    monkeypatch.setattr(frontend, "history_pairs", lambda *a,**k: [{"user":"hi","assistant":"hello"}])
    messages = frontend.build_messages("what next", "zero_two", [], None)
    system = messages[0]["content"]
    assert system.index("# Persona") < system.index("# History") < system.index("# Memory") < system.index("# Tool Calling Rules")
    assert "saved fact" in system and "darling" not in system
    assert persona.DELIVERY[preset] in system.split("# Tool Calling Rules")[0]
    assert persona.DELIVERY[preset] not in system.split("# Tool Calling Rules")[1]
    worker = universal.messages_for("check time", "zero_two", [], str(tmp_path/"history"), True, False)
    assert "# Persona" in worker[0]["content"] and "# Tool Calling Rules" in worker[0]["content"]
    assert worker[0]["content"].index("# History") < worker[0]["content"].index("# Memory")
    assert worker[0]["content"].index("# Memory") < worker[0]["content"].index("# Tool Calling Rules")
    assert not any("dry wit" in json.dumps(spec) or "feline" in json.dumps(spec) for spec in universal.CATALOG)
    if preset == "jarvis":
        assert "J.A.R.V.I.S." in system and "dry wit" in system
        assert "darling" not in frontend.WorkerJob("x","zero_two",[],None,"starlight").ack


def test_session_overlay_never_rewrites_default_voice(monkeypatch):
    cues = []
    monkeypatch.setattr(os_control, "play_sound", lambda cue: cues.append(cue))
    root = persona.REGISTRY_PATH
    assert self_control.dispatch("switch to Jarvis mode","zero_two","other").kind == "denied"
    assert persona.session_preset() is None
    assert "J.A.R.V.I.S." in "".join(frontend.stream_reply("switch to Jarvis mode","zero_two",[],None))
    assert persona.effective("zero_two") == "jarvis"
    assert persona.voice_base("zero_two") == "zero_two"
    assert universal.execute("assistant", {"action":"set_persona","persona":"cat"}, None,"zero_two")["ok"]
    assert persona.effective("zero_two") == "cat"
    self_control.dispatch("turn off cat mode", "zero_two", "starlight")
    assert persona.session_preset() == "jarvis"
    assert cues == ["cat_meow", "cat_purr"]
    assert persona.REGISTRY_PATH == root
    persona.set_preset("default")
    assert persona.effective("zero_two") == "zero_two"


def test_silent_chat_has_no_earcon_speech_model_or_action(monkeypatch):
    def fail(*args,**kwargs):
        pytest.fail("unwanted action")
    monkeypatch.setattr(os_control, "play_sound", fail)
    monkeypatch.setattr(voice_loop, "tts_speak_direct", fail)
    monkeypatch.setattr(provider, "configured", fail)
    monkeypatch.setattr(frontend, "start_worker", fail)
    result = voice_loop.VoiceLoop().process_command(
        np.zeros(100, dtype=np.int16), "zero_two", speaker="starlight",
        pre_transcript="act like a cat", text_input=True, speak=False)
    assert result["agent"]["tool_calls"] == 1
    assert result["agent"]["provider"] == "local_control"
    assert result["intent"] == "self_set_persona" and persona.session_preset() == "cat"


def test_small_model_caps_and_web_task_preservation():
    for q in ("open broswer and open amazon in it and add a toy car in cart", "play a song on youtube",
              "create a clock app", "edit the file", "turn off tts"):
        routed = spark_context.routed_schemas(q, universal.CATALOG)
        assert 0 < len(routed) <= 4
        if "youtube" in q or "amazon" in q:
            names = {t["function"]["name"] for t in routed}
            assert "browser" in names and "open_web" in names
    assert not spark_context.routed_schemas("switch to jarvis mode", [])


def test_conversation_remains_tool_free(monkeypatch):
    seen = []
    class Route:
        name = "local"
        model = "spark-x2.6-4b"
        base = "http://127.0.0.1:8081/v1"
        context = 8192
        bundled = True
        llama_cpp = True
        def request_stream(self, messages, schemas, *args, **kwargs):
            seen.append(schemas)
            kwargs["on_content"]("All systems checked.")
            return {"finish_reason":"stop","message":{"content":"All systems checked."}}
    import realtime_voice
    monkeypatch.setattr(realtime_voice, "get_mode", lambda:"local")
    monkeypatch.setattr(frontend, "_resolve_provider", lambda cloud: Route())
    monkeypatch.setattr(frontend, "_owner_context", lambda *a,**k: [])
    persona.set_preset("jarvis")
    answer = "".join(frontend.stream_reply("hello", "zero_two", [], None))
    assert seen == [[]] and "systems checked" in answer


@pytest.mark.parametrize("base", ["moonlight", "zero_two", "mi"])
def test_jarvis_delivery_covers_fallback_status_and_local_shortcuts(monkeypatch, base):
    from intent_router import _ack
    persona.set_preset("jarvis")
    monkeypatch.setattr(frontend, "job_status", lambda _: {"state":"running","stage":"checking files"})
    assert _ack(base, "Paused.", "Paused, darling.") == "Paused."
    assert persona.wake_reply(base) == "Listening."
    assert frontend.status_reply("what's the status?", base) == "In progress. Current step is checking files."
    assert voice_loop._soft_fallback(base) == "I missed that. Please repeat it."
    assert frontend._spoken_summary("", "start it",base,"partial",{}) == "I couldn't verify the result."
    assert frontend._spoken_summary("", "start it",base,"completed",{}) == "Complete."
    assert persona.voice_base(base) == base
    persona.set_preset("cat")
    assert persona.wake_reply(base) == "All ears."
    persona.set_preset("cat_off")
    assert persona.wake_reply(base) == "Listening."


@pytest.mark.parametrize("q", ["Jarvis mode", "switch to J.A.R.V.I.S. mode", "please Jarvis mode on"])
def test_persona_names_work_as_direct_controls(q):
    assert voice_controls.parse(q) == {"action":"set_persona", "persona":"jarvis"}
