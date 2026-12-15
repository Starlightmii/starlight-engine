"""Shared local assistant entry point for all user-facing LLM routes."""
from . import prompt,tools,tool_dialog,memory,activity,task_agent
import local_inference as L

def generate(url,text,persona,history,path,speaker="starlight",reasoning=True,max_tokens=None,stream=True):
    from . import universal
    if universal.enabled():
        yield from universal.generate(text,persona,history,path,speaker,reasoning,max_tokens,mode="local")
        return
    with activity.task(persona,"Assistant request"), L.session(url):
        yield from _generate(url,text,persona,history,path,speaker,reasoning,max_tokens,stream)

def _generate(url,text,persona,history,path,speaker,reasoning,max_tokens,stream):
    from . import self_control
    control=self_control.dispatch(text,persona,speaker,text_input=True)
    if control is not None:
        yield control.text
        return
    from desktop.actions import dispatch,is_plan
    desktop_reply=dispatch(text,speaker,persona)
    if desktop_reply is not None:
        yield desktop_reply
        return
    # Literal previous-utterance recall is a database read, not generation.
    if memory.is_recent_query(text):
        if speaker in (None,"starlight"):
            with activity.tool("conversation recall"):
                yield memory.answer_recent(path,history,persona)
        else:
            yield "I can't share another user's private conversation history."
        return
    if speaker in (None,"starlight"):
        with_result=tools.exact_arithmetic(text)
        if with_result is not None:
            with activity.tool("calculator"):
                yield with_result
            return
    allowed=task_agent.scope(text) if speaker in (None,"starlight") and not is_plan(text) else set()
    if allowed:
        yield task_agent.run(url,text,persona,allowed)
        return
    activity.stage("context","Preparing relevant memory and prompt")
    messages=prompt.build(text,persona,history,path,speaker)
    think=prompt.reasoning_for(text,reasoning)
    budget=max_tokens or (768 if think else 320)
    schemas=tools.select(text) if speaker in (None,"starlight") else []
    if schemas:
        activity.stage("planning","Selecting local function")
        answer=tool_dialog.answer(url,messages,schemas,path,budget)
        if answer:
            yield answer
            return
        # The model declined a tool: do not let it invent a current value.
        if any(s["function"]["name"]!="recall_memory" for s in schemas):
            activity.mark("error","No tool selected")
            yield ("I couldn't prepare the terminal command. Use terminal: followed by the exact command."
                   if any(s["function"]["name"]=="terminal_plan" for s in schemas)
                   else "I couldn't complete that live lookup. Please try again.")
            return
    from . import output_format
    if output_format.kind(text):
        activity.stage("generating","Validated output format")
        yield output_format.complete(url,messages,text,budget,thinking=think)
        return
    activity.stage("reasoning" if think else "generating",
                   "Local reasoning" if think else "Local language model")
    if think:
        # The installed chat template may include an unmatched closing
        # thinking tag in message.content. Buffer complex replies until the
        # final-answer boundary is known; never send an uncertain segment
        # to the audio queue. Ordinary chat still streams incrementally.
        yield L.complete(url,messages,budget,True)
    elif stream:
        yield from L.stream(url,messages,budget,False)
    else:
        yield L.complete(url,messages,budget,False)
