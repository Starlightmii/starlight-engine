# Sequential 1,000-command Voice API benchmark

This catalog contains 40 benign task families, each with 25 deterministic inputs.
It covers 200 read/calculation cases, 300 file/data cases, 250 sandboxed programs,
and 250 HTML/application cases. It does not claim 1,000 unrelated capabilities.
Desktop media and physical speech require separate guarded tests.

The harness uses the production typed `/chat` handler on a temporary loopback
server with the installed local model. Each attempt gets fresh scratch files and
separate conversation history. No existing service is restarted, and replies
are silent. A Bubblewrap probe checks separate network and PID namespaces
and confirms a host-only sentinel is inaccessible before generated code runs.
Scripts and independent checks execute only in that sandbox. Host reads of
artifact metadata or text are bounded, and reject symlinks and other special
files. HTML structure, local assets and the browserless simulated counter
are checked independently; this is not a real-browser visual test.

From the project root:

```bash
/opt/starlight-venvs/moonlight-v2/bin/python3 scripts/starlight_voice_1000.py \
  --budget 24 --retry 1 --report reports/starlight-voice-api-1000-20261212.json
```

The optional retry uses the unchanged original inputs and a short diagnostic
derived from the verifier. It does not run model-provided instructions from an
earlier answer, alter the engine, relax the oracle, or upgrade a first-pass score.
A correct answer requires independent evidence where relevant. Successful
programs also face held-out inputs in several families.

Restart with the exact same command to resume. The adjacent
`starlight-voice-api-1000-20261212.journal.jsonl` holds every attempt event.
The summary is atomically updated after each attempt, includes first-pass and
recovered separately, and counts an interrupted attempt without starting an
unbounded loop. Use `--limit N` for a checkpoint-sized run. Changes to the fixed
catalog, relevant source, provider or budget require a separate report path.
For source changes keep the original run for comparison, not a hybrid score.

The optional `--describe` and `--probe-only` steps perform no model calls.
