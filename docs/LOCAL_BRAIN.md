# Local assistant brain

Moonlight and Zero Two share the same local inference transport, with separate persona
styles and a shared searchable archive of the owner's previous conversations.

- engines/voice/brain/prompt.py: common prompt and adaptive reasoning policy.
- engines/voice/brain/memory.py: cached archive, complete recent pairs, relevant
  note passages, user-statement ranking, speaker isolation.
- engines/voice/brain/tools.py: validated read-only calculator, clock, health, recall.
- engines/voice/brain/tool_dialog.py: native function calls and grounded results.
- engines/voice/brain/agent.py: shared coordination for typed and spoken queries.
- engines/voice/local_inference.py: token budgets, llama.cpp request transport,
  final-answer filtering and stream integrity.
- engines/voice/service_asr.py: bounded audio queue, unique pre-roll, silence tail,
  full-buffer recovery when a final is missing or the server reports audio loss.

The current MiniCPM5-2B Q4_K_M model uses an 8192-token active context.
Reasoning is enabled for complex requests, with a 256-token server thinking
budget and up to 768 generated tokens per complex turn. Reasoning output is
buffered and filtered before speech; ordinary conversation remains streamed.
The measured local configuration uses reasoning temperature 0.4, with one
bounded retry at 0.2 for incomplete or visibly looping replies.
Model-generated function calls are restricted to the request-scoped read-only
registry. Other existing explicit UI/desktop controls remain separate.
No new cloud fallback or arbitrary model-generated shell execution is enabled.

The archive remains on disk at its existing location. Older notes and conversation
records may be incomplete or inaccurate; prior user corrections outrank old
assistant answers. Retrieval is bounded lexical search, not guaranteed recall
of every memory. Existing voice assets and XDG setup remain unchanged.

Tests: test_brain_memory_tools.py, test_asr_audio_continuity.py,
test_local_inference.py, test_service_asr_lifecycle.py.
