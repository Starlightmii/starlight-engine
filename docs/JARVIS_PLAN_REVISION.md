# Evidence-bound advisory task replanning (experimental)

Requires STARLIGHT_EXPERIMENTAL_PLAN_REPLAN=1 together with PLANS,
PLAN_BATCH and PLAN_RECOVERY. Can compose with the other planning flags.
The production default is off.

After the exact typed step stops with a committed failure (including an
exhausted read-only retry or a failed-file inspection), a fresh bounded
local structured inference may propose a new diagnostic or alternative
approach, ask for instructions, or stop. This pass has no tools. It sees
the latest request, original plan goal, verified checkpoint receipts,
remaining contracts and bounded failure evidence. Current error text is
transient, never persisted by this feature. There is one proposal per
failed checkpoint. A diagnostic or uncertain-effect proposal is limited to
one new observation; other alternatives may contain up to four actions.
The grammar and runtime constrain observation paths to the failed step
and its known parent directories, excluding completed unrelated targets
and already attempted effects. Invalid proposals allow one fresh retry.

The runtime validates each action against the existing tool schema, rejects
already attempted effects at the failed step and any prior plan mutation
with identical effect identity, and restricts uncertain mutations to
read-only suggestions. The revision is bound to a digest of the exact
plan/step/operation evidence and current owner scope; the basis is checked
again within the commit transaction. Cancellation, invalid proposal,
changed evidence and duplicate proposals fail closed. Saved records retain
typed fingerprints and safe labels/targets, not raw mutation payloads.
Inspect and plan context expose the advisory ID and whether its evidence
basis is stale.

The original plan, failure receipts, cursor, budget and lease are unchanged.
No proposed action executes; no new executable plan is created. A later
request must explicitly authorize any new action, using the existing
runtime, scope review and exact-effect verification. A suggestion is
not proof that the alternative is correct or authorized. This first
stage is dynamic diagnosis and re-planning advice, not autonomous
replacement/execution of a failed mutation or a background agent.

## Live validation

The final scoped canary used the live LFM3-1.7B model (12,288 context)
with temporary workspaces and ledgers. Direct recovery/replanning cases
used fixture-authored typed plans to isolate this feature from the authoring
model: a genuinely missing file, an existing-file write conflict, and an
actual nonzero shell exit. All three saved a grounded directory-listing
proposal without dispatching it, preserving original receipts and cursors.
One full model-authored three-step plan with an injected persistent read
error also passed: creation verified, two read attempts failed, a revision
was saved, and calculation was not dispatched. The initial live run did
not reliably reach failures (plan-authoring budget/scope variance); later
proposals sometimes repeated effects, invented wildcard filenames, or
selected unrelated completed files. These prompted the stricter grammar
and validation. The final suggestions were basic diagnostics, not proven
general repair plans. The staleness check covers ledger evidence, not
undetected filesystem changes. No production flags were enabled.

Reports: reports/jarvis-runtime-upgrade/plan-revision-20261213-014304/
