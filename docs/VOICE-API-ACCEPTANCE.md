# Voice API command acceptance

The 100-case suite tests the real voice loop's typed HTTP path and bundled local
model. It mounts the same production POST /chat handler on a temporary loopback
port. The installed voice service remains untouched. Test replies are silent;
the suite does not start a microphone stream or play external media.

```bash
P=/opt/starlight-venvs/moonlight-v2/bin/python3
PYTHONPATH=engines/voice:engines:. "$P" scripts/eval_agent_workflows.py \
  --voice-api --suite 100 --budget 24 --report reports/voice-api-retest.json
```

The runner writes an incremental JSON report. Use a different report name for
each rerun so the original failures remain inspectable. Add `--start 41 --count 20`
to test a bounded slice, or `--case clock-02` to rerun one case.

Files, chat history, and Python executions are isolated per case. Generated
artifacts are rerun independently to prove output; an assistant saying that a
tool worked is not a pass. The case families cover arithmetic, read-only file
lookup, writing/editing and running scripts, terminal clocks, build-and-test,
CSV/JSON reports, sort/deduplication, and read-plus-calculation. Alphabetic order
and comma formatting are checked exactly where requested.

This is not a microphone-to-speaker, remote web playback, or unrestricted host
automation benchmark. The `youtube-chrome-dry-run` case tests browser selection
without claiming playback.

## Desktop spot checks

The file spot check at `reports/agent-voice-file-spot-20261212.json` verified
creation and a real run of a Python file in a disposable workspace. The media
attempt at `reports/agent-voice-youtube-spot-20261212.json` did not reach an
accepted playback call. The random-song adapter now starts a named search
for a fresh selection instead of resuming existing media. Its focused tests
exercise browser and playback receipts; they are not proof of live audio.
Do not interrupt an already playing session merely to run a smoke test.


## Exact output checks

The isolated terminal tool accepts an optional `expected_output`. It compares
the observed combined output against the supplied expectation, ignoring only
one final newline. Whitespace inside the output remains exact. A nonzero exit
or incomplete capture cannot count as a match. The result explains the first
difference rather than interpreting successful execution as correct output.

Revising the assertion alone reuses observed output and never repeats a
command. After changing a workspace file, rerun the failing command to
verify the new artifact. If a failed command has not been reverified, a
different successful command does not make the activity complete.

The bundled local model gets one bounded chance to repair an unresolved check
after modifying a workspace artifact. It receives the original result and
chooses whether to use tools again. No command is replayed automatically.

The report field `exact_terminal_checks` counts assertions requested by the
model. Independent acceptance checks still determine each case's score and
are unchanged when the model omits or supplies a wrong assertion.


## Plain-list format receipts

When a request explicitly calls for a plain delimited list with no spacing,
the engine can validate a direct run of an artifact created or edited in the
same isolated turn. It detects multiple lines, empty fields and whitespace
at field boundaries without rewriting the output or interpreting it as a
command. CSV, quoted fields, and explicitly allowed blank values are outside
this validator. Compound shell commands and unrelated checks are not judged
by this rule. The independent benchmark still checks the values, order, and
exact expected output regardless of whether this validator applies.

`observed_format_checks` reports whether the narrow runtime validator actually
ran. It does not affect the benchmark oracle. A controlled-provider HTTP
regression can prove the rule works without implying the live model always
chooses a command shape the rule supports.
