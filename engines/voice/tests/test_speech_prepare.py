"""Silent candidate extraction and one-shot preparation scheduling."""
import json
import threading
from brain.stream_protocol import ChoiceStream
from speech_prepare import SpeechPreparation

def feed(stream,delta,finish=None):
    event={"choices":[{"delta":delta,"finish_reason":finish}]}
    stream.feed(("data: "+json.dumps(event)+"\n").encode());stream.feed(b"\n")

def test_only_first_complete_visible_sentence_offered():
    seen=[]
    s=ChoiceStream(tools=True,candidate=seen.append)
    feed(s,{"reasoning_content":"Private thought. Do not use it."})
    feed(s,{"content":"The Moon reflects "})
    assert not seen
    feed(s,{"content":"sunlight. It orbits Earth. "})
    assert seen==["The Moon reflects sunlight."]
    feed(s,{"content":"Third sentence. "})
    assert len(seen)==1

def test_inline_reasoning_and_tool_streams_not_offered():
    seen=[]
    s=ChoiceStream(tools=True,candidate=seen.append)
    feed(s,{"content":"<thi"});feed(s,{"content":"nk>Private words. </think> Final words. "})
    assert not seen
    s=ChoiceStream(tools=True,candidate=seen.append)
    feed(s,{"tool_calls":[{"index":0,"id":"x","function":{"name":"calculator","arguments":"{}"}}]})
    feed(s,{"content":"This tool preamble is not a final answer. "})
    assert not seen

def test_candidate_never_replaces_validated_choice():
    seen=[]
    s=ChoiceStream(tools=True,candidate=seen.append)
    feed(s,{"content":"This is an unfinished candidate. "})
    feed(s,{"tool_calls":[{"index":0,"id":"x","function":{"name":"calculator","arguments":"{}"}}]})
    feed(s,{},"tool_calls")
    s.feed(b"data: [DONE]\n");s.feed(b"\n")
    assert seen==["This is an unfinished candidate."]
    assert s.result()["finish_reason"]=="tool_calls"

def test_one_nonblocking_attempt_and_no_candidate_in_telemetry():
    entered=threading.Event();release=threading.Event();done=threading.Event()
    calls=[];events=[]
    def prepare(text):
        calls.append(text);entered.set();release.wait(2)
        return {"status":"prepared","prepared":True,"text":text}
    def emit(name,data):
        events.append((name,data));done.set()
    p=SpeechPreparation(prepare,lambda:True,lambda:False,emit)
    try:
        assert p.offer("A first candidate sentence.")
        assert entered.wait(1)
        assert not p.offer("A second candidate sentence.")
        p.close()
        assert not p.offer("Closed candidate.")
    finally:release.set()
    assert done.wait(1)
    assert calls==["A first candidate sentence."]
    assert calls[0] not in str(events)

def test_ineligible_and_cancelled_never_start():
    p=SpeechPreparation(lambda _:None,lambda:False,lambda:False)
    assert not p.offer("No work.")
    p=SpeechPreparation(lambda _:None,lambda:True,lambda:True)
    assert not p.offer("Cancelled work.")


def test_experimental_queue_preserves_first_sentence_boundary():
    from speech_scheduler import SpeechTurn
    calls=[]
    q=SpeechTurn(lambda text,seq:(calls.append((text,seq)) or {"played":True}),
                 lambda:False,preserve_first=True)
    with q._cv:
        q.submit("The first sentence.")
        q.submit("The second sentence.")
        q.submit("The third sentence.")
        q.finish()
    assert q.wait(2)
    assert calls==[("The first sentence.",0),("The second sentence. The third sentence.",1)]
