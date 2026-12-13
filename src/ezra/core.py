"""Ezra's core actions. Every interface (the CLI now, the UI later; D-011) calls these
functions and only formats what they return. No interface holds logic of its own.
"""

from __future__ import annotations

import contextlib
import math
import os
import socket
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import anthropic
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.types import Command

from ezra import memory, references
from ezra.artifact_creator.access import AccessError, AccessList
from ezra.artifact_creator.agent import (
    APPROVAL_KIND,
    ArtifactOutcome,
    Verifier,
    answer_action,
    run_artifact_task,
)
from ezra.artifact_creator.files import FileService
from ezra.artifact_creator.files_server import build_server as build_files_server
from ezra.artifact_creator.google_auth import GoogleAuth, http_transport
from ezra.artifact_creator.google_server import GoogleApi
from ezra.artifact_creator.google_server import build_server as build_google_server
from ezra.artifact_creator.hub import McpHub
from ezra.artifact_creator.policy import SEP, McpConfig, load_mcp_config
from ezra.artifact_creator.video_server import VideoService
from ezra.artifact_creator.video_server import build_server as build_video_server
from ezra.benchmarks import BenchmarkScore, ReferenceExample, load_examples
from ezra.benchmarks import score as score_benchmark
from ezra.code_joe.graph import Context, build_graph
from ezra.conductor.plan import propose_plan
from ezra.conductor.runner import JobOutcome, StepResult, resume_job, run_job_plan
from ezra.config import (
    DATA_DIR,
    PLAYGROUND_DIR,
    PROJECTS_DIR,
    LearningConfig,
    load_learning,
    load_limits,
    load_routing,
    load_standards_config,
)
from ezra.contracts import (
    ApprovalRecord,
    ApprovalStatus,
    Budget,
    Department,
    GuardianReview,
    Lesson,
    LessonStatus,
    LoopCounters,
    StandardDepartmentResult,
    TaskEnvelope,
    TaskStatus,
    new_id,
)
from ezra.gateway import BudgetHold, Gateway, GatewayError
from ezra.intake import Image, IntakeResult, Route, StepRoute, run_intake
from ezra.learner.curator import retire
from ezra.learner.loop import LearnOutcome, learn_from_task
from ezra.learner.memory import Memory
from ezra.learner.profile import ProfileOutcome, learn_pending
from ezra.learner.retrieval import LessonProvider, lessons_for_query
from ezra.learner.summary import SummaryOutcome, daily_summary
from ezra.learner.usage import UsageReport, usage_report
from ezra.pricing import load_pricing
from ezra.privacy import SendGuard
from ezra.references import PageRef
from ezra.standards import StandardsProvider
from ezra.store import Store
from ezra.trace import Trace, build_trace

DB_PATH = DATA_DIR / "ezra.db"
CHECKPOINT_PATH = DATA_DIR / "checkpoints.db"
WORKTREES_DIR = DATA_DIR / "worktrees"


def open_files() -> FileService:
    """Your allowed files (Artifact Creator). Reads .ezra/access.yaml fresh each time.
    Ezra's projects folder is granted (write) the first time; remove it like any grant."""
    access = AccessList()
    try:
        access.apply_default(PROJECTS_DIR)
    except (OSError, AccessError):
        pass  # can't create or allow it here: the list just stays as you set it
    return FileService(access)


def open_hub(files: FileService | None = None, config: McpConfig | None = None,
             google: GoogleAuth | None = None) -> McpHub:
    """Connections to every enabled MCP server in config/mcp.yaml (not yet opened).
    Ezra's own Google server counts as enabled once you're signed in to Google."""
    if config is None:
        config = load_mcp_config().with_google((google or GoogleAuth()).connected())
    files = files or open_files()
    targets: dict[str, Any] = {}
    for name, server in config.enabled().items():
        if server.kind == "builtin" and name == "files":
            targets[name] = build_files_server(files)
        elif server.kind == "builtin" and name == "google":
            auth = google or GoogleAuth()
            targets[name] = build_google_server(GoogleApi(auth.access_token))
        elif server.kind == "builtin" and name == "video":
            targets[name] = build_video_server(VideoService())
        elif server.auth == "google":
            targets[name] = http_transport(server.url or "", google or GoogleAuth())
    return McpHub(config, targets)


