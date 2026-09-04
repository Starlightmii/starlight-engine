# Plan: Textual TUI research via subagents (feed tui4's next polish pass)

**Date:** 2026-09-04 · **Repo:** `/home/starlight/Projects/starlight` · **Owner:** Starlight

## Goal

Research Textual TUI best practices on the internet using parallel subagents, then distill the findings into a concrete improvement backlog for `engines/voice/tui4/` (Textual 0.89, moonlight-purple Mono theme).

## Current context / assumptions

- tui4 SHIPPED: `engines/voice/tui4/` — `app.py` (StarlightApp), `pages/dash.py` (v1-look dashboard: pipeline chips, state ring, wake bars, event feed), `pages/` chat/workers/miclab/settings/doctor, `theme.py` + `theme.tcss` (v1 palette: moonlight purple `#b48eff`-family, zero_two pink, cyan accent, `█░` bar helper).
- Tests: `engines/voice/tui4/smoke_test.py` (21 checks) + `live_check.py` (8 checks), run from repo root with `/opt/starlight-venvs/moonlight-v2/bin/python` (needs `sys.path.insert(0, ".")` — already in both).
- Engine on `http://127.0.0.1:8760` (`/health`, `/stats`) — live_check needs it up: `systemctl --user status starlight-voice-loop`.
- Textual is pinned at 0.89 in the moonlight venv (`/opt/starlight-venvs/moonlight-v2/`). **Do not** upgrade Textual as part of research — findings must note "works on 0.89" or be filed as upgrade-candidate.
- User taste: modern minimal glass (Inter, Linear/Vercel feel) — NOT sci-fi (no Orbitron/neon/bracket glyphs), not sparse — ultra-textured, detailed, every element animated.
- The implementer has ZERO context. All paths below are absolute-anchored to the repo root `/home/starlight/Projects/starlight`.

## Architecture / proposed approach

Spawn 4 parallel research subagents via `delegate_task` (each web-capable, isolated context): (1) Textual 0.89 animation/motion patterns, (2) widget composition + layout craft for dashboard TUIs, (3) Textual ecosystem showcase apps (what top projects do), (4) performance + testing patterns (pilot, snapshots, SVG export). Each returns a digest of **actionable patterns with URLs**. A 5th, cheap synthesis step (parent, no subagent) merges digests into a scored backlog written to `engines/voice/tui4/RESEARCH.md` and, where trivial, opens TODO anchors in code. No code changes beyond that doc in this task.

## Step-by-step tasks

### T1 — Pre-flight: confirm versions and repo state (2 min)

```bash
cd /home/starlight/Projects/starlight
/opt/starlight-venvs/moonlight-v2/bin/python -c "import textual; print(textual.__version__)"
git log --oneline -3   # expect 226a5ef (v1 dashboard look) at or near HEAD
```
Expected: `0.89...` and clean-ish tree. If Textual ≠ 0.89.x, STOP and record actual version — subagent prompts must quote it.

### T2 — Spawn 4 research subagents in ONE `delegate_task` call (parallel)

Each task gets this shared context block (verbatim, plus its own goal):

> You are researching for a Textual TUI app pinned at Textual 0.89, Python 3.11, run in foot terminal on Arch. The app is a voice-engine dashboard (pipeline chips, live meters, event feed, page tabs) themed "moonlight purple / minimal glass, animated, dense". Return a markdown digest: each finding = (pattern name, 1-2 sentence what/why, minimal code snippet ≤15 lines verified against Textual 0.89 docs/source, source URL, adopt/adapt/skip verdict). Max 8 findings. No fluff, no generic advice.

- **S1 motion:** goal = "Find Textual 0.89 animation techniques: `animate()`, tween transitions, `@work` + interval-driven redraws, CSS transitions in TCSS, keyframe-ish tricks. Include how to animate bar fills, chip color pulses, opacity fades without jank. URLs to textual docs + GitHub examples."
- **S2 composition:** goal = "Find layout/composition craft for dashboard TUIs in Textual: `Horizontal/Vertical/Grid`, `place_dock`, custom Widget subclasses, dynamic height rows, panel borders/labels/subtitles, scroll affordances. Focus on making dense dashboards readable at 100×30 and 80×24."
- **S3 showcase:** goal = "Find 3-5 well-regarded open-source Textual TUI apps/dashboards (GitHub), skim their code, and extract concrete techniques worth stealing (visual or architectural). Each with repo URL + file path."
- **S4 perf+tests:** goal = "Find Textual testing & performance best practices: `run_test`/Pilot patterns, snapshot testing (`textual-dev`), `export_screenshot`, avoiding re-render storms (reactive watchers, `refresh()` throttling, layout caching). Note what changed after 0.89 if anything, flagged clearly."

Verification: `delegate_task` action=`list` shows 4 children `completed`; digests returned in one batch message. If a child returns <3 findings, re-spawn just that one with "return at least 5 findings" appended.

### T3 — Synthesize into backlog doc (5 min, parent)

Write `/home/starlight/Projects/starlight/engines/voice/tui4/RESEARCH.md`:

- Header: date, Textual version, subagent count.
- One section per theme (Motion / Composition / Showcase steals / Perf+Tests).
- Each item: pattern, snippet, URL, and a **backlog mapping** — which tui4 file it applies to (`app.py`, `pages/dash.py`, `theme.tcss`, …) and effort (S/M/L).
- Bottom: "Top 5 quick wins" table (item, file, effort, expected visual payoff), filtered by user taste (animated + dense, no sci-fi).

### T4 — Sanity-check findings against actual code (5 min)

For each "Top 5 quick win", open the named file and confirm the anchor point exists (e.g. if a win targets `#event-feed`, `grep -n "event-feed" engines/voice/tui4/pages/dash.py` must hit). Strike any win with no real anchor — protects the implementer from hallucinated patterns.

### T5 — Commit (1 min)

```bash
cd /home/starlight/Projects/starlight
git add engines/voice/tui4/RESEARCH.md
git commit -m "tui4: research digest — Textual patterns backlog (4 subagents)"
```
Expected output: commit hash. Do NOT push (origin push is `starlight <branch>:main` flow, separate decision).

## Tests / validation

- T2: children all `completed`, each digest ≥3 findings with URLs.
- T4: every quick-win's grep/anchor check passes (command shown in plan).
- Existing suites must stay green after T5 (research doc only, but cheap to prove):
  `cd /home/starlight/Projects/starlight && /opt/starlight-venvs/moonlight-v2/bin/python engines/voice/tui4/smoke_test.py` → last line `ALL PASS`.

## Risks, tradeoffs, open questions

- **Version drift:** much Textual content on the web targets ≥0.90/1.x; S4 must flag it. Risk mitigation: every finding carries a 0.89-compat verdict; findings without one get dropped at T3.
- **Subagent hallucination:** snippets may be invented. Mitigation: T4 anchors every quick win to real code; unanchored items struck.
- **Taste mismatch:** research may push toward flashy/neon. Mitigation: taste filter line is in every subagent prompt and at T3.
- **Open question:** should an actual Textual upgrade to a newer stable land first (bigger surface, snapshot churn)? Parked — this task is research-only; it feeds that decision rather than making it.
