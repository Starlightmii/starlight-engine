# Typed execution contracts (experimental)

This stage extends the private SQLite task ledger and experimental plan
runtime. The stable production voice service has not been restarted or
reconfigured. No UI, model weights, ASR or TTS settings were edited.

## Protocol

With STARLIGHT_EXPERIMENTAL_PLANS=1 the model-facing task_plan tool
advertises a single typed authoring format:

    {"action":"create","actions":[
      {"tool":"write_file","arguments":{"path":"note.txt","content":"hello"}},
      {"tool":"read_file","arguments":{"path":"note.txt"}}
    ]}

Creating a plan is not execution. The model must select the exact current
native tool in the authorized turn. Resume requires a fresh user-directed
turn and a plan ID (or a unique unfinished plan). Typed plans use exactly
one step per turn. Legacy labeled plans remain supported by the underlying
experimental protocol, but are not advertised for new authoring.

The supported typed capabilities are existing isolated file read/write/edit,
directory listing, bounded workspace terminal with an exact expected output,
calculator, local time, system status, host diagnostic and application lookup.
There is no new arbitrary host-shell capability and no change to approvals.

## Verification and storage

- A canonical argument SHA-256 identifies the exact expected native call.
  Wrong tools, targets, or argument payloads are rejected before dispatch.
- The existing workspace boundary and argument validators still apply.
  Only the literal /workspace mount alias is normalized to a relative path.
- File creation verifies the expected content digest. A subsequent typed
  read of the same file checks that digest when it is known from a previous
  write in the plan. A truncated read does not count as complete.
- Shell contracts require a zero exit and exact observed expected output
  (one final newline is optional), not just fluent completion text.
- Successful receipt and checkpoint are committed in one SQLite transaction.
  Failure does not advance. Failed mutating contracts need review instead
  of an automatic retry. A crash between action and receipt is uncertain.
- The runtime ends the turn at a verified typed checkpoint, including
  additional calls in the same tool batch.
- The final response directly reports observed content, output or value,
  bounded for display, rather than relying on another model generation.

Contracts store fingerprints and safe targets, not raw mutation arguments
or stdout. The existing user goal remains local plaintext; do not use the
ledger as an encrypted secrets store. Future mutating steps need their
exact arguments supplied anew. Nothing automatically executes a stored
script. These contracts verify selected tool effects, not arbitrary
natural-language intent or complete goal satisfaction. The model can
still misinterpret the request before it establishes a typed plan.

## Validation

The original 141 focused tests passed after integration. Nine new tests
cover exact argument constraints, wrong-target rejection, cross-turn
file hashes, stale/changed files, shell output checking, real Bubblewrap
execution, result privacy, schema restriction and deterministic output.
Final combined focused suite: 150 passed.

In the live LFM3-1.7B test, the model supplied both legacy labels and typed
actions. The runtime rejected the conflicting authoring request before
any file operation. The model-facing schema was then simplified and
redundant labels made non-authoritative. The subsequent live-model retry
was blocked by the remote execution tool, so the revised authoring
behavior has not passed live acceptance. The feature remains off by
default, and the existing production voice service was left unchanged.

Next work: repeat live-model acceptance, measure tool-round efficiency,
and improve structured step selection without enlarging the general
permission boundary. Full-duplex acoustic latency and unrestricted
multi-step autonomy are not established by these tests.

Source backups: reports/jarvis-runtime-upgrade/contract-stage/.