def act(store: Store, gateway: Gateway, request: str, hub_factory: Any = None,
        env: TaskEnvelope | None = None,
        allowed_tools: frozenset[str] | None = None) -> ArtifactOutcome:
    """Artifact Creator: do something with your files, Docs, Sheets or Calendar (Stage A).
    `allowed_tools` limits the run to those tool names (a job step's list); None = all."""
    if env is None:
        limits = gateway.limits
        env = TaskEnvelope(target_department=Department.ARTIFACT_CREATOR, description=request,
                           counters=LoopCounters.from_limits(limits),
                           budget=Budget(task_limit_usd=limits.task_budget_usd,
                                         daily_limit_usd=limits.daily_budget_usd))
        store.save_task(env)
    store.log_event(env.task_id, "task_created", department=Department.ARTIFACT_CREATOR)
    files = open_files()
    memory = open_memory(store)
    context, _ = memory.context_for(env.description)
    hub = (hub_factory or open_hub)(files)

    def on_read(server: str, tool: str, text: str) -> None:
        memory.observe(text, kind="read", channel="artifact",
                       source=f"{server}.{tool} in {env.task_id}")
    with _lease(store, env.task_id), hub:
        return run_artifact_task(store, gateway.call, hub, hub.config, env,
                                 Verifier(hub.config, hub, files), memory_context=context,
                                 on_read=on_read, allowed_tools=allowed_tools,
                                 guard=SendGuard())


# -- Ezra router v2 (Stage A4): one request in, the right department(s) out -------------


@dataclass
class StepOutcome:
    route: str            # "code" | "act" | "direct" | "unsupported"
    description: str
    task_id: str | None
    status: str           # task status, or "answered" / "unsupported"
    summary: str


@dataclass
class HandleOutcome:
    intake: IntakeResult
    steps: list[StepOutcome] = field(default_factory=list)
    stopped_reason: str = ""
    learned: ProfileOutcome | None = None


def _code_step(store: Store, gateway: Gateway, env: TaskEnvelope,
               worktrees_dir: Path | None, checkpoint_path: Path | str) -> StepOutcome:
    out = run_task(store, gateway, env.task_id, worktrees_dir=worktrees_dir,
                   checkpoint_path=checkpoint_path)
    summary = (out.result.summary if out.result else "") or out.outcome
    return StepOutcome("code", env.description, env.task_id, str(out.status), summary[:2000])


def _act_step(store: Store, gateway: Gateway, env: TaskEnvelope,
              hub_factory: Any, allowed_tools: frozenset[str] | None = None) -> StepOutcome:
    out = act(store, gateway, env.description, hub_factory=hub_factory, env=env,
              allowed_tools=allowed_tools)
    extra = "".join(f"\nWaiting for your yes: {a.summary} ({a.approval_id})"
                    for a in out.pending)
    return StepOutcome("act", env.description, env.task_id, str(out.status),
                       (out.summary + extra)[:2000])


def handle(store: Store, gateway: Gateway, request: str, project: Path | None = None,
           hub_factory: Any = None, worktrees_dir: Path | None = None,
           checkpoint_path: Path | str = CHECKPOINT_PATH, channel: str = "cli",
           learn: bool = True, observe: bool = True,
           images: list[Image] | None = None) -> HandleOutcome:
    """Ezra as orchestrator: route the request, then run what it needs.

    - direct / unsupported: answered by intake (no department, no Guardian: D-007 Tier 0)
    - act: Artifact Creator runs now (every change is pre-checked by Guardian)
    - code: the task is created; `ezra run` starts it (as before)
    - chain: steps run in order; each later step gets the earlier results. A step that ends
      anything but done (held, escalated, failed) stops the chain, so nothing builds on work
      Guardian didn't pass.
    """
    memory = open_memory(store)
    if observe:  # a scheduled request isn't a new message from you each time it runs
        memory.observe(request, kind="message", channel=channel)
    # What Ezra knows about you reaches intake once, as ask()'s cached facts block (all
    # usable Learner facts, with ids so "forget" works), not a second time here.

    def _ask(text: str, images: list[Image] | None = None) -> IntakeResult:
        kw: dict[str, Any] = {}
        if project is not None:
            kw["project"] = project
        if images:
            kw["images"] = images
        return ask(gateway, text, **kw)
    intake = _ask(request, images)
    out = HandleOutcome(intake)
    try:
        _route(store, gateway, intake, out, _ask, hub_factory, worktrees_dir, checkpoint_path)
    finally:
        if learn:
            out.learned = _learn_quietly(store, gateway, memory)
    return out


def _learn_quietly(store: Store, gateway: Gateway, memory: Memory) -> ProfileOutcome | None:
    """Learn once enough is waiting. Never breaks the request it runs after."""
    try:
        return learn_pending(memory, gateway.call)
    except (GatewayError, BudgetHold, anthropic.AnthropicError) as e:
        store.log_event(None, "memory_learn_failed", error=str(e)[:300])
        return None


