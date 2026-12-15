# Two-phase prepared speech (experimental, disabled by default)

The streamed content channel may offer one short first sentence to a silent
preparation worker. It is NOT the final answer and cannot enter the speech
queue or conversation history. Separate reasoning fields and tool-call
fragments are never offered. Inline markup and long/ambiguous candidates are
conservatively excluded. The model and existing execution verification still
determine the complete final response.

The GSV-Lite server accepts an explicitly enabled prepare-only /say request
only for the current turn, an already resident voice and a free synthesis
lock. The server permits at most one attempt per turn, and rejects preparation
after normal playback submission begins. It performs one short inference without speculative OOM retries.
No audio is played or written, no playback sequence is assigned, and no raw
candidate text is logged by the prepare route. The in-memory slot is bounded
to 1 MiB and has an 8-second reuse lifetime. A normal verified /say can use
it once only when the turn, exact text, voice, resident model, reference
revisions and synthesis parameters match. Turn advance/cancel, configuration
changes and mismatches invalidate the candidate. A miss uses normal TTS. The experimental speech queue preserves the first
sentence boundary to prevent opportunistic merging from defeating exact reuse.

Both services must explicitly set STARLIGHT_EXPERIMENTAL_SPEECH_PREPARE=1 to
test this feature. Do not enable by default. Measure VRAM, ASR and LLM
contention, cache hit rate, latency and interruption on physical hardware
first. The approach overlaps synthesis with generation; it does not allow
audible unvalidated text, and does not guarantee lower latency. A failed or
obsolete candidate may waste one short GPU inference. No UI changes.
