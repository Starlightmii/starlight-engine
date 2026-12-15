# Starlight project agent milestone 6

13 December 2026 · Local experiment · Production rollout remains on hold

## What changed

The optional function repair strategy now shows the current implementation
on every attempt. It separates failing examples from collected passing
examples and includes the rejected code and its diagnostic on retry.
It resolves ordinary import aliases and qualified unittest identities.
This helps distinguish identically named functions in different files.
After three failed attempts, another directly implicated function can
take priority. Dynamic imports and indirect calls still leave ambiguity.

The focused worker compares the syntax tree after inserting a proposed
body with the intended tree before it starts a sandbox trial. It preserves
the original docstring, uses Python's physical line boundaries, and skips
ambiguous shared lines and overlong signatures. It rejects unintended
changes to surrounding definitions or multiline literal contents.

Both repair loops stop on recognized launcher failures. A blocked trial
cannot be adopted. An explicit resume can retest that candidate once
the launcher works. A failed final verification still prevents apply.
The benchmark checks isolated Python startup in an empty directory before
contacting the model. A failed check exits with code 2 and no accuracy
summary. Production services, model settings, feature defaults, voice
interfaces and project permissions were unchanged.

## Results

| Local check | Outcome |
|---|---|
| New evidence, edit scope and interruption tests | 22 passed |
| Focused offline run including the above | 45 passed, 1 sandbox integration test deselected |
| Backend before | 785 passed, 62 failed, 19 errors, 24 skipped in 43.59 s |
| Backend after | 808 passed, 61 failed, 19 errors, 24 skipped in 19.15 s |
| Comparison by test ID | No new failures or missing tests. One pre-existing public discovery test changed from failure to pass |
| Historical text replay | 72 initial prompts, 7 partial repair prompts, 75 of 75 historical body replacements reproduced exactly |
| Frozen evaluation files | Both SHA-256 checks passed |
| Live model evaluation | Deferred before inference. Bubblewrap could not create a NETLINK_ROUTE socket in this session |

The baseline wrote its complete XML and summary, then required interruption
during process shutdown. The final run exited 1. Existing failures include
blocked local sockets, Chromium integration and sandbox startup. The
19 fixture errors occurred while opening sockets. The restricted environment
also prevented a live local model connection. Timings here measure test
runs in this session and cannot establish a speedup.

The new loop tests feed synthetic launcher receipts and model replies to
the real session and registry. The replay reads historical diffs as text
and never executes them. Neither method establishes live model accuracy.
Keep general project repair disabled in production pending a fresh,
resource-admitted live evaluation. No additional host authority was added.

## Earlier milestone 5 evidence

| Prior cohort | Verified | First attempt | Median |
|---|---:|---:|---:|
| Development | 24/24 | 15/24 | 0.431 s |
| Validation | 22/24 | 16/24 | 0.421 s |
| Reused diagnostics | 15/24 | 9/24 | 1.282 s |

These scores came from the previous implementation. The diagnostic set
combines six records before interruption with 18 resumed records. All
three sets are now historical examples. An independent release evaluation
is still needed. The broader 1,000-command suite and 48 × 3 release check
were outside this offline verification.

## Files and reproduction

- engines/voice/brain/function_proposal.py
- engines/voice/brain/focused_repair.py
- engines/voice/brain/project_session.py
- engines/voice/brain/project_agent.py
- engines/voice/brain/sandbox_runner.py
- scripts/eval_project_agent.py
- engines/voice/tests/test_repair_evidence.py (new)
- docs/STARLIGHT_PROJECT_MILESTONE_6.md (this report)

Run from the repository root. The report folder contains the original
source snapshots, raw test logs, XML reports, comparison script and replay.

```sh
export PYTHONPATH="$PWD/engines/voice:$PWD/engines:$PWD"
py=/opt/starlight-venvs/moonlight-v2/bin/python3
out=reports/jarvis-runtime-upgrade/system-agent-m6-20261213
"$py" -m pytest -q engines/voice/tests/test_repair_evidence.py
"$py" -m pytest -q engines/voice/tests engines/tts/tests --tb=short
"$py" "$out/replay.py"
"$py" "$out/compare.py"
sha256sum -c reports/jarvis-runtime-upgrade/system-agent-m5-20261213/frozen.sha256
STARLIGHT_EXPERIMENTAL_FOCUSED_REPAIR=1 STARLIGHT_EXPERIMENTAL_FUNCTION_REPAIR=1 \
  "$py" scripts/eval_project_validation.py --repeats 3 --wait-idle 30
```

For rollback, leave the experimental project flags off. Compare modified
files with the corresponding snapshots in the report's before directory
and reverse only this milestone's changes. Preserve pending checkpoint
journals, user edits and the Git index.
