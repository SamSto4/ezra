# Ezra — Decision Log

Decisions that change or clarify the original spec (Google Doc "A.I. Agent execution").
Where this log and the spec disagree, this log wins.

Status values: **Accepted** (decided by the user) · **Proposed** (recommended, awaiting the user's decision).

| ID | Decision | Status |
|----|----------|--------|
| D-001 | Split "benchmark" into four named concepts | Accepted |
| D-002 | One verdict model, with a mapping between layers | Accepted |
| D-003 | Gate-based passing instead of a weighted-average threshold | Accepted |
| D-004 | Three separate loop counters (no clash between Tester and Guardian) | Accepted |
| D-005 | Rename Code Joe's "Creator" sub-agent to **Builder** | Accepted |
| D-006 | Ezra approves autonomously | Accepted |
| D-007 | Risk-tiered Guardian review | Accepted |
| D-008 | Build order flipped: slice → traces → standards | Accepted |
| D-009 | Which decisions come back to the user, by importance | Accepted |
| D-010 | Runtime and scope: local Python, Claude-only, Learner logs Ezra only | Accepted |
| D-011 | User interface: build UI v1 at the start of Phase 2; Phase 1 keeps the core UI-ready | Accepted |
| D-012 | Learning goals: router experiment; observable memory and patterns; learning-vs-control experiment | Accepted |
| D-013 | Standard format and storage; only user-stated Standards before Phase 3 | Accepted |
| D-014 | Quality Rubric v1: versioned config, reweighted, anchors, critical failures, agent checks | Accepted |
| D-015 | Builder can't change test configuration files | Accepted |
| D-016 | Shrink a call to fit the budget before holding | Accepted |
| D-017 | Planner department: tasks, reminders, events, clash check | Proposed |
| D-019 | Build order v2: finish the full agent framework first | Accepted |
| D-020 | Scope widened: Google, file access, Learner learns about the user, Mac app | Accepted |
| D-021 | Guardian checks every agent task, and every change before it runs | Accepted |
| D-022 | Rerun cap for fixable REVISEs, and Guardian fixes a·b·c | Decided: no change |

---

## D-001 — Four concepts replace the word "benchmark"  *(Accepted)*

The spec used "benchmark" for three different things. From now on the bare word is retired, and each concept has its own name, owner and lifetime.

| Name | What it is | Scope | Written by | Lifetime | Spec section it replaces |
|------|-----------|-------|------------|----------|--------------------------|
| **Standards** | Durable, reusable requirements: "how the user wants things done" | Global · Department · Project | User (confirmed) or Learner (proposed) → Guardian validates → Ezra activates | Versioned, long-lived | Standards Library + global/department/project "benchmarks" (§4.2, §4.3, the "first prompt") |
| **Acceptance Criteria** | What "done" means for *this one task*, derived from the request + applicable Standards | Task | Ezra, at task creation | Snapshotted into the TaskEnvelope; frozen for the task | Task-specific "benchmark snapshot" (§4.3) |
| **Quality Rubric** | The scoring instrument Guardian uses to grade outputs (7 categories, 1–5 anchors) | Applied to any text output | Ezra owns; changes via governance | Versioned | "Global Text Output Quality Benchmark" |
| **Model Evals** | Test suites that qualify a model for a specific operation | Model × operation | Ezra owns; Learner proposes cases | Versioned; results immutable | Model Routing addendum "benchmark suites" |

**Single severity scale** (used by Standards, Acceptance Criteria and Rubric failures):

| Severity | Meaning | Effect |
|----------|---------|--------|
| `critical` | Violating it makes the output unusable, unsafe or misleading | Automatic fail regardless of score |
| `major` | Materially reduces usefulness or correctness | Must be fixed before PASS |
| `minor` | Noticeable but doesn't affect the outcome | Logged as a note; does not block |

The template's `critical/high/medium/low` scale is retired: `high` maps to `major`, and `medium` and `low` map to `minor`.

**Glossary of storage names (for later code):** `standards`, `standard_versions`, `acceptance_criteria`, `rubrics`, `rubric_versions`, `model_evals`, `model_eval_results`.

---

## D-002 — Verdict mapping  *(Accepted)*

The documents used three vocabularies. They now live at **three separate layers**, and only one layer controls flow.

| Layer | Who produces it | Values | Controls flow? |
|-------|-----------------|--------|----------------|
| 1. **Test result** | Tester (inside Code Joe) | `tests_pass` · `tests_fail` · `tests_error` | Only inside Code Joe (internal iterations, see D-004) |
| 2. **Quality grade** | Guardian, from the Rubric | `excellent` · `pass` · `conditional` · `fail` | No. It's an input to Layer 3 and is recorded for Learner and Model Evals |
| 3. **Guardian verdict** | Guardian | `PASS` · `REVISE` · `HOLD` · `ESCALATE` | **Yes. It is the only verdict that moves a task** |

The old Code Joe diagram labels map as **Pass** → `PASS`, **Correction** → `REVISE` and **Fail** → `ESCALATE`.

### Verdict decision table

Guardian evaluates the rules **top to bottom; the first match wins**.

| # | Condition | Correction budget left? | Guardian verdict |
|---|-----------|------------------------|------------------|
| 1 | An authorization or permission requirement is unresolved | any | `HOLD` |
| 2 | Issue cannot be safely fixed automatically (ambiguous request, needs user input, irreversible action already taken) | any | `ESCALATE` |
| 3 | Any `critical` failure, including an unmet `critical` Acceptance Criterion | yes | `REVISE` |
| 4 | Any `critical` failure, including an unmet `critical` Acceptance Criterion | no | `ESCALATE` |
| 5 | *(graded outputs only)* Grade `fail` | yes | `REVISE` |
| 6 | *(graded outputs only)* Grade `fail` | no | `ESCALATE` |
| 7 | Any unmet `major` Acceptance Criterion or `major` finding (e.g. a broken test run), **or** *(graded outputs only)* grade `conditional` | yes | `REVISE` |
| 8 | Any unmet `major` Acceptance Criterion or `major` finding (e.g. a broken test run), **or** *(graded outputs only)* grade `conditional` | no | `ESCALATE` (Ezra may deliver with caveats) |
| 9 | Everything else: no critical failures, all `major` criteria met, and *(if graded)* grade `pass` or `excellent` | any | `PASS` (any `minor` issues attached as notes) |

**Major findings (approved by the user 2026-11-20):** rows 7–8 also count a `major` *finding* (a problem outside the criteria, e.g. a broken test run) the same as an unmet `major` criterion. Implemented in `guardian/verdict.py`.

**Unverifiable counts as unmet.** If Guardian can't find evidence that a criterion is met (`cannot_verify`), it's treated as `unmet` at that criterion's severity. Evidence beats assumption.

**What happens after each verdict:**
- `PASS`: the output returns to Ezra, which delivers it.
- `REVISE`: Guardian sends structured repair instructions to the originating department and the task's correction cycle is consumed.
- `HOLD`: execution pauses until the authorization is resolved, then the same review resumes. This does not consume the correction cycle.
- `ESCALATE`: the issue returns to Ezra with the evidence. Ezra either delivers with clear caveats, asks the user, or stops.

**For outputs that get no Rubric grade** (Tier 1 and Tier 2 reviews, see D-007), the grade-only conditions are skipped: rows 5–6 entirely, and the grade half of rows 7–9. The verdict then comes from critical failures and Acceptance Criteria only.

---

## D-003 — Gate-based passing  *(Accepted)*

**Problem.** The formula is `Σ weight × rating / 5`, so a 4/5 ("Strong: correct, complete, useful") in every category scores exactly **80**, which lands in *Conditional*. Passing at 85 needs about a 4.25 average, meaning several 5/5 ("Exceptional") ratings. LLM graders also rarely give 5s. In practice almost every good output would use up the single correction cycle, which doubles Guardian's token cost, and many would escalate to Ezra. The strictness lands on presentation polish rather than on correctness.

**Proposal.** The grade comes from **gates**, not the average. The weighted score is kept for trends and Model Evals, but it doesn't decide pass or fail.

| Grade | Rule |
|-------|------|
| `fail` | Any critical failure, **or** any core category (A Accuracy, B Instruction Adherence, C Task Achievement) ≤ 2 |
| `conditional` | No critical failures, but a core category = 3, **or** any other category ≤ 2 |
| `pass` | No critical failures, core categories (A, B, C) all ≥ 4, other categories all ≥ 3 |
| `excellent` | Meets `pass` **and** weighted score ≥ 90 (informational only) |

Strictness stays where it matters (accuracy, following instructions, actually solving the problem). It relaxes where it doesn't (formatting).
Thresholds get recalibrated against real outputs in Phase 2 (D-008).

---

## D-004 — Three separate loop counters  *(Accepted)*

**Problem.** Code Joe has an internal Tester→Creator fix loop, and Guardian can also issue a correction. Spec §10.3 makes them share one budget. A single failing test inside Code Joe would therefore use the task's only correction, so any issue Guardian later found could only be escalated.

**Proposal.** Ezra tracks three counters in the TaskEnvelope, and each has a different job:

| Counter | What it counts | Limit | Consumed by |
|---------|----------------|-------|-------------|
| `infra_retries` | Network, timeout or transport failures | 2 per call, with idempotency keys | Gateway / MCP layer |
| `internal_iterations` | A department fixing its own work *before* submitting (e.g. Tester → Builder) | 2 per submission | Code Joe (and later any department with an internal check) |
| `correction_cycles` | Guardian sending a submitted output back (`REVISE`) | **1 per task, shared across departments** | Guardian only |

- A department's work only becomes a **submission** when it reaches Guardian. Everything before that counts as production, not correction.
- After a `REVISE`, Code Joe may run its Builder → Tester loop once more (`internal_iterations` resets to a cap of 1 for the revision).
- Worst case for a coding task is 3 Builder runs before the first submission, plus 2 on revision. That's bounded and predictable.
- This replaces spec §10.3. The "never use model switching to dodge the limit" rule from the routing addendum still applies, now to all three counters.

---

## D-005 — Creator renamed to Builder  *(Accepted)*

- Code Joe's sub-agents are **Builder** and **Tester**. Builder writes code, Tester checks it.
- **Artifact Creator** keeps its name. It is the MCP tool interface for external actions.
- The department is spelled **Code Joe** everywhere ("Coder Joe" is retired).
- Rubric agent-specific rows are corrected:

| Agent | Specialized evaluation |
|-------|------------------------|
| Ezra | Intent recognition, context management, task routing |
| Code Joe | Planning quality, architecture, correct delegation |
| Builder | Code correctness, instruction adherence, changed-files reporting |
| Tester | Test coverage, defect identification, reproducibility |
| Artifact Creator | Action correctness, receipt completeness, permission compliance (mostly deterministic) |
| Guardian | Evaluation accuracy, error detection, false-approval prevention |
| Learner | Analytical accuracy, evidence quality, explicit-vs-inferred separation |

The Model Evals list in the routing addendum renames "Creator" to "Builder".

---

## D-006 — Ezra approves autonomously  *(Accepted)*

Ezra activates validated Standards, Rubric changes and model approvals without waiting for the user.

Safeguards already in the spec, now required:
1. Nothing is activated without a Guardian validation record.
2. Every activation is versioned and can be rolled back in one step.
3. **Added:** Ezra writes every activation to a change log and includes it in a digest to the user. The user can roll back any change, so autonomy never means the user can't see what changed.
4. **Added:** changes to **Guardian's own Rubric or verdict rules** can't be validated by Guardian alone, because that would mean grading its own homework. They need Model-Eval evidence (Guardian's false-approval rate before and after the change).

---

## D-007 — Risk-tiered Guardian review  *(Accepted)*

**Goal:** keep Guardian independent while avoiding a second model call on every output.

**Definition of a "material" output:** anything that (a) persists (files, code, documents), (b) leaves the system (emails, shares, calendar invites), (c) changes Standards, the Rubric or routing, or (d) is presented to the user as a finished deliverable. Conversational replies and lookups are not material.

| Tier | When | How Guardian reviews | Model cost |
|------|------|---------------------|------------|
| 0: none | Not material (chat, quick answers, status) | No review | 0 |
| 1: deterministic | Outputs with machine-checkable evidence: Artifact Creator receipts (does the resource exist? does the ID match?), schema-valid results, test/lint/type results | Code checks only | 0 |
| 2: checklist | Routine material outputs | Cheap model; each **Acceptance Criterion** judged yes/no with cited evidence; no 7-category scoring | Low |
| 3: full rubric | High-stakes: code going to main, anything external and irreversible, Learner reports that change Standards, changes to routing | Strong model; full Rubric + Acceptance Criteria | High |

**Efficiency techniques used at every tier:**
1. **Deterministic first, short-circuit.** If tests fail or the schema is invalid, the verdict is decided without any model call.
2. **Review evidence, not transcripts.** Guardian receives the StandardDepartmentResult, diffs and test output, never the department's full conversation.
3. **Binary checklists over 1–5 scoring** at Tier 2. They are cheaper and more consistent.
4. **Prompt caching.** Guardian's instructions, Rubric and Standards are static, so they're cached and only the evidence is new per call.
5. **Pre-execution review for irreversible actions.** Guardian checks the *planned* email or share (recipients, content) before Artifact Creator runs it, because rejecting after the fact can't undo it.
6. **Earned trust (later).** Once a department/operation pair has a strong pass record, its Tier-2 reviews can be sampled (e.g. 1 in 5) instead of run every time. Any failure restores full review.
7. **Offline full scoring.** For Learner and Model Evals, full-rubric scoring of sampled outputs can run later at batch pricing, as telemetry rather than as a gate.

Tier assignment is a deterministic rule on the output type and the action flags in the TaskEnvelope, not a model call.

---

## D-008 — Build order flipped  *(Accepted)*

Real execution traces come first, and Standards get written from the failures they show. The "first prompt" (a full benchmark template library) is deferred.

| Phase | Goal | Done when |
|-------|------|-----------|
| 1. Thin slice | User → Ezra → Code Joe (Builder + Tester) → Guardian (Tier 1 + Tier 2) → User, with the Model Gateway logging every call | One real coding task flows end-to-end with full traces and token counts |
| 2. Error analysis | Run 20–50 real tasks; read the traces; categorize failures | A written failure taxonomy exists |
| 3. Standards from evidence | Write the first Standards and Acceptance Criteria templates from the taxonomy; calibrate D-003 thresholds against real outputs | Standards library v1 + calibrated Rubric |
| 4. Learner | Interaction logging + daily report | First Guardian-validated report |
| 5. Artifact Creator | MCP server, starting with one namespace | Receipts verified at Tier 1 |
| 6. Model Evals & routing | Registry, evals, router | First model approved per operation from internal evidence |

---

## D-009 — Which decisions come back to the user  *(Accepted)*

Ezra decides on its own by default (D-006). This matrix lists the exceptions, ranked by importance.
**If Ezra isn't sure which level a decision belongs to, it uses the higher one.**

| Level | Ezra's behavior | Decisions at this level |
|-------|-----------------|-------------------------|
| **1. Ask first** (blocking) | Stops and waits for an explicit yes from the user | • Anything irreversible or leaving the system: sending email or messages, sharing files outside, deleting files or data, invites to other people, anything involving money<br>• Pushing code to a remote, or merging into a project's main branch<br>• Changing Guardian's Rubric or verdict rules, the loop limits (D-004), permission or security policy, or **this matrix**<br>• Sending data to a new external service or a non-Claude provider<br>• A single task expected to cost more than **$2**, or daily spend passing **$10** *(defaults; the user can change them)*<br>• An `ESCALATE` that Ezra can't resolve by delivering with caveats |
| **2. Do, then tell right away** | Acts, then notifies the user immediately with a one-step rollback | • Activating a Standard that Learner **inferred** (not one the user confirmed)<br>• Approving a model for a new operation, or retiring or demoting one<br>• Changing the routing policy<br>• Any rollback Ezra performs itself |
| **3. Do, include in daily digest** | Acts; summarized once a day | • Learner reports applied to the user profile<br>• Activating a Standard the user explicitly confirmed<br>• Model Eval results and qualification reports<br>• A department earning or losing sampled-review trust (D-007 #6)<br>• Weekly spend and token trends |
| **4. Just do** (log only) | Acts; available in traces, never surfaced | • Per-task model routing, review tier assignment, retries, internal iterations, context retrieval choices |

Rules for the matrix itself:
- Only the user can move an item to a *lower* level. Ezra may propose a move, but never makes one itself.
- Ezra may move an item to a *higher* level on its own (for example, after a bad outcome) and says so in the digest.
- Recorded in `approval_records` with the level, the decision and the user's response.

---

## D-010 — Runtime and scope  *(Accepted)*

| Topic | Decision | Status |
|-------|----------|--------|
| Runtime | Local Python app on the user's Mac | Accepted |
| Model providers | Claude only (Anthropic API). The Model Gateway still keeps a provider interface so others can be added later. | Accepted |
| Learner's data | Logs **only interactions with Ezra**, not the user's other AI tools | Accepted |
| First milestone | Thin working slice (D-008 Phase 1) | Accepted |
| Interface for the slice | Command line (`ezra "…"` plus an interactive chat mode). A web or voice interface can come later on top of the same core. | Accepted |
| Database for the slice | **SQLite** (one local file, no server, and LangGraph has a SQLite checkpointer). Move to Postgres only if a real need appears. | Accepted |

---

## D-011 — User interface  *(Accepted)*

Full plan: [ui/ui-plan.md](ui/ui-plan.md). Reference design: the user's mockup, kept locally in `docs/ui/private/` (not published).

- **When:** UI v1 is built at the start of Phase 2, as the tool for reading traces. Before that, Phase 1 stays CLI-only (D-010).
- **What:** the mockup's look, with its content swapped for Ezra's real functions. It adds an approvals inbox, a spend meter and a trace viewer, and shows each department's panel only once that department exists.
- **Phase 1 rules:** the CLI is a thin client over a core module, every graph step writes structured start and finish events, and HOLDs are stored as pending approval records.
- **Database:** SQLite stays while the UI runs on localhost. If Ezra needs to be reachable from other devices (phone, a hosted UI), revisit hosted Postgres (for example Supabase). `store.py` is the only file that would change, and LangGraph has a Postgres checkpointer.

## D-012 — Learning goals: router experiment and observable memory  *(Accepted)*

Added at the user's request (2026-11-20). Ezra is also a way to learn how agents work, so two goals are part of the roadmap.

### 1. Router experiment (Phase 6)

**Question:** how many tokens and dollars does a model router save, and does it cost quality?

| Arm | Model choice |
|-----|--------------|
| A. No router, one strong model | Every operation runs on Opus 5.5 |
| B. Static table | Today's `config/routing.yaml` (Phase 1) |
| C. Dynamic router | The Phase 6 router picks per operation from Model Eval evidence |

**Method:**
- Run the same fixed set of tasks through each arm, at least 3 runs per task per arm, because model output varies.
- Keep prompts, Standards and limits identical across arms. Only the model choice changes.
- Randomize run order so prompt caching doesn't favor whichever arm runs second.

**Metrics:**
- Cost per successful task. This is the headline number.
- Total, input, output and cached tokens.
- First-try PASS rate, correction cycles, ESCALATE rate.
- Latency.

**Answer format:** a savings figure with its spread across runs, plus whether quality changed.
**Cost:** the experiment's budget is set before it runs and needs your yes (D-009 Level 1).
**Needs:** the Phase 6 router and Model Evals, and enough real tasks from Phase 2 to build the task set.

### 2. Observable memory and patterns (Phases 2–4)

You should be able to *see* how Ezra's memory and patterns form and change.
- **Versioned memory:** every Standard, user-profile fact and prompt carries a version, a date, its source (provenance) and whether it was explicit or inferred. Changes are diffable.
- **Memory timeline:** in the UI's Knowledge panel (D-011), each entry shows its history and the tasks that taught it.
- **Pattern charts over time:**
  - Cost per successful task.
  - First-try PASS rate.
  - REVISE reasons by category.
  - Cache-read share.
- The learning guide is [learning/memory-and-patterns.md](learning/memory-and-patterns.md).

### 3. Progressive learning, with a controlled experiment (added 2026-11-21, user's request)

Ezra should learn from its own outcomes the way frontier agents do, and the gain must be *measured* against an Ezra that doesn't learn, so the numbers can be published.

- **Research notes and plan:** [research/progressive-learning.md](research/progressive-learning.md). It covers Reflexion, ExpeL, ReasoningBank, Dynamic Cheatsheet, AWM, Voyager, ACE, GEPA, accumulated behavioral rules, and the 2026 budget-matched study.
- **Method:**
  - Guardian-judged outcomes are distilled into short, itemized lessons.
  - Lessons are curated with incremental edits, never full rewrites, and track helpful and harmful counts.
  - They're retrieved within a token budget and attributed per lesson.
  - Learner owns this (Phase 4), with groundwork in Phases 2–3.
- **Experiment arms:**
  - control (no lessons)
  - Ezra lessons
  - **budget-matched control** (same extra tokens, no lessons)
  - optionally, naive memory
- **How it's measured:**
  - The primary metric is hidden tests that Ezra never sees, plus cost per success.
  - At least 3 runs per arm, reporting variance and paired confidence intervals.
  - Pre-registered in the repo before running.
- **Cost:** about $30–70 in total. Needs the user's yes and budget before it runs (D-009 Level 1).
- **No code changes until Phase 2.** Until then, keep logging structured outcomes and record which prompt and context each call used.

---

## D-013 — Standard format and storage  *(Accepted)*

Decided by the user on 2026-11-20. This works inside D-008: the full Standards library still comes from Phase 2 evidence.

- **Format:** one Markdown file per Standard with YAML frontmatter. The fields merge spec §4.3 with the template prompt, using D-001 terms. The template is [standards/templates/standard-template.md](../standards/templates/standard-template.md) and the rules are in [standards/README.md](../standards/README.md).
- **Storage, split:** the format, template and README are public in `standards/`. The user's actual Standards and their changelog live in `standards/private/`, which is gitignored and stays on the user's Mac (in the main checkout, not a worktree).
- **Before Phase 3:** only Standards the user states outright are recorded, as `source: user_confirmed`. Nothing is inferred or invented.
- **Status:** every Standard stays `draft` until a Guardian validation record exists (D-006). Nothing loads Standards yet, so they're a record, not something Ezra enforces.

---

## D-014 — Quality Rubric v1  *(Accepted)*

Decided by the user on 2026-11-20 (a D-009 Level 1 change to Guardian's rules). The rubric lives in [config/rubric.yaml](../config/rubric.yaml); `guardian/rubric.py` loads it.

- **Versioned config.** Weights, gates, anchors, critical failures and agent checks are one versioned file. Every grade records `rubric_version`, and per-category scores are kept, so old grades can be re-scored under a later version.
- **Weights changed: Reasoning up, Context down.**

  | Category | Before | v1 |
  |----------|--------|----|
  | A Accuracy · B Instructions · C Task achievement | 20 each | 20 each |
  | D Context awareness | 15 | **10** |
  | E Reasoning | 15 | **20** |
  | F Clarity · G Presentation | 5 each | 5 each |

  Why: Context has little to judge until Standards exist (Phase 3), while reasoning drives Code Joe's plans and adjudication. Revisit D in Phase 3. Pass/fail still comes from the D-003 gates, so this changes the "excellent" label, trends and Model Eval comparisons, not which outputs pass.
- **Gates unchanged** (D-003), now as config values. Recalibration stays in Phase 2.
- **Anchors.** The spec's 1–5 scale, plus a `measures` and an `excludes` line per category, so one flaw isn't counted twice (A is "are the claims true", E is "is the approach sound").
- **Critical failures.** The spec's six automatic-fail conditions are named codes; `grade()` rejects unknown codes.
- **Agent checks** (the D-005 table, wording and severities approved by the user 2026-11-20) are yes/no checks with a severity. A failed or unverifiable check becomes a Finding that goes through the D-002 verdict table; it is not mixed into the 7-category score, so scores stay comparable across agents. They are `system_defined`; revisit with Phase 2 evidence.
- **Token efficiency is not a rubric category.** Guardian can't see token counts and the Gateway measures them exactly. Model Evals will combine "passed the gates" with actual cost.

---

## D-015 — Builder can't change test configuration  *(Accepted)*

Approved by the user on 2026-11-21. It changes the path guard, a D-009 Level 1 item.

**The gap:** Builder could write `conftest.py` or `pyproject.toml`. Those files decide how pytest collects and runs tests, so Builder could make the frozen acceptance tests skip, or pass without checking anything.

**The rule:** Builder may not write:
- `conftest.py` at any depth
- `pyproject.toml`, `pytest.ini`, `setup.cfg` or `tox.ini` at the project root

The check is case-insensitive and follows symlinks, like the rest of the guard. Tester and the acceptance tests are unaffected.

**Consequence:** a task that really needs a new dependency or a pytest setting can't be done by Builder alone. Intake already routes "no new dependencies" as a constraint. If a real need appears, it comes back to the user.

---

## D-016 — Shrink a call to fit the budget before holding  *(Accepted)*

Requested by the user on 2026-11-21. It refines when D-009's Level 1 budget HOLD triggers.

**Before:** if spend so far plus a call's worst case would pass $2 for the task or $10 for the day, Ezra held and asked.

**Now:** the Gateway first tries to make the call fit.
- It lowers the call's output limit (`max_tokens`) to the largest value whose worst case stays under the cap.
- If that is less than half of what was asked, it also lowers the effort one step, so the model plans for a shorter answer.
- Only when the fitted limit would fall below a quarter of the request, or below 1,024 tokens, does Ezra HOLD. With that little room the job can't be finished well.

**What it never does:** switch to a cheaper model to get under a limit. That would change routing (a D-009 Level 2 decision) and dodge a limit, which the routing addendum forbids.

**How it works:**
- The fit happens under the same lock as the budget reservation, so parallel calls can't race it.
- Each fit is logged as a `budget_fit` event with the requested and fitted limits.
- Spend still never passes the cap. The shrunk call's worst case is what gets reserved.

---

## D-017 — Planner department  *(Proposed)*

Step 1 of the user's approved "one brain, three fronts" plan. The web app and Clicker will read and write the same items.

**What it stores:** `PlanItem` (in `contracts.py`): an event, task or reminder with a title, an optional date, optional start and end times, a done flag, who added it (`you`, `ezra` or `clicker`) and a note. Rows live in the `plan_items` table. Every add, change and delete also writes an event (`plan_added`, `plan_updated`, `plan_removed`), in the same transaction.

**Stored exactly as entered:** dates and times are local wall-clock values with no time zone conversion. No end time is made up: "dentist at 4 pm" saves start 16:00 and end empty. The title is the user's own words: only the date, the time and the "remind me …" part are cut out, with no capitalising, no dropped words and inner spacing kept ("remind me I have the dentist …" gives "the dentist").

**Clashes:** two timed items (events, or reminders with a time) on the same day whose times overlap. Times are half-open, so 16:00–17:00 and 17:00–18:00 are back to back, not a clash. An item with no end counts as one hour, for the check only, and the clash says so. Tasks, items with no time and done items never clash. A clash is reported; it doesn't block saving. (Changed on the user's request, 30 Nov 2026: a timed reminder such as "remind me dentist Tuesday 4pm" now clashes like an event.)

**Parsing a phrase** (`planner/parser.py`) uses fixed rules, with no model call:
- "remind me to/about …" is a reminder. Anything with a time is an event, and so is "remind me I have …" with a date. Everything else is a task.
- A weekday means the soonest one, today included. "next Tuesday" is never today. A month and day with no year is the next one to come.
- Without am/pm, 1–6 o'clock is afternoon and 7–11 is morning. "tonight" makes every time evening. A time with no date means today.
- "for 90 min" sets the end from the start. Overnight events aren't supported yet.

**Not yet:** encryption at rest. SQLCipher would wrap the whole database file at `Store.__init__`'s connect call. It's a new dependency, so it waits for the user's yes.


*Numbering note (2026-12-02): these four were written on 22 Nov as D-017 to D-020 but never saved to git. D-017 (Planner) and D-018 (Guardian escalation, on its own branch) took those numbers on GitHub first, so they are renumbered D-019 to D-022 here; the content is unchanged.*

## D-019 — Build order v2  *(Accepted)*

Decided by the user on 2026-11-22 ("let's go through all stages, one by one"). It replaces the rest of D-008's order: the framework is finished first, then everything is tested together. Error analysis, Standards (D-008 phases 2–3) and the two experiments (D-012) continue afterwards on the finished framework.

| Stage | What |
|-------|------|
| A | MCP: Ezra's own files server and Google server, Artifact Creator (the agent that calls MCP), calendar rules, router v2 (`act` and `chain` routes) |
| B | Learner as Ezra's one memory about the user |
| C | Guardian ready: every agent task reviewed (D-021) |
| D | Scheduled workflows, local API for the Clicker Mac app (the main interface), finish together |

The detailed plan lives with the project notes, outside the repo.

---

## D-020 — Scope widened  *(Accepted)*

Decided by the user on 2026-11-21/22. It updates D-010.

| Topic | Before (D-010) | Now |
|-------|----------------|-----|
| Outside services | none | **Google** (Drive, Docs, Sheets, Calendar) through Ezra's own `ezra-google` MCP server over Google's normal APIs, so a regular Gmail account works. Google's hosted MCP servers need a Workspace Developer Preview account, so they aren't used. |
| Files | the playground repo only | Files and folders **the user puts on the access list** (`ezra access add`), never Ezra's own code or data, `.git`, keys or `.env` files. Backup before every change, one-step undo, no delete tool. |
| Learner's data | only messages to Ezra | The user's messages to Ezra **and** short excerpts of what Ezra's agents read. Never text read off the screen, never secrets. Learner is the **one** memory: the Clicker app keeps none of its own. Stored in `.ezra/` (gitignored), never pushed. |
| Interface | CLI | CLI plus the **Clicker** Mac app (notch at the top of the screen) as the main interface, through a local API on 127.0.0.1 with a token. |
| Providers | Claude only | Still Claude only for models. Google is a data and action provider, not a model provider. |

Calendar rules (D-009 unchanged): events only on the user's own calendar with no guests are booked, then reported (Level 2 behaviour: do, then tell). Inviting other people, deleting events and any tool the policy doesn't list are Level 1: Ezra asks first and runs exactly the plan the user saw.

---

## D-021 — Guardian checks every agent task  *(Accepted)*

Decided by the user on 2026-11-22 ("Guardian can check only agent tasks"). Plain chat answers stay Tier 0, as in D-007.

| Department | Before it acts | After it finishes |
|------------|----------------|-------------------|
| Code Joe | — | Tier 1 + Tier 2 (unchanged) |
| Artifact Creator | **Pre-check of every change** (D-007 #5): the policy class (read / write / ask) can only be raised, never lowered; Guardian may also block or turn a change into a question | Tier 1: every receipt checked against the real file, doc or event. Then Tier 2: was the request done, is the summary truthful? |
| Learner | — | Guardian approves or rejects every proposed memory change; daily summaries are checked claim by claim, or the plain facts are shown instead |

Unreadable Guardian answers never let something run: an action check becomes a question for the user, a memory check applies nothing, a summary check falls back to plain facts.

---

## D-022 — Rerun cap and Guardian fixes a·b·c  *(Decided: no change, 2026-11-22)*

*Update 2026-12-02: on 2026-11-30 the user approved Guardian fixes a·b·c after all; that is D-018 (on its own branch until merged). The rerun cap stays at 1.*

The user chose to keep the current rules. A fixable REVISE still gets **1** correction cycle (D-004), and the Guardian verdict rules (D-002) stay as they are. The three proposed fixes were not adopted:
- (a) a Guardian call failure escalating instead of failing the task,
- (b) only major or critical "needs the user" findings triggering row 2,
- (c) a correction Builder can't act on escalating at once.

They can be proposed again once real task data shows whether they matter (for example from the harder-task runs).

---

## Still open

- Where the Claude routing dataset files (`routing_policy.json`, `task_routing.csv`, …) are. They're needed in Phase 6, not before.
- Eval environment, re-eval frequency, eval budget limits (Phase 6).
