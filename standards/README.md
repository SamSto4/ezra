# Standards

Standards are Ezra's durable, reusable rules for how the user wants things done (D-001).
This folder holds their **format**. The user's actual Standards are personal, so they live in
`standards/private/`, which is gitignored and never leaves this machine (D-013).

**Standards now reach the agents' prompts (Phase 1, step 2).** `src/ezra/standards.py` loads the
files in `standards/private/`, picks the ones that apply to Code Joe, Builder and Tester (by
`applies_to`, status and project), and sends them as their own cached system block, highest
severity first, within a token cap. Guardian never receives them. `config/standards.yaml` is the
switch: `enabled`, which statuses count (`draft` is included until Guardian validation exists),
and the cap. Each use is logged as a `standards_injected` event and shows in `ezra trace -v`.
The format check is still `ezra bench standard <file>` (see [docs/benchmarks.md](../docs/benchmarks.md)).

## Layout

```
standards/
├── README.md                     this file (public)
├── templates/standard-template.md the format (public)
└── private/                      gitignored, local only
    ├── global/                   STD-G-*.md
    ├── departments/              STD-D-*.md
    ├── projects/                 STD-P-*.md
    └── CHANGELOG.md
```

## Rules

- **One requirement per file**, using the template's frontmatter and sections.
- **Severity** uses the single D-001 scale: `critical` (automatic fail), `major` (must be fixed
  before PASS), `minor` (a note, never blocks).
- **Source** keeps confirmed and inferred apart. `user_confirmed` means the user stated it;
  `learner_inferred` means Learner proposed it from patterns; `system_defined` means it comes
  from Ezra's own design. Nothing is written as `user_confirmed` unless the user said it.
- **Status:** every Standard starts as `draft`. It can only become `active` once it has a Guardian
  validation record (D-006), which doesn't exist until Phase 3.
- **Scope:** don't repeat a global Standard in a department or project file. Narrower scopes add
  rules or name an exception; they don't copy.
- **Versions are never edited in place.** A change makes a new version with `supersedes` set to
  the old one, and a changelog entry. Tasks record the versions they started with.

## Lifecycle (from Phase 3)

1. The user states a Standard, or Learner proposes one with evidence.
2. Guardian validates evidence and consistency with existing Standards.
3. Ezra activates it (D-006). An inferred Standard is a D-009 Level 2 change, so the user is told
   right away with a one-step rollback. A user-confirmed one goes in the daily digest (Level 3).
4. New tasks snapshot the active Standards that apply into their Acceptance Criteria.

## Changelog entry format

| Field | Example |
|-------|---------|
| Standard | STD-G-001 |
| Version | 1 → 2 |
| Date | 2026-11-20 |
| Change type | added · revised · deprecated · archived · rolled back |
| What changed | … |
| Why | … |
| Evidence | task ids or the user's words |
| Guardian validation | record id, or `none (draft)` |
| Status after | draft · active · … |