def _route(store, gateway, intake, out, _ask, hub_factory, worktrees_dir,
           checkpoint_path) -> None:
    if intake.route is Route.ACT and intake.envelope is not None:
        out.steps.append(_act_step(store, gateway, intake.envelope, hub_factory))
    elif intake.route is Route.CHAIN:
        store.log_event(intake.request_id, "chain_planned",
                        steps=[{"route": s.route, "description": s.description}
                               for s in intake.steps])
        earlier: list[StepOutcome] = []
        for i, step in enumerate(intake.steps, 1):
            context = "".join(f"\n\nResult of step {j} ({s.route}): {s.summary}"
                              for j, s in enumerate(earlier, 1))
            description = step.description + (f"\n\nEarlier steps:{context}" if earlier else "")
            if step.route is StepRoute.ACT:
                limits = gateway.limits
                env = TaskEnvelope(parent_task_id=intake.request_id,
                                   target_department=Department.ARTIFACT_CREATOR,
                                   description=description,
                                   counters=LoopCounters.from_limits(limits),
                                   budget=Budget(task_limit_usd=limits.task_budget_usd,
                                                 daily_limit_usd=limits.daily_budget_usd))
                store.save_task(env)
                res = _act_step(store, gateway, env, hub_factory)
            else:
                # A code step needs its own Acceptance Criteria: one more intake call, on
                # the step alone (with the earlier results), which must route to "code".
                sub = _ask(description)
                if sub.route is not Route.CODE or sub.envelope is None:
                    out.steps.append(StepOutcome("code", step.description, None, "not_started",
                                                 sub.answer or sub.unsupported_reason))
                    out.stopped_reason = f"step {i} couldn't be turned into a coding task"
                    break
                res = _code_step(store, gateway, sub.envelope, worktrees_dir, checkpoint_path)
            out.steps.append(res)
            earlier.append(res)
            if res.status != str(TaskStatus.DONE):
                out.stopped_reason = f"step {i} ended {res.status}, so the chain stopped"
                break
        store.log_event(intake.request_id, "chain_finished", steps=len(out.steps),
                        stopped=out.stopped_reason)


# -- Conductor: long jobs (docs/agent-workflow/03) -----------------------------------------


@dataclass
class JobResult:
    outcome: JobOutcome
    summaries: list[str]


def _why_stopped(store: Store, task_id: str) -> str:
    """Guardian's or the system's own reason a task didn't finish (latest such event)."""
    for e in reversed(store.events_for_task(task_id)):
        if e["kind"] in ("escalated", "held", "failed", "abandoned") and e.get("reason"):
            return str(e["reason"])[:600]
    return ""


def _job_executor(store: Store, gateway: Gateway, job_id: str, hub_factory: Any = None,
                  worktrees_dir: Path | None = None,
                  checkpoint_path: Path | str = CHECKPOINT_PATH) -> Any:
    """Sends one step to Code Joe or Artifact Creator, the same way a chain step is sent
    (so every change is Guardian-checked and every Gateway cap applies). A step's budget can
    never exceed the per-task cap in config/limits.yaml (D-009)."""
    limits = gateway.limits

    def execute(step: Any, earlier: list[str]) -> StepResult:
        context = "".join(f"\n- {line}" for line in earlier)
        description = (f"{step.brief}\n\nDone when: {step.finish_test}"
                       + (f"\n\nEarlier steps:{context}" if earlier else ""))
        cap = min(step.budget_usd, limits.task_budget_usd)
        budget = Budget(task_limit_usd=cap, daily_limit_usd=limits.daily_budget_usd)
        if step.department is Department.ARTIFACT_CREATOR:
            env = TaskEnvelope(parent_task_id=job_id, target_department=step.department,
                               description=description,
                               counters=LoopCounters.from_limits(limits), budget=budget)
            store.save_task(env)
            res = _act_step(store, gateway, env, hub_factory,
                            frozenset(step.tools) if step.tools else None)
        else:
            sub = ask(gateway, description)
            if sub.route is not Route.CODE or sub.envelope is None:
                return StepResult("failed", "couldn't turn this step into a coding task: "
                                  + (sub.answer or sub.unsupported_reason)[:300], 0.0)
            res = _code_step(store, gateway, sub.envelope, worktrees_dir, checkpoint_path)
        cost = store.spend_for_task(res.task_id) if res.task_id else 0.0
        status = {str(TaskStatus.DONE): "done", str(TaskStatus.HELD): "held"}.get(
            res.status, "failed")
        summary = res.summary
        if status != "done" and res.task_id:
            why = _why_stopped(store, res.task_id)
            summary = f"Stopped: {why}\n\n{summary}" if why else summary
        return StepResult(status, summary, cost)
    return execute


