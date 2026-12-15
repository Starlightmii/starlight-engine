# Jarvis runtime foundation

This change implements the first reliability/orchestration milestones from
the two local-first JARVIS research reports. TUI, Holo Deck, other visual
clients, speech model weights, and llama.cpp service settings are unchanged.

## Execution contract

The universal agent selects composable native tools. The old clock, chart,
YouTube-script and direct speed-test phrase bypasses are disabled by default.
They remain available for migration testing only via the explicit environment
variable STARLIGHT_COMPAT_PHRASE_ROUTES=1. Some specialized verification,
capability-repair and legacy control paths still exist.

A local owner tool turn records an operation in the private SQLite ledger
before dispatch. It stores a bounded user goal, task/model identifiers,
argument fingerprint, status, and selected receipt fields. It does not store
raw tool arguments, stdout, credentials from provider configuration, or
hidden reasoning. User goals themselves are local plaintext and can contain
sensitive information; the ledger is not an encrypted secret store. Files are
owner-only. Terminal tasks are bounded to 500 records and 30 days of age,
with active jobs excluded from pruning.

Recovery checks the originating process identity (including boot ID and
process start time). Abandoned running operations become uncertain; they
are never automatically executed again. A task inspection or a fresh user
request can use current evidence to decide how to continue. This is durable
evidence and supervised continuation, not a general workflow-resume engine.

## Managed processes

- workspace_process start: command, optional relative cwd, timeout 1-120 s.
- workspace_process status: job_id, optional wait_ms up to 2000.
- workspace_process stop: job_id, optional wait_ms.
- workspace_process list: live and recent recorded jobs.
- task_state recent/inspect: compact history or exact-ID evidence. An exact
  known job ID also resolves to read-only job status.

The job uses the existing Bubblewrap workspace: no host home or network,
no privilege elevation. Only one background workspace job can run at once.
The existing shell resource/output caps still apply (including CPU limit).
Speech interruption does not automatically cancel explicitly started jobs.
Live output is bounded and ephemeral; after restart the ledger retains
status and selected receipts, not stdout or a resumable process.
The job is not marked completed merely because its start was accepted.

The existing desktop access policy and human approval for arbitrary
host scripts remain in force. The assistant has not been given root or
unrestricted automatic host-shell execution.

## Realtime voice changes

Provider requests made in the universal loop have a cancellable HTTP
transport. It cancels the client-side request and closes the connection
when the turn is invalidated. Remote server-side cancellation behavior is
provider-dependent. The progress timer can enqueue a brief status after
two seconds; this is not a guarantee of first audible audio by two seconds.
Speech submission uses a lock and checks turn validity before synthesizing
queued sentences.

Native tool responses remain buffered before execution and verification.
Full-duplex speech, truly incremental model-token-to-PCM streaming, semantic
turn completion, and acoustic latency measurements remain future work.

## Tests and deployment

Focused suite after the stage-2 corrections: 124 passed. Broad legacy
compatibility/backend regression: 613 passed, 24 skipped, one dependency
deprecation warning. Final job lookup refinement: 82 targeted tests passed.
Real isolated LFM3 integration exercised ordinary chat, file write/read-back,
shell execution and cross-persona status of a real managed process.
An initial model follow-up chose the wrong tool; the refined contracts and
exact-ID lookup passed the subsequent live test.

The voice service was reloaded only while idle. Core, ASR, llama.cpp and
GSV-Lite process IDs were preserved. A silent production chat smoke test
returned 437 via a calculator call with a durable task ID. The full
microphone-to-speaker path has not been physically measured for this release.

## Remaining priorities

- Persistent goal/step scheduler with explicit user-directed resumption.
- Stronger general verification and model-driven tool retrieval, including
  no-tool restraint and prompt-injection tests.
- Independent audio/dialog/task/speech scheduling and measured cancellation.
- Unified core API/provider policy and network exposure review.
- AT-SPI / compositor / browser semantic control; structured memory lifecycle.
- Fresh-install and long-duration voice soak tests.

Backups of the pre-upgrade backend sources are under
reports/jarvis-runtime-upgrade/. Do not restore these over later user changes
without reviewing diffs.
