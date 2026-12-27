import pytest
from brain import self_control as C,memory,prompt,tools,task_agent,output_format
import local_inference as L

@pytest.mark.parametrize("text",["I said mute yourself.","Moonlight mute yourslef","No I told you to mute yourself","I want you to go to sleep","Could you please mute your self?","Keep quiet","I said I should sleep","Can you try to sleep"])
def test_conversational_repair(text):
    assert C.mode_request(text)[0]=="sleep"

@pytest.mark.parametrize("text",["I said don't wake up","What happens if I say wake up Moonlight","She said wake up Moonlight","Don't mute yourself","Do you know what mute yourself means?","\"mute yourself\"","I heard someone say go to sleep"])
def test_not_an_action(text):
    assert C.mode_request(text)[0] is None

def test_bad_capability_history_filtered(tmp_path):
    bad="I don't have the ability to mute myself as an AI assistant."
    assert memory.bad_reply(bad)
    history=[{"role":"user","content":"I said mute yourself."},{"role":"assistant","content":bad}]
    assert bad not in str(prompt.build("hello","moonlight",history,tmp_path/"empty"))

@pytest.mark.parametrize("q",["Explain how RAM works","What is a GPU?","Show me how to use Linux commands","If today is Monday, what day is it in two days?","Tell me about a calculator","Explain the difference between RAM and VRAM"])
def test_educational_questions_no_tools(q):
    assert not task_agent.scope(q)
    assert not tools.select(q)

@pytest.mark.parametrize("q,want",[("What is 17 plus 26? Answer with just the number.","43"),("Calculate 123 multiplied by 47.","5781"),("Calculate (12+7)*3","57"),("Calculate 2**8","256")])
def test_direct_arithmetic(q,want):
    assert tools.exact_arithmetic(q)==want

def test_json_contract(monkeypatch):
    requests=[]
    monkeypatch.setattr(L,"prepare",lambda url,messages,budget,think:{"messages":messages})
    def fake(url,payload,timeout):
        requests.append(payload)
        return {"choices":[{"finish_reason":"stop","message":{"content":'{"key":"value"}'}}]}
    monkeypatch.setattr(L,"_json",fake)
    assert output_format.complete("url",[{"role":"system","content":"Assistant"},{"role":"user","content":"Return a JSON object."}],"Return a JSON object.")=='{"key":"value"}'
    assert requests[0]["response_format"]=={"type":"json_object"}

def test_translation_source_echo_removal():
    assert output_format.translation_parts("Translate Good morning into Spanish. Return only the translation.")==("Good morning","Spanish")
    assert output_format.clean_translation("Good morning → Buen día.","Good morning")=="Buen día."
    assert output_format.clean_translation("Buenos días","Good morning")=="Buenos días"
    assert not output_format.kind("Explain JSON objects.")

def test_literal_json_schema_derived_from_request():
    s=output_format.literal_object_schema("Return a JSON object with key color and value teal. No Markdown.")
    assert s["required"]==["color"]
    assert s["properties"]["color"]["enum"]==["teal"]
    assert s["additionalProperties"] is False
    assert output_format.literal_object_schema("Return a JSON object summarizing this article.") is None

def test_numeric_final_contract():
    assert output_format.numeric_final("Reasoning. Thus, the answer is 3.")=="3"
    assert output_format.numeric_final("**-12.5**")=="-12.5"
    assert output_format.numeric_final("1/2")=="1/2"
    assert output_format.numeric_final("Some numbers are 2 and 5.") is None
    assert output_format.kind("If the rate doubles, answer only the number.")=="numeric"

def test_local_manual_query(monkeypatch):
    from brain import local_docs
    class P: stdout="pwd (1) - print name of current/working directory\n"
    def fake(argv,**kw):
        assert argv[0]=="/usr/bin/apropos" and "directory" in argv
        return P()
    monkeypatch.setattr(local_docs.subprocess,"run",fake)
    assert "pwd" in local_docs.lookup("Which Linux command prints the current working directory? Answer only the command.")
    assert not local_docs.lookup("Run rm -rf")