def _known_tool_names() -> set[str]:
    """Every tool a plan may name, as "server__tool": the servers the hub would open (the
    enabled ones in config/mcp.yaml, plus Google once you're signed in)."""
    cfg = load_mcp_config().with_google(GoogleAuth().connected())  # same as open_hub
    return {f"{n}{SEP}{t}" for n, srv in cfg.enabled().items() for t in srv.tools}


def run_job(store: Store, gateway: Gateway, goal: str, budget_usd: float, *,
            hub_factory: Any = None, worktrees_dir: Path | None = None,
            checkpoint_path: Path | str = CHECKPOINT_PATH,
            plan_only: bool = False) -> JobOutcome:
    """Plan a goal into checkpointed steps, then run them. `plan_only` stops after the plan is
    made and saved (the plan call is the only spend), so you can read it first."""
    job_id = new_id("job")
    plan = propose_plan(gateway, goal, budget_usd, job_id=job_id,
                        allowed_tools=_known_tool_names())
    store.save_job(plan.model_dump_json(), job_id, "planned", store.spend_for_task(job_id))
    if plan_only:
        return JobOutcome(job_id, "planned", store.spend_for_task(job_id), plan)
    return run_job_plan(store, plan, _job_executor(store, gateway, job_id, hub_factory,
                                                   worktrees_dir, checkpoint_path),
                        spent_usd=store.spend_for_task(job_id))


def resume_saved_job(store: Store, gateway: Gateway, job_id: str, *, hub_factory: Any = None,
                     worktrees_dir: Path | None = None,
                     checkpoint_path: Path | str = CHECKPOINT_PATH) -> JobOutcome:
    return resume_job(store, job_id, _job_executor(store, gateway, job_id, hub_factory,
                                                   worktrees_dir, checkpoint_path))


def answer_action_approval(store: Store, approval: ApprovalRecord, approved: bool,
                           note: str | None = None, hub_factory: Any = None) -> ArtifactOutcome:
    files = open_files()
    hub = (hub_factory or open_hub)(files)
    with _lease(store, approval.task_id), hub:
        return answer_action(store, hub, hub.config, Verifier(hub.config, hub, files),
                             approval, approved, note)


def open_memory(store: Store) -> Memory:
    """Learner's memory: the one place Ezra remembers things about you (Stage B)."""
    return Memory(store)


def memory_context(store: Store, message: str, token_cap: int | None = None) -> str:
    """For Clicker and other clients: a short prompt block of what's relevant about you.
    No model call, so it's fast; empty when nothing is relevant."""
    return open_memory(store).context_for(message, token_cap)[0]


def learn_message(store: Store, gateway: Gateway | None, text: str, channel: str = "clicker",
                  learn_now: bool = False) -> ProfileOutcome | None:
    """For Clicker and other clients: give Learner one of your messages. Screen text is
    refused (channel "screen"). Learning runs in batches unless learn_now."""
    memory = open_memory(store)
    memory.observe(text, kind="message", channel=channel)
    if gateway is None:
        return None
    if learn_now:
        return learn_pending(memory, gateway.call, force=True)
    return _learn_quietly(store, gateway, memory)


def usage(store: Store, days: int = 7) -> UsageReport:
    return usage_report(store, days)


def summarize_day(store: Store, gateway: Gateway, day: Any = None) -> SummaryOutcome:
    return daily_summary(store, open_memory(store), gateway.call, day)


def describe(out: HandleOutcome) -> str:
    """One plain text answer for a handled request (CLI, schedules, Clicker)."""
    r = out.intake
    if r.route is Route.DIRECT:
        return r.answer
    if r.route is Route.UNSUPPORTED:
        return f"Ezra can't do this yet: {r.unsupported_reason}"
    if r.route is Route.CODE and r.envelope is not None:
        return (f"Created task {r.envelope.task_id} for Code Joe: {r.task_title}. "
                f"Start it with: ezra run {r.envelope.task_id}")
    lines = [f"{s.route} ({s.status}): {s.summary}" for s in out.steps]
    if out.stopped_reason:
        lines.append(f"Stopped: {out.stopped_reason}")
    return "\n".join(lines)


