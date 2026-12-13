"""A job plan and its deterministic checks.

The model proposes the steps; this module decides whether the plan is allowed to run. Nothing
here is trusted to the model: cycles, budgets, departments and tools are all checked in code.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from ezra.contracts import Department

# Departments a step may be given. Guardian reviews steps; it never does the work.
WORKER_DEPARTMENTS = frozenset({Department.CODE_JOE, Department.ARTIFACT_CREATOR})
StepStatus = Literal["pending", "running", "done", "failed", "held"]


class PlanError(ValueError):
    """The plan is not allowed to run."""


class Step(BaseModel):
    model_config = ConfigDict(extra="forbid")
    step_id: str
    brief: str
    depends_on: list[str] = Field(default_factory=list)
    department: Department
    tools: list[str] = Field(default_factory=list)
    finish_test: str
    budget_usd: float = Field(ge=0)
    status: StepStatus = "pending"


class JobPlan(BaseModel):
    model_config = ConfigDict(extra="forbid")
    job_id: str
    goal: str
    budget_usd: float = Field(gt=0)
    steps: list[Step]


def validate_plan(plan: JobPlan, allowed_tools: set[str] | None = None) -> None:
    """Raise PlanError unless the plan may run. `allowed_tools` None skips the tool check."""
    ids = [s.step_id for s in plan.steps]
    if len(set(ids)) != len(ids):
        raise PlanError("duplicate step ids")
    known = set(ids)
    for s in plan.steps:
        missing = [d for d in s.depends_on if d not in known]
        if missing:
            raise PlanError(f"step {s.step_id} depends on unknown step {missing[0]}")
        if s.department not in WORKER_DEPARTMENTS:
            raise PlanError(f"step {s.step_id}: department {s.department} cannot do work")
        if allowed_tools is not None:
            bad = [t for t in s.tools if t not in allowed_tools]
            if bad:
                raise PlanError(f"step {s.step_id}: tool {bad[0]} is not allowed")
    if sum(s.budget_usd for s in plan.steps) > plan.budget_usd + 1e-9:
        raise PlanError("step budgets add up to more than the job budget")
    _check_acyclic(plan)


def _check_acyclic(plan: JobPlan) -> None:
    deps = {s.step_id: set(s.depends_on) for s in plan.steps}
    done: set[str] = set()
    while deps:
        free = [k for k, v in deps.items() if v <= done]
        if not free:
            raise PlanError("the steps form a cycle")
        done.update(free)
        for k in free:
            del deps[k]


def ready_steps(plan: JobPlan) -> list[Step]:
    """Pending steps whose dependencies are all done: the ones that can run now, together."""
    finished = {s.step_id for s in plan.steps if s.status == "done"}
    return [s for s in plan.steps if s.status == "pending" and set(s.depends_on) <= finished]
