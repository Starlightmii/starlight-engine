# Cooperative background reasoning (experimental)

Enable STARLIGHT_EXPERIMENTAL_BACKGROUND_REASONING=1 only for evaluation.
This is independent analysis, NOT an unattended tool-using agent. The
owner model selects background_reasoning(start, focus) only for an explicit
background-analysis request. No semantic phrase routes are added. The
worker receives a literal contiguous analytical excerpt of the latest user
message, validated against the source, not scheduling/ID instructions. No
chat history, memories,
tool outputs or credentials in its prompt. It uses the frozen verified
loopback llama.cpp provider; other endpoints are not eligible. No tools
are exposed. A background job cannot take over an attached plan or share
a mixed action batch. Its final answer is model-generated analysis, not
evidence of computer actions. It is retrieved on explicit status, never
automatically spoken or injected into the conversation.

One in-process cooperative priority broker covers the universal turn and
local Provider request/stream entry points. A foreground turn marks
priority and requests background client cancellation. It waits at most
three seconds for release; it fails closed instead of overlapping the
client lease if release does not occur. Foreground priority is retained
across the model/tool turn. A background analysis starts only when that
lease has been released and an idle grace has elapsed. On preemption the
worker discards the partial response and may regenerate from the original
request, at most five attempts and a 60-second wall budget. Up to three
foreground preemptions may be regenerated; a single quality repair is
independent of that preemption allowance. This is not
KV-cache suspension or concurrent inference. The server may continue
briefly after client cancellation. Other processes, external API clients
and legacy direct inference are outside the broker; physical microphone
and TTS latency are not established by this change.

One active reasoning job at a time; explicit status/list/stop use owner
history scope and never start another job. Stop does not claim completion
until the worker exits. Ordinary turn cancellation/speech interruption
does not stop an already accepted analysis. Lifecycle and a result digest
are journaled in a separate reasoning_jobs table. The result is ephemeral
and retained only in bounded memory for ten minutes (or eviction/restart).
Crash recovery marks dead workers interrupted; no automatic resubmission.
Active jobs protect their parent task from pruning. Public telemetry
contains lifecycle data only. No new model weights, UI modifications by this patch, host
permissions, external network access, or autonomous tool dispatch.

## Live validation (2026-12-13)

The same existing LFM3-1.7B server and 12,288-token context were used.
Tests used temporary state directories and restricted dispatch. The first
plain-text trial passed four lifecycle checks, but the analysis contained
a fabricated job-ID heading. A stricter structured-output grammar caused
intermittent timeouts and invalid responses, so the final implementation
uses bounded plain text, rejects obvious control headings, and keeps
runtime IDs/status separate. The foreground model selects a verbatim focus
excerpt, reducing interference from scheduling instructions. It can still
misinterpret or omit parts of the request, and generated prose is not
independently fact-checked.

The focus canary selected the full substantive excerpt, accepted the job
in 0.812 s, answered the foreground calculation correctly in 2.086 s,
and completed regenerated analysis in 6.761 s (two attempts, one
preemption). Its model-selected status retrieval failed. The subsequent
retrieval-instruction trial correctly selected start/status, returned
the foreground calculation in 2.113 s, and explicitly stopped another
job (client lease admission 0.133 s), but background answer validation
failed after three attempts. Final live acceptance 3/4, with intermittent
completion. Direct stop used a fixture-controlled owner call. These are
development canaries, not general accuracy or physical audio latency
measurements. No external action executed in background inference.

Focused regression: 223 passed before the final retrieval-prompt change.
Production services remain active and all experimental flags off. The
microphone is unmuted and context remains 12,288. Four UI source files
changed separately during the session; this backend patch left them
untouched. Do not enable the new worker by default.

Next: classify invalid completion causes and benchmark held-out
background tasks, repeated foreground interruptions, server-side slot
release, and voice latency before any production rollout. Tool-using
background reasoning remains unimplemented.

Reports and backups: reports/jarvis-runtime-upgrade/background-reasoning-20261213-015129/

