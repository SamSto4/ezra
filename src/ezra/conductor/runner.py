"""Run a job plan one step at a time, saving after every step so a crash loses nothing.

`execute(step, earlier) -> StepResult` is injected: tests pass a fake; core.py passes the real
one that sends the step to Code Joe or Artifact Creator (each already pre-checked by Guardian
and bounded by the Gateway's own caps). This module only does ordering, saving and the job
budget. Steps run one at a time for now; parallel fan-out comes once this is proven.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from ezra.conductor.plan import JobPlan, PlanError, ready_steps, validate_plan
from ezra.store import Store


@dataclass
class StepResult:
    status: str                      # "done" | "failed" | "held"
    summary: str
    cost_usd: float
    pending_approval: str | None = None


@dataclass
class JobOutcome:
    job_id: str
    status: str                      # "planned" | "done" | "failed" | "held"
    spent_usd: float
    plan: JobPlan
    pending_approval: str | None = None


Execute = Callable[[Any, list[str]], StepResult]


def _save(store: Store, plan: JobPlan, status: str, spent: float) -> None:
    store.save_job(plan.model_dump_json(), plan.job_id, status, spent)


def run_job_plan(store: Store, plan: JobPlan, execute: Execute, spent_usd: float = 0.0,
                 summaries: list[str] | None = None) -> JobOutcome:
    validate_plan(plan)
    earlier = list(summaries or [])
    store.log_event(plan.job_id, "job_started", steps=len(plan.steps), budget=plan.budget_usd)
    _save(store, plan, "running", spent_usd)
    while True:
        ready = ready_steps(plan)
        if not ready:
            break
        step = ready[0]
        # Never start a step that could take the job past its budget: hold for the user.
        if spent_usd + step.budget_usd > plan.budget_usd + 1e-9:
            step.status = "held"
            store.log_event(plan.job_id, "job_budget_hold", step=step.step_id,
                            spent=round(spent_usd, 6), step_budget=step.budget_usd)
            _save(store, plan, "held", spent_usd)
            return JobOutcome(plan.job_id, "held", spent_usd, plan)
        step.status = "running"
        _save(store, plan, "running", spent_usd)
        result = execute(step, list(earlier))  # a crash here leaves "running"; resume re-runs it
        spent_usd += result.cost_usd
        step.status = result.status
        step.result = result.summary[:2000]
        earlier.append(f"{step.step_id}: {result.summary}")
        store.log_event(plan.job_id, "job_step", step=step.step_id, status=result.status,
                        cost=round(result.cost_usd, 6), summary=result.summary[:500])
        _save(store, plan, "running", spent_usd)
        if result.status != "done":
            status = "held" if result.status == "held" else "failed"
            _save(store, plan, status, spent_usd)
            return JobOutcome(plan.job_id, status, spent_usd, plan, result.pending_approval)
    status = "done" if all(s.status == "done" for s in plan.steps) else "failed"
    _save(store, plan, status, spent_usd)
    store.log_event(plan.job_id, "job_finished", status=status, spent=round(spent_usd, 6))
    return JobOutcome(plan.job_id, status, spent_usd, plan)


def resume_job(store: Store, job_id: str, execute: Execute) -> JobOutcome:
    """Pick a saved job up where it stopped: finished steps stay finished and their spend is
    kept; a step that was mid-run when it stopped runs again; a held step is retried."""
    found = store.get_job(job_id)
    if found is None:
        raise PlanError(f"No job '{job_id}'")
    plan_json, _, spent = found
    plan = JobPlan.model_validate_json(plan_json)
    earlier = []
    for s in plan.steps:
        if s.status in ("running", "held"):
            s.status = "pending"
        elif s.status == "done":
            earlier.append(f"{s.step_id}: (finished earlier)")
    return run_job_plan(store, plan, execute, spent_usd=spent, summaries=earlier)