def run_scheduled_job(store: Store, gateway: Gateway, job: str) -> str:
    """What a schedule runs: a built-in job, or a request handled like one you typed."""
    if job == "summary":
        out = summarize_day(store, gateway)
        return f"Summary saved to {out.path}" + ("" if out.checked else " (plain facts)")
    if job == "learn":
        res = learn_pending(open_memory(store), gateway.call, force=True)
        return res.skipped or f"{len(res.applied)} memory change(s) applied"
    return describe(handle(store, gateway, job, channel="schedule", observe=False))


def open_store(db_path: Path | str = DB_PATH) -> Store:
    return Store(db_path)


def open_gateway(store: Store, client: Any = None) -> Gateway:
    return Gateway(store=store, routing=load_routing(), limits=load_limits(),
                   pricing=load_pricing(), client=client)


def ask(gateway: Gateway, request: str, project: Path = PLAYGROUND_DIR, *,
        image: Image | None = None, images: list[Image] | None = None,
        read_links: Callable[..., list[PageRef]] | None = references.read_links,
        use_memory: bool = True, memory_context: str = "") -> IntakeResult:
    """Route a request: answer it, turn it into a task for Code Joe, save or forget a fact,
    or explain why not.
    - image/images: pictures the intake call sees (their bytes are never stored).
    - read_links: reads the web pages linked in the request first (None skips that).
    - use_memory: give intake the facts Ezra remembers about the user.
    - memory_context: Learner's profile block for this request (from handle())."""
    request_id = new_id("task")
    pages = read_links(request, gateway.store, request_id) if read_links else []
    facts = memory.facts_block(gateway.store) if use_memory else None
    if facts is not None:
        gateway.store.log_event(request_id, "memory_read", facts=len(facts.ids),
                                left_out=facts.left_out)
    return run_intake(gateway, request, project=project, limits=gateway.limits, image=image,
                      images=images, pages=pages, facts=facts, request_id=request_id,
                      memory_context=memory_context)


def benchmark(kind: str, text: str) -> BenchmarkScore:
    """Score one output against its reference benchmark (zero model calls)."""
    return score_benchmark(kind, text)


def check_references() -> list[tuple[ReferenceExample, BenchmarkScore, bool]]:
    """Score every reference example. ok means best passed cleanly or weak was caught."""
    out = []
    for ex in load_examples():
        s = score_benchmark(ex.scorer, ex.body)
        ok = s.clean if ex.expected_to_pass else not s.clean
        out.append((ex, s, ok))
    return out


@dataclass
class TaskView:
    envelope: TaskEnvelope
    status: TaskStatus
    spend_usd: float
    events: list[dict[str, Any]]
    reviews: list[GuardianReview]


def get_task(store: Store, task_id: str) -> TaskView | None:
    found = store.get_task(task_id)
    if found is None:
        return None
    envelope, status = found
    return TaskView(envelope=envelope, status=status, spend_usd=store.spend_for_task(task_id),
                    events=store.events_for_task(task_id),
                    reviews=store.reviews_for_task(task_id))


def pending_approvals(store: Store) -> list[ApprovalRecord]:
    return store.pending_approvals()


# -- Code Joe (M4) -----------------------------------------------------------------------


class RunError(Exception):
    pass


TERMINAL = (TaskStatus.DONE, TaskStatus.ESCALATED, TaskStatus.FAILED)