## Adaptive reliability upgrade

Reports: reports/jarvis-runtime-upgrade/background-reliability-20261213-020231/
Baseline diagnostic probe: reports/jarvis-runtime-upgrade/background-reliability-probe/

Nine direct LFM3 probes showed that 512-token thinking requests completed
1/3 cases, 1024-token thinking requests completed 2/3, and 768-token
direct requests completed 2/3. Token-limit responses are not accepted as
complete. The worker now uses a context-bounded 1024-token thinking
request and at most one 1536-token direct-answer repair after a classified
recoverable failure. The 60-second total deadline, 20-second per-request
limit and analysis-only authority remain. An unexpected tool call, changed
model, invalid response protocol or nonterminal non-length response stops
without replay. A conservative byte-based context bound is used, not an
exact tokenizer count.

A new reasoning_attempts table records budget, thinking flag, status,
reason code, finish reason, content/reasoning character counts and duration.
No generated text or hidden reasoning is persisted. Interrupted attempts
are recovered with their parent job. Preemption is not a quality failure
and does not consume the single repair. Raw partial output is discarded.

Live worker acceptance: all six jobs returned validated complete outputs,
including one job with two preemptions then a length failure and successful
repair. Overall end-to-end acceptance was 5/6 because one deliberately
tool-free foreground arithmetic probe answered 49 instead of 63. This is
a model answer-quality failure; it is not evidence of a scheduler failure.
The other three foreground arithmetic probes returned 63. Four client
handoffs took 126-128 ms; server idle was first observed at 992-998 ms.
These are test harness measurements, not microphone or audible latency.
The harness waited for server idle before direct foreground inference;
production broker behavior was not changed by that measurement. Native
start/status retrieval also passed. Some analytical answers may still
contain inaccuracies; the validation is structural, not fact-checking.
Focused regression: 229 passed. All 242 UI fingerprints unchanged.
All seven experimental flags remain disabled in production. No restart
or model configuration change was performed.

Next: measure full voice latency and server-side cancellation behavior
without probe-induced waits; evaluate verified foreground calculator
selection under concurrent reasoning, and test broader held-out analysis
quality before enabling this feature.

## Streaming handover optimization

Reports: reports/jarvis-runtime-upgrade/stream-handover-20261213-020805/
Initial transport probe: reports/jarvis-runtime-upgrade/handover-probe/

The background worker now uses the strict SSE transport, without tools,
prepared-speech callbacks or publication of partial output. Complete
finish markers and [DONE] remain mandatory. Cancellation checks are
scoped to the request: background uses 30 ms polling and checks incoming
stream lines; other provider requests retain the 150 ms default. There
is no fallback to buffered generation on a malformed stream.

Initial six live cancellation probes (three per transport) measured
buffered JSON server-slot idle at 697-702 ms and SSE at 151-170 ms with
150 ms client polling. The optimized six-probe comparison measured
buffered JSON at 697-702 ms and SSE with 30 ms checks at 43-45 ms.
Optimized SSE client cancellation was 4-14 ms. These are observed
loopback measurements during active generation, not universal latency
guarantees. Slot-idle observations include the probe polling resolution.

Four live integration cases passed: repeated preemption, held-out
background analysis with interruption, uninterrupted analysis, and native
background start/status retrieval. Three foreground calculator requests
were submitted immediately after client-lease handover without waiting
for the server-idle probe. Actual tool results 703, 579, and 391 were
returned correctly, with one calculator dispatch each. Client handovers
were 3/7/9 ms; complete foreground text replies took 1.717/1.577/1.503 s.
The analysis jobs completed; the content validator does not fact-check
all analytical claims. Physical microphone and audible latency were not
measured.

Focused regression: 233 passed. All 242 mapped UI source files unchanged.
All seven experimental flags remain off in production; five services
active, mic unmuted, context 12288. No restart, model-weight change or
llama.cpp server configuration change was made. Next: broader held-out
concurrency tests, audio end-to-end validation and a bounded tool-using
background design.
