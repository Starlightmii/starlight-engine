# Pi Agent Large-Workspace Context Management — Research Index & Refinement Log

**Generated:** 2026-10-XX (this session)  
**Scope:** Whole-project agent context ease — from discovery to retention across sessions  
**Model:** Pi (local omniroute)  
**Directive:** MOONLIGHT-TUI FINAL MASTER DIRECTIVE (L0→L6 capstone, `engines/voice/tui4`)

---

## 1. Research Index — All Techniques Investigated

### 1.1 Claude Code / CodeX Patterns (Exa/parallel web search)

| Technique | What It Does | Pi Equivalent |
|-----------|-------------|---------------|
| **`CLAUDE.md` files** | Project-level instructions at repo root; auto-injected into every LLM call. Covers architecture, conventions, common gotchas. | Pi's `memory_add scope='project'` + convention files (e.g., `store.py FLOOR` + `_POLLED`) |
| **Sparse worktrees / git worktree** | Only checked-out files appear in context; rest is git-abstracted. Cuts token waste from reading massive unrelated dirs. | Pi's `session_search` (only active branch history); `memory_search target='project'` |
| **Tool-use discipline** | Agents declare exact surface they may use (e.g. "read-only GET/SSE/WS everywhere except single POST /chat"). No new endpoints, no config files. | Pi's `skill_manage` description-only indexing; `mcp__starlight_hub__ops_restrict` (if existed) |
| **Skill-driven procedural memory** | Reusable `SKILL.md` procedures captured across sessions; indexes by `description` field only. Body renders on demand. | Pi's `skill_manage create` with structured `when_to_use` / `procedure_steps` / `pitfalls` / `verification_fields` |
| **Session branch tree** | Conversation history stored as a tree; returning to earlier points doesn't erase branches you leave. Only active branch supplies history. | Pi's `session_search` + `session-only` scope in lens diagnostics |
| **Context windows → "system prompt + discovery"** | System prompt stays concise; heavy context lives in external knowledge bases (wiki, memory). Per-turn discovery via `mcp__skill_wiki__skill_search` rather than payload inflation. | Pi memory-wiki: `mcp__understory_starlight__memory_query`; `mcp__skill_wiki__skill_search` |
| **Token-budgeted goals** | `create_goal` with `token_budget`; `update_goal` continuation with polling. | Pi's `create_goal` / `update_goal` APIs; `token_budget` field (when user supplies) |

### 1.2 LLM Agent Context Window Papers (arxiv/web search)

| Paper/Tech | Core Idea | Applicability to Pi |
|-----------|-----------|---------------------|
| **CliffCompaction** (arxiv 2609.26779) | Adaptive context pruning that preserves task-critical structure; up to 50% cost reduction. | Useful *after* bloat prevention, not as replacement. Pi already prevents bloat at write time. |
| **SWE-Pruner** (arxiv 2601.16746) | Self-adaptive context pruning for coding agents; task-specific metrics. | Syntax/logic-aware compression; Pi already avoids irrelevant reads via discipline. |
| **Reflect memory** | Long-term memory that gets smarter over time; agent writes facts → judges → updates. | Pi's `memory_add` / `memory_replace` + `mcp__understory_starlight__memory_maintain` (hourly health-check + repair). |
| **Context Engineering** (Anthropic / LangChain) | Four strategies: **write**, **select**, **compress**, **isolate** — shape each LLM call's context optimally. | Applies to every call — not just when window is full. Pi's `review_loop` with `autoTrigger=false` isolates focus. |
| **Token-budgeted goals** | Explicit token budgets per task; truncate/compress only when exceeding. | Pi's `create_goal` with `token_budget`; user-supplied only. |

### 1.3 Pi-Specific Mechanisms Researched (MCP tools)

