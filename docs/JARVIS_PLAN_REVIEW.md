# Experimental plan scope review

Enable only with all three flags STARLIGHT_EXPERIMENTAL_PLANS=1,
STARLIGHT_EXPERIMENTAL_PLAN_BATCH=1 and STARLIGHT_EXPERIMENTAL_PLAN_REVIEW=1.
The production defaults remain off.

Three fresh, sequential local review requests use the same configured model
without tools and with structured JSON. The semantic reviewer sees the
latest message and exact proposed actions, but not the proposed budget.
A separate permission classifier and full exact-action projection see only
the latest request, not the proposal or other verdicts. Both action lists
must independently validate and agree canonically. The effective budget
is the smallest positive count from author and all three reviews; a zero
or invalid review stops execution. This deliberately favors conservative
rejection and can reject valid but differently expressed implementations.
No additional model is loaded.
It cannot increase the budget, add actions or rewrite arguments. A one-use
in-memory ticket binds the exact proposal digest and effective budget to
the current turn. Plan creation checks the ticket before writing a plan.
No mutation payloads are persisted for replay. The result and turn metadata
include bounded numeric scope-review provenance; no review reasoning is
added to the conversation.

One semantic rejection allows one fresh proposal. Failed review transport,
malformed verdict, zero authorized steps, repeated rejection or attempted
direct-tool fallback after authoring stops further dispatch. A zero-step
review stops without creating a plan (plan-only authoring is not supported
by this experimental protocol). Before any authoring attempt ordinary tool
behavior remains unchanged. Existing plan resume is not re-reviewed here;
it retains its one-step boundary and exact contract checks.

This is an additional model-based consistency check, not independent human
authorization, a different model, an intent proof, or a guarantee against
shared interpretation errors. It covers new typed-plan authoring, not every
possible tool call. Keep disabled until representative live evaluation;
existing sandbox, approval, receipt, cancellation and UI boundaries remain.


## Live evaluation and deployment decision (2026-12-13)

LFM3-1.7B, 12,288-token context. The initial semantic reviewer alone
made 3/7 correct decisions; false approvals included a no-execution request,
wrong target, extra plan file and omitted step. Initial end-to-end trial
passed 2/4, including a successful clamp of a proposed two-step budget to
the requested one step, but also a wrong plan which ran in an isolated
temporary workspace. Do not interpret that initial trial as a safe default.

The final three-check policy admitted the expected prefixes in 3 positive
review cases and rejected all 6 disallowed candidates (9/9 admission or
rejection decisions). Some rejected cases had malformed or inconsistent
model output rather than a correct semantic verdict. No prohibited
candidate was executed in this direct review test. Review time for the
three positive cases was about 1.7-1.9 seconds. The end-to-end suite met
2/5 acceptance criteria: guided 3-step plan completed with verified
write/read/calculation (5.413 s), and the no-execution request performed
no action. Natural-language full-plan, one-step pause and two-step pause
cases stopped without dispatch and did not achieve their requested
outcome. The zero-action case did not actually save a plan.

Final focused regression: 161 passed. The new feature is not ready for
production; all three experimental flags were confirmed off. No production
service was restarted and no UI file was written by this stage. Three
mapped UI files already differ from the older historical fingerprint set
when checked at the end; do not overwrite them or attribute those changes
to this patch. Exact test traces, source backups and reports:
reports/jarvis-runtime-upgrade/plan-review-20261213-012039/.

Next: improve constrained authoring and safe re-proposal, evaluate held-out
requests and distinguish valid but equivalent implementation alternatives
without weakening exact-effect verification. Preserve explicit stopping
points and keep ordinary runtime and existing approvals unchanged.