def _alive(lease: dict[str, Any]) -> bool:
    """Is the process that holds this lease still running? Only knowable on this machine;
    a lease from another host is treated as alive, to be safe."""
    if lease["host"] != socket.gethostname():
        return True
    if lease["pid"] == os.getpid():
        return False  # our own leftover (e.g. an earlier call in this process)
    try:
        os.kill(lease["pid"], 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _check_not_running(store: Store, task_id: str) -> None:
    lease = store.get_lease(task_id)
    if lease and _alive(lease):
        raise RunError(f"Task {task_id} is being worked on right now by process "
                       f"{lease['pid']} (started {lease['started_at'][:19]}Z). "
                       "Wait for it to finish.")


@contextlib.contextmanager
def _lease(store: Store, task_id: str):
    """Mark this process as the one driving the task, for as long as the block runs."""
    _check_not_running(store, task_id)
    pid = os.getpid()
    store.take_lease(task_id, pid, socket.gethostname())
    try:
        yield
    finally:
        store.release_lease(task_id, pid)


@dataclass
class RunOutcome:
    task_id: str
    status: TaskStatus
    outcome: str  # "passed", "escalated", "stopped" or "held"
    holds: list[dict[str, Any]]  # pending HOLDs: approval_id, node, summary
    result: StandardDepartmentResult | None
    review: GuardianReview | None  # the last Guardian review
    reviews: int  # how many reviews the task got (1, or 2 after a REVISE)
    stopped: list[str]
    spend_usd: float
    memory: str = "off"
    learning: LearnOutcome | None = None  # what Ezra learned from this task, if anything


def _graph(store: Store, gateway: Gateway, checkpoint_path: Path | str,
           worktrees_dir: Path | None, learning: LearningConfig | None = None):
    Path(checkpoint_path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(checkpoint_path), check_same_thread=False)
    ctx = Context(store=store, gateway=gateway, worktrees_dir=worktrees_dir or WORKTREES_DIR,
                  test_timeout=gateway.limits.test_timeout_seconds,
                  lessons=LessonProvider(store, learning or load_learning()),
                  standards=StandardsProvider(store, load_standards_config()))
    return build_graph(ctx, SqliteSaver(conn)), conn


def _learn_if_finished(store: Store, gateway: Gateway, out: RunOutcome,
                       learning: LearningConfig) -> RunOutcome:
    if out.memory == "lessons" and out.outcome in ("passed", "escalated"):
        out.learning = learn_from_task(store, gateway, out.task_id, learning)
        out.spend_usd = store.spend_for_task(out.task_id)
    return out


def _outcome(store: Store, app: Any, cfg: dict, task_id: str) -> RunOutcome:
    snap = app.get_state(cfg)
    values = snap.values
    holds = [i.value for i in snap.interrupts]
    result = values.get("result")
    review = values.get("review")
    return RunOutcome(
        task_id=task_id, status=store.get_task(task_id)[1],
        outcome="held" if holds else values.get("outcome", "stopped"), holds=holds,
        result=StandardDepartmentResult.model_validate(result) if result else None,
        review=GuardianReview.model_validate(review) if review else None,
        reviews=len(store.reviews_for_task(task_id)),
        stopped=values.get("stopped", []), spend_usd=store.spend_for_task(task_id),
        memory=values.get("memory", "off"))


def _drive(app: Any, payload: Any, cfg: dict, on_step: Any) -> None:
    for chunk in app.stream(payload, cfg, stream_mode="updates"):
        for node in chunk:
            if on_step and not node.startswith("__"):
                on_step(node)


def run_task(store: Store, gateway: Gateway, task_id: str,
             task_budget_usd: float | None = None,
             checkpoint_path: Path | str = CHECKPOINT_PATH,
             worktrees_dir: Path | None = None, on_step: Any = None,
             memory: str | None = None,
             learning: LearningConfig | None = None) -> RunOutcome:
    """Run Code Joe on a created task. `task_budget_usd` can only lower the cap for this run;
    raising it is the user's decision (an approved HOLD). `memory` overrides
    config/learning.yaml for this run: "off", "lessons" (use and learn) or "frozen" (use the
    lessons as they are, learn nothing: the held-out phase of the experiment)."""
    learning = learning or load_learning()
    memory = memory or learning.memory
    if memory not in ("off", "lessons", "frozen"):
        raise RunError(f"memory must be 'off', 'lessons' or 'frozen', not '{memory}'.")
    found = store.get_task(task_id)
    if found is None:
        raise RunError(f"No task '{task_id}'.")
    env, status = found
    if status is not TaskStatus.CREATED:
        raise RunError(f"Task {task_id} is {status}; only created tasks can be run.")
    cap = env.budget.task_limit_usd
    if task_budget_usd is not None:
        if task_budget_usd > cap:
            raise RunError(f"--task-budget can only lower the cap (max ${cap:.2f}).")
        cap = task_budget_usd
    app, conn = _graph(store, gateway, checkpoint_path, worktrees_dir, learning)
    cfg = {"configurable": {"thread_id": task_id}}
    try:
        with _lease(store, task_id):
            _drive(app, _start_payload(env, task_id, cap, memory), cfg, on_step)
        return _learn_if_finished(store, gateway, _outcome(store, app, cfg, task_id),
                                  learning)
    finally:
        conn.close()


def _start_payload(env: TaskEnvelope, task_id: str, cap: float,
                   memory: str = "off") -> dict[str, Any]:
    return {"task_id": task_id, "task_cap": cap, "daily_cap": env.budget.daily_limit_usd,
            "budget_extra_task": 0.0, "budget_extra_day": 0.0, "memory": memory}


def _resumable(snap: Any) -> bool:
    """Is there saved work left to run? `next` alone isn't enough: when parallel steps
    (Builder and Tester) all finished but the process was interrupted before LangGraph
    committed the step, `next` reads empty while `tasks` still holds their saved results.
    Found live in M6 with a real Ctrl-C."""
    return bool(snap.next) or bool(snap.tasks)


def resume_task(store: Store, gateway: Gateway, task_id: str,
                checkpoint_path: Path | str = CHECKPOINT_PATH,
                worktrees_dir: Path | None = None, on_step: Any = None,
                learning: LearningConfig | None = None) -> RunOutcome:
    """Continue a task that was cut off (a crash or Ctrl-C) from its last saved step.
    The step that was interrupted runs again from its start; finished steps don't.
    The run keeps the memory setting it started with."""
    learning = learning or load_learning()
    found = store.get_task(task_id)
    if found is None:
        raise RunError(f"No task '{task_id}'.")
    env, status = found
    if status in TERMINAL:
        raise RunError(f"Task {task_id} is {status}; there's nothing to resume.")
    _check_not_running(store, task_id)
    app, conn = _graph(store, gateway, checkpoint_path, worktrees_dir, learning)
    cfg = {"configurable": {"thread_id": task_id}}
    try:
        snap = app.get_state(cfg)
        if snap.interrupts:
            ids = ", ".join(i.value.get("approval_id", "?") for i in snap.interrupts)
            raise RunError(f"Task {task_id} is paused on a budget HOLD ({ids}). Answer it "
                           "with `ezra approve` or `ezra reject` instead.")
        if not snap.values:
            if status is TaskStatus.CREATED:
                raise RunError(f"Task {task_id} hasn't started yet. Use `ezra run {task_id}`.")
            payload: Any = _start_payload(env, task_id, env.budget.task_limit_usd,
                                          learning.memory)
        elif _resumable(snap):
            payload = None  # continue from the checkpoint
        else:
            raise RunError(f"Task {task_id}'s run already finished but its status is "
                           f"{status}. Use `ezra abandon {task_id}` to close it.")
        store.log_event(task_id, "run_resumed",
                        from_steps=list(snap.next) or [t.name for t in snap.tasks] or ["start"],
                        status_before=str(status))
        with _lease(store, task_id):
            _drive(app, payload, cfg, on_step)
        return _learn_if_finished(store, gateway, _outcome(store, app, cfg, task_id),
                                  learning)
    finally:
        conn.close()


def review_task(store: Store, gateway: Gateway, task_id: str,
                checkpoint_path: Path | str = CHECKPOINT_PATH,
                worktrees_dir: Path | None = None, on_step: Any = None) -> RunOutcome:
    """Give Guardian review to a task that was packaged but never reviewed (tasks run before
    Guardian existed). Its saved run is attached to the current graph as if `package` had
    just finished, so the normal path follows: review, then PASS, REVISE or ESCALATE."""
    found = store.get_task(task_id)
    if found is None:
        raise RunError(f"No task '{task_id}'.")
    _, status = found
    if status is not TaskStatus.IN_REVIEW:
        raise RunError(f"Task {task_id} is {status}; only tasks waiting in review "
                       "can be reviewed.")
    if store.reviews_for_task(task_id):
        raise RunError(f"Task {task_id} already has a Guardian review.")
    _check_not_running(store, task_id)
    app, conn = _graph(store, gateway, checkpoint_path, worktrees_dir)
    cfg = {"configurable": {"thread_id": task_id}}
    try:
        snap = app.get_state(cfg)
        if not snap.values.get("result"):
            raise RunError(f"Task {task_id} has no packaged result to review.")
        if _resumable(snap):
            raise RunError(f"Task {task_id} was cut off mid-run; use "
                           f"`ezra run {task_id} --resume`.")
        app.update_state(cfg, None, as_node="package")  # next step: review
        store.log_event(task_id, "review_requested", reason="packaged before review existed")
        with _lease(store, task_id):
            _drive(app, None, cfg, on_step)
        return _outcome(store, app, cfg, task_id)
    finally:
        conn.close()


def abandon_task(store: Store, task_id: str, reason: str = "") -> TaskStatus:
    """Close a stuck task as failed. Its branch and worktree are kept for you to inspect;
    its pending HOLDs are rejected so they stop showing up."""
    found = store.get_task(task_id)
    if found is None:
        raise RunError(f"No task '{task_id}'.")
    _, status = found
    if status in TERMINAL:
        raise RunError(f"Task {task_id} is already {status}.")
    _check_not_running(store, task_id)
    for a in store.approvals_for_task(task_id):
        if a.status is ApprovalStatus.PENDING:
            store.resolve_approval(a.approval_id, False, "task abandoned")
    store.set_task_status(task_id, TaskStatus.FAILED)
    store.log_event(task_id, "abandoned", status_before=str(status),
                    reason=reason or "abandoned by the user")
    return status


def default_extension(approval: ApprovalRecord) -> float:
    """Just enough to let the held call through, rounded up to 5 cents."""
    d = approval.details
    short = [0.0]
    if "task" in d.get("breaches", ["task"]):
        short.append(d["spent_task_usd"] + d["worst_case_usd"] - d["task_budget_usd"])
    if "daily" in d.get("breaches", []):
        short.append(d["spent_today_usd"] + d["worst_case_usd"] - d["daily_budget_usd"])
    return math.ceil(max(short) * 20 + 1e-9) / 20


def answer_hold(store: Store, gateway: Gateway, approval_id: str, approved: bool,
                extend_usd: float | None = None, note: str | None = None,
                checkpoint_path: Path | str = CHECKPOINT_PATH,
                worktrees_dir: Path | None = None, on_step: Any = None,
                learning: LearningConfig | None = None) -> RunOutcome:
    """Approve or reject a HOLD and resume the paused task (D-009 Level 1)."""
    learning = learning or load_learning()
    approval = store.get_approval(approval_id)
    if approval is None:
        raise RunError(f"No approval '{approval_id}'.")
    if approval.status is not ApprovalStatus.PENDING:
        raise RunError(f"Approval {approval_id} is already {approval.status}.")
    if approval.task_id is None or store.get_task(approval.task_id) is None:
        # A HOLD from `ezra ask`: nothing to resume, just record the answer.
        store.resolve_approval(approval_id, approved, note)
        raise RunError("That HOLD came from `ezra ask`; there's no task to resume. "
                       "Run the request again.")
    _check_not_running(store, approval.task_id)
    if approval.kind == APPROVAL_KIND:
        raise RunError("That's an action approval; use answer_action_approval.")
    extend = default_extension(approval) if extend_usd is None else extend_usd
    app, conn = _graph(store, gateway, checkpoint_path, worktrees_dir, learning)
    cfg = {"configurable": {"thread_id": approval.task_id}}
    try:
        snap = app.get_state(cfg)
        match = [i for i in snap.interrupts if i.value.get("approval_id") == approval_id]
        if not match:
            raise RunError(f"Task {approval.task_id} isn't paused on {approval_id}.")
        store.resolve_approval(approval_id, approved,
                               note or (f"extend ${extend:.2f}" if approved else "rejected"),
                               extra_details={"extend_usd": extend if approved else 0.0})
        store.log_event(approval.task_id, "hold_answered", approval_id=approval_id,
                        approved=approved, extend_usd=extend if approved else 0.0)
        with _lease(store, approval.task_id):
            _drive(app, Command(resume={match[0].id: {"approved": approved,
                                                      "extend_usd": extend}}), cfg, on_step)
        return _learn_if_finished(store, gateway, _outcome(store, app, cfg, approval.task_id),
                                  learning)
    finally:
        conn.close()


# -- Trace (M6) ------------------------------------------------------------------------


def get_trace(store: Store, task_id: str) -> Trace | None:
    """Everything that happened to a task, from the store alone (no model calls)."""
    return build_trace(store, task_id)


# -- lessons: progressive learning (D-012) -----------------------------------------------


def learn(store: Store, gateway: Gateway, task_id: str,
          learning: LearningConfig | None = None) -> LearnOutcome:
    """Learn from a finished task by hand (for tasks run with memory off, for example)."""
    return learn_from_task(store, gateway, task_id, learning or load_learning())


def list_lessons(store: Store, include_retired: bool = False) -> list[Lesson]:
    return store.lessons(None if include_retired else LessonStatus.ACTIVE)


def lesson_context(store: Store, query: str, limit: int = 5) -> list[Lesson]:
    """The active lessons most relevant to `query`, for a client's own prompt (the Mac app's
    spoken replies). Read-only: no model call, nothing recorded as used."""
    return lessons_for_query(store, query, limit)


def lesson_history(store: Store, lesson_id: str) -> tuple[Lesson, list[dict[str, Any]]] | None:
    lesson = store.get_lesson(lesson_id)
    return (lesson, store.lesson_history(lesson_id)) if lesson else None


def retire_lesson(store: Store, lesson_id: str, reason: str = "retired by you") -> Lesson:
    """The one-step rollback for an inferred lesson (D-009 Level 2)."""
    lesson = store.get_lesson(lesson_id)
    if lesson is None:
        raise RunError(f"No lesson '{lesson_id}'.")
    if lesson.status is LessonStatus.RETIRED:
        raise RunError(f"Lesson {lesson_id} is already retired.")
    return retire(store, lesson, reason)