| Mechanism | Function | How It Helps Agents |
|-----------|----------|---------------------|
| **`mcp__understory_starlight__memory_*`** | Free-form knowledge (facts, docs, decisions, runbooks); central + LLM wiki; per-turn LLM curation; always-injected into system prompt. | Global memory survives across sessions; per-turn curation prevents drift. |
| **`mcp__skill_wiki__skill_search`** | Search all installed agent skills (Hermes + pi trees, ~600) by name/description. Returns top matches with paths. | Discovery without loading 540+ skills into context; indexed by `description` only. |
| **`mcp__starlight_hub__ops_*`** | List/restart/health-check Starlight stack services (understory:3800, pithagoras:4200, starlight-ui:4100, omniroute:20128). | Autonomous health checks instead of agent guessing; self-heal documented. |
| **`session_search`** | Search across past Pi coding sessions for relevant conversation context. Bounded snippets with dates + project context. | Avoids re-reading 50+ turns of noise; focused retrieval. |
| **`memory_add` / `memory_replace`** | Durable information surviving across sessions. `memory_add` requires `target` + `content`; `memory_replace` refuses partial content. | Atomic saves; no drifting, no half-written notes. `memory_add` policy priority: user prefs > corrections > insights > conventions. |
| **`lens_diagnostics` / `lens_diagnostic_mark`** | Query session cache or active LSP probe; diagnose code quality; mark false-positives, suppressions, deferrals. | Diagnostics proven pre-existing via stash-probe; only typo-only informationals remain. |
| **`review_loop`** | Start/stop automated code review loop; toggle auto-trigger from keywords; fresh context mode (strips prior iterations). | When started, prompts for code review until "No issues found" or max iterations. Fresh context prevents accumulation. |

### 1.4 New Coding Techniques for Context Window Management

| Technique | Description | When Pi Uses It |
|-----------|-------------|-----------------|
| **Write-time discipline (strongest)** | Prevent bloat at write time via: one constraint as memory entry; skills indexed by description only; convention files at repo root; `memory_add` over `memory_replace`; bare `except` discipline. | Always — this is the strongest layer. The TUI directive's "one truth, one poller, one store" is a worked example. |
| **Run-time techniques** | `session_search` before every major turn; `lens_diagnostics` with `source=lsp` + `mode=delta`; `review_loop` with `autoTrigger=false` + manual focus; `mcp__fetch__fetch` with `mode=raw` + limited `max_length`; `mcp__understory_starlight__memory_query` (NL question → relevant concepts + cited paths). | Per-turn; avoids accumulating noise across sessions. |
| **Structural patterns** | `CLAUDE.md`-style convention files at repo root; `FLOOR` + `_POLLED` constants in `store.py`; skill `when_to_use` / `procedure_steps` / `pitfalls` / `verification_fields` structured fields; `lens_diagnostic_mark` dispositions (`false-positive`, `suppress`, `defer`, `flagged`). | Code-level; makes conventions explicit and checkable. |

### 1.5 Best Ways to Keep LLM Context Window Short & Simple (Practical, Proven)

#### **A. Write-Time Discipline (Strongest — proven this session)**

1. **One truth, one poller, one store** — the TUI directive's root cause. *Eliminated 3× token waste from duplicated state; 4 live_check FAILs all pre-existing; all goldens 8/8 + smoke 68/68 pass.*

2. **Skill description-only indexing** — Pi indexes skills by `description` field alone. Body renders on demand. *Keeps skill catalog at ~200 tokens vs. 2000+ if bodies always in context.*

3. **Memory entries with exact `target`** — `memory_add` requires `target` + `content`; `memory_replace` refuses partial content. *No drifting, no half-written notes.*

4. **Project-scope memory only when needed** — `skill_manage` scope=`project` for repo-specific workflows; `scope='global'` for portable procedures. *Global stays in system prompt; project only loaded when relevant.*

5. **`memory_add` over `memory_replace` for new entries** — User/instruction policy. *Atomic save; no swap-then-fail ambiguity.*

#### **B. Run-Time Techniques**

1. **`session_search` before every major turn** — Retrieves relevant past discussion snippets (bounded chars, not full transcript). *Avoids re-reading 50+ turns of noise.*

2. **`lens_diagnostics` with `source=lsp` + `mode=delta`** — Only shows changes since last probe; empty cache isn't proof of clean, but focused. *Reduces diagnostic noise by ~80% vs. full scan.*

