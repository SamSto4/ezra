"""The D-002 verdict table as pure code.

Rules are evaluated top to bottom; the first match wins. No model calls happen here, so the
same inputs always give the same verdict, and every row is unit tested.

D-018 added three things: rule 10 (Guardian's own review failed), minor findings that need
the user's input become notes instead of row 2 escalations, and a REVISE whose fix Builder
isn't allowed to make escalates through rows 4, 6 or 8 at once.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from ezra.contracts import (
    AcceptanceCriterion,
    CriterionResult,
    CriterionStatus,
    Department,
    Finding,
    GuardianReview,
    QualityGrade,
    ReviewTier,
    Severity,
    Verdict,
)


@dataclass(frozen=True)
class VerdictInput:
    criteria: list[AcceptanceCriterion]
    criteria_results: list[CriterionResult]
    findings: list[Finding] = field(default_factory=list)
    grade: QualityGrade | None = None  # None = ungraded (Tier 1 / Tier 2)
    # Criteria not evaluated yet (Tier 2 skipped by a Tier 1 short-circuit). They are left out
    # of the decision instead of being reported as unmet, and they can never produce a PASS.
    pending: frozenset[str] = frozenset()
    correction_budget_left: bool = True
    authorization_unresolved: bool = False
    # D-018: why Guardian's own review couldn't run (API error, cut off, bad answer). The work
    # was never judged, so the task goes back to the user with it kept (rule 10).
    review_error: str | None = None
    # D-018: corrections Builder isn't allowed to carry out (they touch acceptance tests or
    # test configuration). A REVISE would only burn the one correction cycle, so it escalates.
    blocked_corrections: tuple[str, ...] = ()


@dataclass(frozen=True)
class VerdictDecision:
    verdict: Verdict
    matched_rule: int
    reason: str
    unmet: dict[Severity, list[str]]  # severity -> criterion ids treated as unmet
    notes: list[str]  # minor issues attached to a PASS


# Numbered after the D-002 rows so their numbers stay stable; checked right after row 1.
REVIEW_FAILED_RULE = 10


def effective_status(
    criteria: list[AcceptanceCriterion], results: list[CriterionResult]
) -> dict[str, CriterionStatus]:
    """Status per criterion id. Missing or cannot_verify results count as UNMET."""
    known = {c.id for c in criteria}
    ids = [r.criterion_id for r in results]
    unknown = set(ids) - known
    if unknown:
        raise ValueError(f"results reference unknown criteria: {sorted(unknown)}")
    dupes = sorted({i for i in ids if ids.count(i) > 1})
    if dupes:
        # A later "met" must never silently overwrite an earlier "unmet".
        raise ValueError(f"more than one result for criteria: {dupes}")
    by_id = {r.criterion_id: r.status for r in results}
    out: dict[str, CriterionStatus] = {}
    for c in criteria:
        status = by_id.get(c.id, CriterionStatus.CANNOT_VERIFY)
        out[c.id] = CriterionStatus.MET if status is CriterionStatus.MET else CriterionStatus.UNMET
    return out


def decide(inp: VerdictInput) -> VerdictDecision:
    decision = _decide(inp)
    if inp.pending and decision.verdict is Verdict.PASS:
        raise ValueError(f"cannot PASS with uninspected criteria: {sorted(inp.pending)}")
    return decision


def _decide(inp: VerdictInput) -> VerdictDecision:
    unknown_pending = inp.pending - {c.id for c in inp.criteria}
    if unknown_pending:
        raise ValueError(f"pending references unknown criteria: {sorted(unknown_pending)}")
    evaluated = [c for c in inp.criteria if c.id not in inp.pending]
    status = effective_status(evaluated, inp.criteria_results)
    unmet: dict[Severity, list[str]] = {s: [] for s in Severity}
    for c in evaluated:
        if status[c.id] is CriterionStatus.UNMET:
            unmet[c.severity].append(c.id)

    findings_by_sev = {s: [f for f in inp.findings if f.severity is s] for s in Severity}
    has_critical = bool(unmet[Severity.CRITICAL] or findings_by_sev[Severity.CRITICAL])
    has_major = bool(unmet[Severity.MAJOR] or findings_by_sev[Severity.MAJOR])
    blocked = list(inp.blocked_corrections)
    budget = inp.correction_budget_left and not blocked
    if not inp.correction_budget_left:
        no_budget = "no correction budget"
    else:
        no_budget = f"Builder isn't allowed to make the fix: {blocked}"
    graded = inp.grade is not None

    def out(verdict: Verdict, rule: int, reason: str, notes: list[str] | None = None):
        return VerdictDecision(verdict, rule, reason, unmet, notes or [])

    # Row 1: authorization unresolved
    if inp.authorization_unresolved:
        return out(Verdict.HOLD, 1, "authorization or permission requirement unresolved")

    # Rule 10 (D-018): Guardian's review itself failed, so nothing was judged.
    if inp.review_error:
        return out(Verdict.ESCALATE, REVIEW_FAILED_RULE,
                   f"Guardian's review could not run: {inp.review_error}")

    # Row 2: cannot be safely fixed automatically. Minor findings never block passing work
    # (D-018): a minor one that needs the user's input becomes a note on row 9 instead.
    not_fixable = [f.code for f in inp.findings
                   if not f.auto_fixable and f.severity is not Severity.MINOR]
    if not_fixable:
        return out(Verdict.ESCALATE, 2, f"not safely fixable automatically: {not_fixable}")

    # Rows 3-4: critical failure
    if has_critical:
        what = unmet[Severity.CRITICAL] + [f.code for f in findings_by_sev[Severity.CRITICAL]]
        if budget:
            return out(Verdict.REVISE, 3, f"critical failure: {what}")
        return out(Verdict.ESCALATE, 4, f"critical failure, {no_budget}: {what}")

    # Rows 5-6: grade fail (graded outputs only)
    if graded and inp.grade is QualityGrade.FAIL:
        if budget:
            return out(Verdict.REVISE, 5, "quality grade: fail")
        return out(Verdict.ESCALATE, 6, f"quality grade: fail, {no_budget}")

    # Rows 7-8: unmet major criterion / major finding, or grade conditional (graded only)
    conditional = graded and inp.grade is QualityGrade.CONDITIONAL
    if has_major or conditional:
        what = unmet[Severity.MAJOR] + [f.code for f in findings_by_sev[Severity.MAJOR]]
        reason = f"major issues: {what}" if what else "quality grade: conditional"
        if budget:
            return out(Verdict.REVISE, 7, reason)
        return out(Verdict.ESCALATE, 8, f"{reason}, {no_budget}")

    # Row 9: everything else passes; minor issues become notes
    notes = [f"unmet minor criterion {cid}" for cid in unmet[Severity.MINOR]]
    notes += [f"{f.code}: {f.message}" + ("" if f.auto_fixable else " (needs your input)")
              for f in findings_by_sev[Severity.MINOR]]
    return out(Verdict.PASS, 9, "all critical and major requirements met", notes)


def build_review(
    *,
    task_id: str,
    source_department: Department,
    tier: ReviewTier,
    inp: VerdictInput,
    required_corrections: list[str] | None = None,
    summary: str = "",
) -> GuardianReview:
    decision = decide(inp)
    corrections = list(required_corrections or [])
    if decision.verdict is Verdict.REVISE and not corrections:
        corrections = [decision.reason]
    return GuardianReview(
        task_id=task_id,
        source_department=source_department,
        tier=tier,
        criteria_results=inp.criteria_results,
        findings=inp.findings,
        grade=inp.grade,
        verdict=decision.verdict,
        matched_rule=decision.matched_rule,
        required_corrections=corrections if decision.verdict is Verdict.REVISE else [],
        summary=_summary(summary, decision, inp),
    )


def _summary(summary: str, decision: VerdictDecision, inp: VerdictInput) -> str:
    """Why it escalated and any notes come first, so a shortened display still shows them."""
    if not summary:
        return decision.reason + (f" | notes: {'; '.join(decision.notes)}"
                                  if decision.notes else "")
    lead = []
    if decision.verdict is Verdict.ESCALATE and inp.blocked_corrections \
            and inp.correction_budget_left:
        lead.append(f"Escalated: {decision.reason}")  # why it wasn't revised (D-018)
    if decision.notes:  # notes reach the user even when Tier 2 wrote a summary (D-018)
        lead.append(f"Notes: {'; '.join(decision.notes)}")
    return " | ".join([*lead, summary])
