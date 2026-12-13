"""Conductor: the job plan and its deterministic checks (no model involved)."""

import pytest

from ezra.conductor.plan import JobPlan, PlanError, Step, ready_steps, validate_plan
from ezra.contracts import Department


def step(sid, deps=(), budget=0.5, dept=Department.CODE_JOE, tools=(), status="pending"):
    return Step(step_id=sid, brief=f"do {sid}", depends_on=list(deps), department=dept,
                tools=list(tools), finish_test=f"{sid} done", budget_usd=budget, status=status)


def plan(steps, budget=2.0):
    return JobPlan(job_id="job_t1", goal="g", budget_usd=budget, steps=steps)


def test_valid_plan_passes():
    validate_plan(plan([step("a"), step("b", ["a"])]))


def test_cycle_is_rejected():
    with pytest.raises(PlanError, match="cycle"):
        validate_plan(plan([step("a", ["b"]), step("b", ["a"])]))


def test_unknown_dependency_is_rejected():
    with pytest.raises(PlanError, match="unknown step"):
        validate_plan(plan([step("a", ["zzz"])]))


def test_duplicate_step_ids_are_rejected():
    with pytest.raises(PlanError, match="duplicate"):
        validate_plan(plan([step("a"), step("a")]))


def test_step_budgets_must_fit_the_job_budget():
    with pytest.raises(PlanError, match="budget"):
        validate_plan(plan([step("a", budget=1.5), step("b", budget=1.0)], budget=2.0))


def test_department_must_be_a_worker():
    with pytest.raises(PlanError, match="department"):
        validate_plan(plan([step("a", dept=Department.GUARDIAN)]))


def test_tools_must_be_in_the_allowed_list():
    with pytest.raises(PlanError, match="tool"):
        validate_plan(plan([step("a", dept=Department.ARTIFACT_CREATOR, tools=["files.delete"])]),
                      allowed_tools={"files.read", "files.write"})


def test_independent_steps_are_ready_together_and_dependents_wait():
    p = plan([step("a"), step("b"), step("c", ["a", "b"])])
    assert [s.step_id for s in ready_steps(p)] == ["a", "b"]
    p.steps[0].status = p.steps[1].status = "done"
    assert [s.step_id for s in ready_steps(p)] == ["c"]


def test_done_steps_are_never_ready_again():
    p = plan([step("a", status="done"), step("b", ["a"])])
    assert [s.step_id for s in ready_steps(p)] == ["b"]
