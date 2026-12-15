# Universal native streaming transport

The existing F5 LLM streaming switch now enables OpenAI-compatible SSE for
the universal voice loop on discovered local llama.cpp-compatible providers.
Cloud/unknown providers and batch callers retain the old request protocol.
The same request settings, endpoint-bound credentials, model identity
verification, bounded timeouts, cancellation and tool permissions apply.

A bounded collector reconstructs separate candidate text, reasoning and
indexed native tool calls. Both a finish reason and [DONE] are mandatory.
Malformed, incomplete, oversized, model-switched or cancelled streams are
rejected without dispatching partial operations. Batch replies with a
non-tool finish reason cannot dispatch even syntactically valid tool calls.

Per-request metrics include time to first content, reasoning and tool delta,
event count and total duration. These describe HTTP generation, NOT audible
speech or verified final text. Reasoning and tool fragments are never
published to speech.

This is a transport foundation, not early final speech. The universal agent
still validates full choices, repairs unsupported claims, commits receipts
and finalizes task state before emitting the response. There is no safe
assumption that an initial text delta cannot later contain tool calls or
require replacement. Genuine early speech needs a separately committed
final-only output protocol or evidence-first response strategy. Do not
bypass these gates to claim lower end-to-end latency.

No UI, ASR, TTS, model or permission settings changed.