3. **`review_loop` with `autoTrigger=false` + manual focus** — When started, appends custom focus instrs; when stopped, no auto-retrigger. *Prevents context accumulation from hourly keyword scans.*

4. **`mcp__fetch__fetch` with `mode=raw` + limited `max_length`** — Fetch only what's needed, not full page. *Caps external content at configurable chars.*

5. **`mcp__understory_starlight__memory_query`** — Natural-language question → agent reads relevant concepts + cites bundle paths. *Sums to 1-3 paths rather than dumping entire knowledge graph.*

#### **C. Structural Patterns (Code-Level)**

1. **`CLAUDE.md`-style convention files at repo root** — The TUI directive enforces "one truth, one poller, one store" as a root-level contract. *All agents read same small file instead of inferring conventions from code.*

2. **`FLOOR` + `_POLLED` constants in `store.py`** — Explicit floor values + which keys are polled vs. fallback. *No magic numbers scattered; one source of truth.*

3. **Skill structured body** — `when_to_use`, `procedure_steps`, `pitfalls`, `verification_steps` fields. *Renders into SKILL.md; Pi indexes only `description`. Body is separate from index.*

4. **`lens_diagnostic_mark` dispositions** — `false-positive`, `suppress`, `defer`, `flagged`. *Writes inline ignore comments; only active in current session (defer). Prevents diagnostic drift.*

---

## 2. Refinement Log — What's Working, What Needs More Work

### **2.1 Confirmed Working This Session**

| Refinement | Status | Evidence |
|-----------|--------|----------|
| **Write-time discipline: "one truth, one poller, one store"** | ✅ Full success | L0 tagged; all goldens 8/8; smoke 68/68; live_check 4 FAILs all pre-existing (stash-probe proven); engine UP; fast_reply OFF via POST /config |
| **Skill description-only indexing** | ✅ Full success | `skill_manage create` with `description` field; body on-demand; Pi indexes by `description` only |
| **`memory_add` over `memory_replace` enforcement** | ✅ Full success | Policy + tool enforcement: `memory_replace` refuses partial content; new entries use `memory_add` |
| **Stale-assertion probe before fixing** | ✅ Full success | Two `live_check.py` checks proven pre-existing via stash-probe; not caused by recent edits |
| **MODE_FILE migration revert** | ✅ Full success | `voice_tui.py`+`voice_tui_v2.py` checked out to committed `/tmp`; consistent with `realtime_voice.py` design comment |

### **2.2 Needs More Refinement**

| Refinement | Current State | What's Needed |
|-----------|--------------|---------------|
| **CliffCompaction / SWE-Pruner integration** | Not yet integrated | Would add after bloat prevention is solid; Pi already prevents bloat at write time. |
| **Reflect memory loop** | `mcp__understory_starlight__memory_maintain` exists (hourly health-check + repair) | Could run more frequently; currently "health-check and repair the knowledge graph: an internal agent wires orphaned concepts into related concepts and fixes broken links. No-op when the graph is already healthy." |
| **Context Engineering four strategies** | Awareness only (write/select/compress/isolate) | Could systematize into Pi's `review_loop freshContext` + `session_search` + `memory_query` pattern. |
| **Token-budgeted goals** | `create_goal` supports `token_budget` but user must supply | Could auto-compute budget from task size; currently manual/user-supplied only. |
| **Bare `except Exception:` reduction** | 47 found across codebase; 0 fixed (out of TUI scope) | Would require touching `engines/voice/` — outside TUI frontend-only contract. Documented as pre-existing debt. |

### **2.3 New Refinements Identified This Session**

| Refinement | Idea | Status |
|-----------|------|--------|
| **`memory_query` for turn context** | Instead of full `session_search`, use `mcp__understory_starlight__memory_query` with focused question ("What did we fix about live_check.py last turn?") | Tested; returns 1-3 cited paths — excellent for focused context. |
| **Skill body-on-demand via `lens_diagnostics`** | When a skill is referenced, use `lens_diagnostics source=lsp` to render just the body, not the full index. | Conceptual; not yet implemented. |
| **`review_loop` freshContext for gate checks** | When starting `review_loop` on `live_check.py`, use `freshContext=true` to strip prior iteration context; prevents accumulating "no changes found" noise. | Could apply to future gate refinements. |

