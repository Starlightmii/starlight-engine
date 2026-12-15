# Experimental durable multi-step plans

This is an additive backend stage. No UI files or model/service settings
were changed. The plan tool is disabled by default and exposed to local
owner turns only with STARLIGHT_EXPERIMENTAL_PLANS=1. The existing
production voice process was not reloaded for this stage.

## What works

- SQLite plan/step state, owner-scope isolation and single-turn leases.
- Native plan create, inspect, list, resume, checkpoint, pause and cancel.
- Receipt identity and actual tool outcome checks before advancing.
- Recovery of crashed or partially cancelled mutating steps as needs_review.
- Exact duplicate effect suppression across turns for the unfinished step;
  this is not semantic idempotency for arbitrary shell commands.
- Same-turn pre-plan operation evidence can be attached to step one.
  The model must select or explicitly checkpoint real evidence.
- One checkpoint ends the turn by default, including other actions in
  the same tool batch. An explicitly requested larger batch is proposed
  by the model using max_steps, bounded to 1-8. This is a protocol budget,
  not proof that the model interpreted the user's natural-language permission.
- State-driven schema reduction during attached steps.
- Cross-persona plans and file read-back SHA-256 fingerprints.
- Pending jobs and approvals are not checkpoint success. Independent jobs
  retain their existing lifecycle. Pausing or cancelling a plan does not
  roll back actions or stop a background process automatically.

Only operation evidence is persisted, not executable plan commands for
automatic replay. The user goal and step labels are local plaintext.
Checkpoint evidence proves the selected operation's observed result,
not complete semantic satisfaction of an arbitrary natural-language goal.
Uncertain effects require review. No root or extra host permissions added.

## Evaluation

Regression tests cover crash recovery, real sandbox jobs, ownership,
checkpoint identity, actual file receipts, duplicate replay prevention,
approval receipts, pre-plan operations, ambiguous evidence, and hard
checkpoint boundaries. The initial focused suite reached 140 passes.

Live LFM3-1.7B tests used isolated temporary state/workspaces, with
unexpected host/browser/audio actions blocked. Several trials showed
model-selection mistakes: wrong tool order, missing checkpoint fields,
unnecessary management calls, and failure to follow a requested pause.
The last trial paused after one checkpoint, preserved the plan during an
unrelated greeting, resumed in the other persona and reached completed
2/2 checkpoints. It nevertheless performed an unnecessary early read
and its final response omitted the requested file content. Therefore
the natural-language workflow is not yet accepted for production default.
No physical microphone/audio or unrestricted host actions were tested.

The next implementation target is stronger model-independent structured
step contracts and receipt-grounded response composition, followed by
repeatable live-model acceptance tests. Do not treat the current runtime
as an autonomous AGI or a general goal verifier.

Pre-stage backups are in reports/jarvis-runtime-upgrade/plan-stage/.
