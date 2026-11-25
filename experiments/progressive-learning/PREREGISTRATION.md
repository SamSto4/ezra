# Pre-registration: do curated lessons make Ezra better per token?

**Status: DRAFT.** It counts as registered only once it's committed to the public repo *before* the
first live run of the main experiment. After that, changes go in a dated "Deviations" section at
the end and are never edited in silently.

**Plan it comes from:** `docs/research/progressive-learning.md` §5. **Code:** `src/ezra/experiment.py`,
`src/ezra/learner/`. **Tasks:** `experiments/progressive-learning/tasks/`.

## 1. Question

On coding tasks it has never seen, does Ezra with curated lessons (D-012) succeed more often, and
more cheaply per success, than the same Ezra without lessons? And does it still win against a
control that gets the same extra tokens in another form?

## 2. Hypotheses

- **H1 (primary):** on held-out tasks, the `lessons` arm has a higher hidden-test success rate than
  `control`.
- **H2:** `lessons` has a lower cost per successful held-out task than `control`.
- **H3:** `lessons` beats `budget_matched` on held-out success, which would mean the gain is from
  learning, not just from spending more tokens.
- **H0 to beat** (Hajimiri et al., EMNLP 2026): `budget_matched` does as well as `lessons`.

## 3. Arms

Arms differ by configuration only (`ARMS` in `src/ezra/experiment.py`), never by code path.

| Arm | Learn tasks | Held-out tasks | Difference |
|---|---|---|---|
| `control` | memory `off` | memory `off` | none |
| `lessons` | memory `lessons`: use lessons and learn from each task | memory `frozen`: use lessons, learn nothing | the treatment |
| `budget_matched` | memory `off`, plus 1 extra fix round | same | spends extra tokens on retrying instead of on lessons |

The `naive memory` arm (§5.2 D) is left out of this round.

**Fixed across arms:** model ids and routing (`config/routing.yaml`), prompts, Guardian rules and
rubric, limits, `config/learning.yaml` v`lessons-v1` (cap of about 700 lesson tokens, 3 lessons per
task, retire margin 2), and the fixture project. Every arm and run gets its own fresh database.

## 4. Tasks

- Each task runs on a fresh git copy of `fixture/` (a small package called `minitext`), so tasks
  are independent and only lessons can carry anything from one task to the next.
- Each task folder has three parts:
  - `task.yaml`: what Ezra is told (the description, Acceptance Criteria and constraints).
  - `hidden/`: tests Ezra never sees, copied in only after the run.
  - `reference/`: a known-good solution, used only to check that the task is fair.
- **Fairness gate** (`ezra experiment validate`, also part of the test suite): every task must pass
  all of these:
  - the hidden tests fail on the untouched fixture;
  - the reference solution passes the hidden tests;
  - the reference solution passes the fixture's own tests;
  - the hidden tests never mention a criterion id.
- **Split by category:** the learn and held-out sets share no category, so a lesson can only help
  by transferring a general idea, never by memorizing an answer.
  - Fold 1 (this draft): learn = `new_function`, `bug_fix`, `docs`; held-out = `edge_case`, `refactor`.
  - A second fold swaps them.
