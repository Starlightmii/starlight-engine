# Bounded typed-plan failure recovery (experimental)

Enable STARLIGHT_EXPERIMENTAL_PLAN_RECOVERY=1 together with PLANS and
PLAN_BATCH flags. Production defaults remain off. It composes with the
separate constrained-authoring and review flags; it does not replace them.

A failed read-only native observation (read, list, time, system status,
host diagnostics, app lookup) with an actual error may offer a single
fresh retry of identical arguments. The original receipt is committed
first; the active lease retains the current cursor and budget. The model
must explicitly select recover_current_step({}); a one-use current-turn
selection is checked in the same transaction that journals the recovery
operation. A retry can advance only when the original exact contract
verifies. No retry for a changed read-back hash, arithmetic error,
cancellation, limited output, or ambiguous adapter error.

A failed typed write/edit can offer a read-only inspection of exactly
the affected file. It records a new observation and whether the observed
content matches a known expected hash, without altering the original
failure receipt, claiming successful creation/edit, advancing the cursor,
or repeating a mutation. The plan ends in needs_review. Shell failures
never replay; a nonzero exit may have changed state. All failed typed
mutations in recovery mode retain conservative uncertain evidence.

Offers exist only in the same live turn and only after the first failed
operation at a step. A second attempt, cancellation, model stop, deadline
or crash ends recovery. Existing durable task/lease recovery handles
interrupted state; no stored mutation payload is replayed. A successful
observation retry consumes the original step budget once, not twice.
The model may decline an offer. New capabilities are not granted.

This is limited recovery, not general autonomous mutation repair. Failed
mutations still require inspection/review and a new authorized approach.
The source patch does not modify UI, services or model configuration.

## Controlled live evaluation (2026-12-13)

LFM3-1.7B, existing 12,288-token local context, all five experimental
planner flags enabled only in the isolated test process. Four controlled
adapter fault cases exercised actual file operations in temporary private
workspaces. The model chose each recovery step through its native tool
interface; the injected faults were supplied by the test harness.

- Temporary read failure: retried once, completed 3/3 checkpoints, 6.571 s.
- Persistent read failure: stopped at 1/3 checkpoints after one retry,
  5.358 s. No calculation was executed.
- Lost write receipt: inspected matching actual file content without
  repeating the write or advancing the cursor, 4.676 s.
- Incorrect write content: inspected and reported the mismatch without
  another mutation or checkpoint, 5.268 s.

All four live fault-injection acceptance cases passed. These are narrow
controlled tests, not evidence of arbitrary autonomous repair or a general
accuracy estimate. All 189 focused regression tests passed. Production
planner and recovery flags remain disabled, the microphone is unmuted,
and the five production services are active. All 242 mapped UI source
fingerprints match the pre-patch baseline. No services were restarted.

Source backups and exact test traces:
reports/jarvis-runtime-upgrade/plan-recovery-20261213-013643/.

Next evaluate held-out mixed-tool plans, broader recovery conditions and
safe re-planning from a confirmed workspace snapshot. Preserve original
receipts, budget boundaries and no-replay guarantees. General shell
repair and cross-turn automated mutation recovery are not implemented.
