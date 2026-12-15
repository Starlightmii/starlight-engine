# Current-turn typed plan batches (experimental)

Requires BOTH STARLIGHT_EXPERIMENTAL_PLANS=1 and
STARLIGHT_EXPERIMENTAL_PLAN_BATCH=1. Default behavior is unchanged.

The model-facing creation capability is create_typed_plan with required
actions and steps_now (1-8); the existing task_plan tool manages saved plans.
It maps to the same validated internal create protocol. A larger budget is a model-selected proposal
based on the current user's requested scope, not proof of semantic intent.
Creation never executes. Each subsequent explicit execute_current_step({})
selection resolves only the currently leased step, with exact arguments
available in current-turn memory or an existing read-only contract.
No mutation arguments are recovered from disk or automatically replayed.
The existing native tool validation, workspace sandbox, operation journal,
argument fingerprint, verified result checks and approvals are unchanged.

Every successful checkpoint commits its receipt and either retains the
same lease for another authorized selection or releases the lease at the
budget boundary. Failed evidence stops; uncertain mutations require review.
A mixed plan-control/action batch or multiple selections in one response
are rejected before dispatch. Repeated mutating effects in a multi-step
authored plan are rejected conservatively. Resume remains one step per
turn; a saved mutation requires exact newly supplied arguments.

The final response is assembled from observed checkpoint results, not
a second model summary. Stopping early reports only completed steps.
Cancellation and crash recovery leave a durable cursor and never blindly
repeat an action. Independent managed jobs remain independent.

This is bounded same-turn orchestration, not an unattended background
planner, semantic goal verifier or new host permissions. The model must
select each step. The budget is not an independent proof of user intent.
Keep the feature off in production until representative live acceptance.
No UI, service or model configuration changes are part of this patch.

## Live acceptance (LFM3-1.7B, 12288 tokens, native SSE)

All test actions were confined to temporary workspace/state directories.
The model-facing catalog remained available, with unexpected host, desktop,
and audio capabilities blocked in the test harness. No production task
history was modified.

Initial overloaded task_plan schema: 0/3 acceptance cases. Trace showed
invented plan_id fields, omitted max_steps, and direct tool execution that
bypassed durable authoring. Dedicated create_typed_plan and required
steps_now: guided and pause passed; natural-language case failed because
it authored an unnecessary empty plan file. Clarified authoring guidance:
guided 3/3 checkpoints (4.604 s), natural 3/3 (4.521 s), pause FAILED
(2/2 checkpoints instead of requested 1/2; 3.674 s). Both latter trials
passed 2/3 cases, with different failure modes. The model's selection of
scope is not independently verified by exact execution contracts.

Do not enable this feature in production. Next evaluate a distinct
intent/budget review stage, pause-boundary compliance and broader held-out
multi-step cases. Do not widen tool access or interpret successful tool
receipts as proof of semantic goal completion.

Focused authoring regression: 139 passed. Reports and exact traces are in
reports/jarvis-runtime-upgrade/typed-batches-20261213-011328/.