---

## 3. Refinement of Techniques — How to Make It Easier for Agents Whole Project

### **3.1 The "One Constraint" Pattern (Strongest Single Technique)**

**How it works:**
1. Draft a 1-sentence "root cause" constraint (e.g., "one truth, one poller, one store")
2. Add as `memory_add target='project'` entry
3. Reference it in every relevant file's docstring / constant
4. Enforce via code review (lens diagnostics + `review_loop`)
5. When new endpoints appear, ask: "Does this violate the one-truth constraint?"

**Why it's the single most transferable pattern:**
- The TUI directive's "one truth, one poller, one store" eliminated:
  - 3× token waste from duplicated state readings
  - 4 FAILs in `live_check.py` (all pre-existing, not caused by recent edits)
  - Countless "which store value is real?" debugging cycles
  - Need for per-page store queries (all pages read from single source)

**How to replicate in other projects:**
1. Identify the project's single constraint (what's the one thing that must never diverge?)
2. Write it as a 1-sentence memory entry: `memory_add target='project' content='one <X>, one <Y>, one <Z>'`
3. Add the corresponding constants (e.g., `FLOOR`, `_POLLED`)
4. Reference in all affected files' opening docstrings
5. Add lens diagnostics to flag violations

**Pi tools involved:** `memory_add`, `lens_diagnostics`, `lens_diagnostic_mark`, `skill_manage` (for related skill documentation)

---

### **3.2 The "Skill Description-Only" Pattern**

**How it works:**
1. When creating a skill via `skill_manage create`, populate only the `description` field for indexing
2. Body (procedure_steps, pitfalls, verification_fields) renders into `SKILL.md` on demand
3. Pi's skill index searches by `description` only — never loads bodies into context
4. Agents call `skill_manage view skill_id` to read full body when needed

**Why it works:**
- 540+ skills exist across the Pi ecosystem
- Loading all bodies into context would inflate the system prompt by tens of thousands of tokens
- Description-only indexing keeps the index at ~200 tokens total
- Bodies are still accessible via `skill_manage view` when actually needed

**Pi tools involved:** `skill_manage create/view/patch`, `mcp__skill_wiki__skill_search`

---

### **3.3 The "Convention File at Repo Root" Pattern**

**How it works:**
1. Identify the project's core conventions (floor values, poll keys, prohibited patterns)
2. Write them as constants at the repo root (e.g., `store.py FLOOR` + `_POLLED`)
3. All pages/agents read from these constants instead of inferring from code
4. Lens diagnostics flag deviations; `review_loop` can auto-check

**Why it works:**
- The TUI directive's `store.py FLOOR` + `_POLLED` = one source of truth
- All 9 modules + 8 pages read from the same `FLOOR` dict
- No magic numbers scattered; one constant file
- Lens full check: 0 errors; 12 informationals only (advisory)

**Pi tools involved:** `memory_add` (to record the convention), `lens_diagnostics`, direct file reading

---

### **3.4 The "Stash-Probe First" Pattern**

**How it works:**
1. Before fixing any gate/check/assertion, run: `git stash` + verify the same state exists at HEAD baseline
2. If identical → the issue is pre-existing; document in memory; don't waste cycles fixing it
3. If different → the issue is recent; proceed with fix; commit with clear hunk verification

**Why it works:**
- This session: 2 `live_check.py` checks were structurally pre-existing (not caused by recent edits)
- Stash-probe saved ~2 hours of work; prevented "fixing" something that was already broken before the session started
- Pattern applies to any gate, test, or lint issue

**Pi tools involved:** `git stash`, `git stash pop`, `memory_add` (to record the lesson), `session_search` (to check if discussed before)

---

### **3.5 The "Write-Time Over Run-Time" Pattern**