- **Sections (added 2026-11-21 for the pilot):** every task is also tagged with the stage of Code
  Joe it is built to stress. The tag is for reporting only: arms run every section the same way.
  | Section | Stage | What its tasks stress |
  |---|---|---|
  | `plan` | Opus planner | open requests where choosing the interface is the hard part |
  | `build` | Sonnet Builder | code that is hard to get right (ties, Unicode, moving code without breaking imports) |
  | `test` | Sonnet Tester | edge cases only good tests would catch |
  | `review` | Guardian | traps where the code passes its own tests but breaks a stated rule (don't change code, docs must be true) |
  Each section has 2 learn and 2 held-out tasks, and the category split above still holds.
- **Difficulty (added 2026-11-21 after pilot 1):** every task is tagged `easy` or `hard`. Hard tasks
  are built so that the obvious change breaks an existing test, a stated rule or a tricky edge case,
  which makes Code Joe fail visible checks or get a REVISE. That struggle is what the lessons loop
  learns from. `--difficulty` picks one set; reports can be filtered the same way.
- **Target size:** about 60 tasks (40 learn, 20 held out), spread across the four sections. *This
  draft has 32: 16 easy and 16 hard, each set with 2 learn and 2 held-out tasks per section. The
  main run waits until the set is complete.*
- **Order:** learn tasks first, then held-out tasks, each shuffled with the run number as the seed.
  Every arm sees the same order within a run.

## 5. Measures

- **Primary:** whether the hidden tests pass, for each held-out task. Guardian's verdict is *not*
  the primary measure, so Ezra isn't graded by its own judge.
- **Co-primary (added 2026-11-25, see Deviations):** for each held-out task, first-time Guardian
  PASS (PASS at the first review, with no REVISE) and cost in dollars. Both are paired by (run, task)
  with the same bootstrap as success (`paired_difference(..., measure="first_pass" | "cost")`).
- **Secondary:**
  - cost per successful task, and total tokens (input, output, cache read);
  - Guardian PASS rate, and how often a task needed a REVISE or ended in an ESCALATE;
  - lesson tokens injected per call;
  - negative transfer: tasks `control` solved that `lessons` failed.
- **Per lesson:** uses, helpful and harmful counts.

## 6. Analysis (fixed before any data)

- **Runs:** at least 3 per arm. The unit of analysis is a (run, held-out task) pair.
- **H1 and H3:** the difference in success rate, paired by (run, task). Report a 95% percentile
  bootstrap interval (5,000 resamples, seed 0; `paired_difference`) and an exact McNemar test.
  H1 is supported if the interval's lower bound is above 0.
- **H2:** a Wilcoxon signed-rank test on paired per-task cost, and cost per success with a
  bootstrap interval.
- **Variance:** report the run-to-run spread for every headline number.
- **Rule:** every result is published, including null and negative ones.

## 7. Threats and guards

| Threat | Guard |
|---|---|
| Lessons leak answers | Split by category; the validator rejects ids, test paths and task values; spot-checked by hand |
| Ezra grades itself | Hidden tests are the primary measure |
| "It's just more tokens" | The `budget_matched` arm |
| Nondeterminism | At least 3 runs; spread reported |
| Model changes mid-run | Pinned ids; arms interleaved within each run, all in the same window |
| Small sample | Intervals reported; a second fold; claims limited to this task family |
| Ceiling effect | Pilot first: if `control` already passes over 90% of held-out tasks, add harder tasks before the main run |

## 8. Procedure and budget

1. Complete the task set; `ezra experiment validate` must report every task as fair.
2. **Pilot** (approved by Sam 2026-11-21). 16 tasks × 3 arms × 1 run = 48 task runs plus about 8
   reflections, about $2.50–$5.00, capped with `--max-usd 5`. It checks the plumbing, the ceiling
   and real costs, and reports each section separately so the weakest stage shows. Pilot data is
   not part of the main result.
3. Commit this file (its status becomes "registered").
4. **Main run**, needing your yes and a cap. 60 tasks × 3 arms × 3 runs = 540 task runs plus about
   120 reflections, roughly $28–$56. Run it with `ezra experiment run --runs 3 --max-usd <cap> --confirm`,
   spread over days if the daily limit requires it.
5. `ezra experiment report`, then a scrubbed results README.

## 9. Open questions for Sam

1. Should the arm order inside a run be randomized as well? Right now it's always control, lessons,
   budget_matched.
2. Is one extra fix round the right budget match, or should the extra tokens go to higher effort?
3. Should the second fold be part of the main run, or a follow-up?

## Deviations

- **2026-11-21, pilot 1 hit the ceiling.** The 16 easy tasks were run once in every arm (48 runs,
  $2.79). All 48 passed their hidden tests, and since every learn task got a clean first-time PASS,
  the lessons arm learned nothing. The pilot could not tell the arms apart. Change: added 16 `hard`
  tasks (same four sections, same category split) and a `--label` option so a pilot's results go in
  their own folder. Pilot 2 runs the hard set only. The aim for the main run is a control success
  rate between roughly 30% and 70%, so there is room for learning to help.
- **2026-11-25, pilots 2 and 3: success still at the ceiling.** Pilot 2 (hard set, 3 arms) and
  pilot 3 (lessons arm only, after fixing a bug that kept lessons from reaching other tasks)
  passed every hidden test. Pilot 3 confirmed lessons now transfer (5 lessons, used on all 8
  held-out tasks) but showed no gain, because success cannot rise above 100%. Two changes, chosen
  by Sam: (1) tougher hidden tests (a second hidden file, `test_hidden_<id>_tough.py`) on the 10
  hard tasks in the plan (learn), build and test sections, each case implied by the task's
  criteria and passed by the reference; (2) first-time PASS and cost become co-primary measures
  next to hidden success. Before the next full run, a cheap control-only run checks that control
  now fails roughly 30-70% of hard tasks.