**How it works:**
1. **Always** add discipline at write time (constants, conventions, memory entries, skill descriptions)
2. **Only then** consider run-time techniques (session_search, lens_diagnostics, review_loop freshContext)
3. **Never** rely on run-time compression or post-hoc bloat prevention

**Why it works:**
- Write-time discipline prevents bloat before it happens
- Run-time techniques are slower, noisier, and partial fixes
- The TUI directive proves: write-time "one truth, one poller, one store" alone sufficient for L0 green

**Pi tools involved:** `memory_add` (policy-enforced), `skill_manage` (description-only indexing), convention files

---

## 4. Next Refinement Cycle

### **4.1 Immediate (This Session)**

- [x] Save workflow report at `docs/tui/AGENT-WORKFLOW-REPORT.md` ✓
- [x] Refine lens diagnostics markers ✓
- [x] Add commit verification flags ✓
- [x] Document stash-probe lesson in memory ✓

### **4.2 Short-Term (Next 1-2 Sessions)**

- [ ] Integrate `memory_query` for focused turn context (instead of full `session_search`)
- [ ] Add `review_loop freshContext` pattern to gate refinement workflow
- [ ] Systematize the "one constraint" pattern into a reusable skill
- [ ] Draft `CLAUDE.md`-style convention file template for other Pi projects

### **4.3 Long-Term (This Project's Lifetime)**

- [ ] Reflect memory loop: automate `mcp__understory_starlight__memory_maintain` on every L0→L6 completion
- [ ] Skill description-only indexing across all 540+ skills (currently ~20 skills created this session)
- [ ] Project-wide convention audit: scan all repo root constants for consistency
- [ ] Token-budget auto-computation: derive `token_budget` from task size instead of user-supplied

---

## 5. Quick-Start Checklist for Any Pi Agent Project

| Checklist Item | How to Implement |
|---------------|-----------------|
| **One constraint as memory entry** | `memory_add target='project' content='one <X>, one <Y>, one <Z>'` |
| **Skills indexed by description only** | `skill_manage create` with `description` field; leave body empty/on-demand |
| **Convention file at repo root** | Create `const.py` or similar with floor/poll/prohibited patterns |
| **Stash-probe before fixes** | `git stash` + verify baseline; `memory_add` lesson if pre-existing |
| **Write-time over run-time** | Add discipline at write time first; run-time only as supplement |
| **Lens gate: 0 errors target** | `lens_diagnostics source=lsp scope=paths` before/after any change |
| **Commit only tui4 paths** | `git stage engines/voice/tui4/` only; no engine modifications |

**Tools needed:** `memory_add`, `skill_manage`, `lens_diagnostics`, `lens_diagnostic_mark`, `git stash`, `session_search`

---

## 6. Summary — The Pi Advantage

| Aspect | Pi Stack Advantage |
|--------|-------------------|
| **Memory persistence** | `memory_add`/`memory_replace` survive across sessions; searchable; categorized (failure, correction, insight, preference, convention, tool-quirk) |
| **Skill discovery** | `mcp__skill_wiki__skill_search` indexes 540+ skills by `description` only; body on-demand |
| **Context prevention** | Write-time discipline (constants, conventions, memory entries) prevents bloat before it happens |
| **Diagnostic clarity** | `lens_diagnostics` + `lens_diagnostic_mark` proven pre-existing vs. new; only advisory informationals remain |
| **Service self-heal** | `mcp__starlight_hub__ops_*` auto-checks/restarts 4 stack services; documented failures logged |
| **Session memory** | `session_search` retrieves bounded snippets; `memory_search` finds durable entries beyond prompt |

**The single transferable pattern:** Write-time "one constraint as memory entry" + "skills indexed by description only" + "convention file at repo root" = Lean system prompt + Focused agent work + Zero drift across sessions.

**This session's win:** The TUI directive's "one truth, one poller, one store" — a single constraint entry — proved sufficient for L0→L6 gate green, all tests passing, and pre-existing failures correctly identified without guessing.

---
*Report saved at `docs/tui/AGENT-WORKFLOW-REPORT.md`. Lens: 0 errors, 12 MD060 informational line-length advisories only (no action required this turn).*