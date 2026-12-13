"""Local HTTP API for the UI (M7, D-011). A thin layer over ezra.core, like the CLI.

Safety:
- Served on 127.0.0.1 only (see `serve`).
- Requests whose Host isn't localhost are refused, which blocks DNS-rebinding pages.
- Every request that changes something (POST) needs the `X-Ezra-Client` header. A web page
  on another site can't add a custom header without a CORS preflight, and this server
  allows no cross-origin requests, so other sites can't start tasks or answer HOLDs.

Long actions (run, resume, review, approve, reject) start in a background thread and return
at once; the UI follows them through the live events stream.
"""

from __future__ import annotations

import base64
import binascii
import datetime as dt
import json
import subprocess
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from ezra import core, planner, projects, references
from ezra import memory as ezra_memory
from ezra.agent_map import build_map
from ezra.contracts import LessonStatus, Note, PlanItem, PlanKind, PlanSource
from ezra.gateway import (
    BudgetHold,
    Gateway,
    GatewayError,
    MissingCredentials,
    ModelRefusal,
    start_of_local_day,
)
from ezra.intake import IMAGE_TYPES, MAX_IMAGE_BYTES, MAX_IMAGES, Image, IntakeError
from ezra.learner import note_summary
from ezra.learner.retrieval import plain_line
from ezra.planner import calendar as plan_calendar
from ezra.planner import notes as plan_notes
from ezra.roster import agent_board, agent_stats, system_view
from ezra.store import Store
from ezra.trace import Trace

CLIENT_HEADER = "x-ezra-client"
LOCAL_HOSTS = {"127.0.0.1", "localhost", "[::1]", "testserver"}
UI_DIST = Path(__file__).resolve().parents[2] / "ui" / "dist"
# Everything the UI loads comes from this server: no CDNs, no web fonts, no inline scripts.
CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
       "font-src 'self'; connect-src 'self'; object-src 'none'; base-uri 'none'; "
       "form-action 'self'; frame-ancestors 'none'")


@dataclass
class Job:
    task_id: str
    action: str
    state: str = "running"  # running, finished, failed
    outcome: str | None = None
    error: str | None = None
    started_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())


class ImageBody(BaseModel):
    base64: str
    media_type: str


class AskBody(BaseModel):
    request: str
    image_base64: str | None = None  # optional screenshot (the Mac app sends this one)
    image_media_type: str | None = None
    images: list[ImageBody] = []  # the web UI's uploads, up to MAX_IMAGES


def _decode_image(b64: str, media_type: str) -> Image:
    if media_type not in IMAGE_TYPES:
        raise HTTPException(400, "Images must be PNG, JPEG, WebP or GIF.")
    # Check the encoded size first so a huge upload is never decoded.
    if len(b64) > (MAX_IMAGE_BYTES // 3 + 1) * 4 + 4:
        raise HTTPException(400, "The image is over 5 MB.")
    try:
        data = base64.b64decode(b64, validate=True)
    except (binascii.Error, ValueError) as e:
        raise HTTPException(400, "The image isn't valid base64.") from e
    if not data:
        raise HTTPException(400, "The image is empty.")
    if len(data) > MAX_IMAGE_BYTES:
        raise HTTPException(400, "The image is over 5 MB.")
    return Image(media_type=media_type, data=data)


def _images(body: AskBody) -> list[Image]:
    """Every attached image, checked; HTTP 400 for anything off."""
    out: list[Image] = []
    if body.image_base64 is not None or body.image_media_type is not None:
        if not body.image_base64 or not body.image_media_type:
            raise HTTPException(400, "Send image_base64 and image_media_type together.")
        out.append(_decode_image(body.image_base64, body.image_media_type))
    if len(out) + len(body.images) > MAX_IMAGES:
        raise HTTPException(400, f"Attach at most {MAX_IMAGES} images.")
    out += [_decode_image(i.base64, i.media_type) for i in body.images]
    return out


class MemoryBody(BaseModel):
    text: str


class ProjectBody(BaseModel):
    name: str
    about: str = ""


class RunBody(BaseModel):
    task_budget_usd: float | None = None  # can only lower the task's cap
    memory: str | None = None  # "off", "lessons" or "frozen" for this run only


class PlanBody(BaseModel):
    """Either `text` (a phrase the Planner parses) or `kind` + `title` and the fields."""

    model_config = {"extra": "forbid"}
    text: str | None = None
    kind: PlanKind | None = None
    title: str | None = None
    date: dt.date | None = None
    start: dt.time | None = None
    end: dt.time | None = None
    note: str = ""
    note_id: str | None = None
    source: PlanSource = PlanSource.YOU


class PlanPatch(BaseModel):
    """Only the fields sent are changed."""

    model_config = {"extra": "forbid"}
    kind: PlanKind | None = None
    title: str | None = None
    date: dt.date | None = None
    start: dt.time | None = None
    end: dt.time | None = None
    done: bool | None = None
    note: str | None = None
    note_id: str | None = None


class ImportedNoteBody(BaseModel):
    model_config = {"extra": "forbid"}
    text: str
    saved_at: datetime  # must carry a time zone, e.g. "2026-11-10T09:41:00+02:00"


class NotesImportBody(BaseModel):
    """Notes the notch app saved on its own (offline or before the merge)."""

    model_config = {"extra": "forbid"}
    notes: list[ImportedNoteBody]
    source: PlanSource = PlanSource.CLICKER


MAX_NOTES_PER_IMPORT = 5000


class NoteBody(BaseModel):
    model_config = {"extra": "forbid"}
    text: str
    title: str = ""
    source: PlanSource = PlanSource.YOU


class NotePatch(BaseModel):
    """Only the fields sent are changed (the editor autosaves title and text)."""

    model_config = {"extra": "forbid"}
    title: str | None = None
    text: str | None = None


class SuggestionBody(BaseModel):
    model_config = {"extra": "forbid"}
    key: str


class ConductorJobBody(BaseModel):
    goal: str
    budget_usd: float = 2.0
    confirmed_over_cap: bool = False  # your yes to a job budget above the per-task cap (D-009)


class AnswerBody(BaseModel):
    approved: bool
    extend_usd: float | None = None


def _hostname(host: str) -> str:
    """The Host header without its port ("[::1]:8765" -> "[::1]")."""
    if host.startswith("["):
        return host.split("]", 1)[0] + "]"
    return host.rsplit(":", 1)[0]


def _dump(obj: Any) -> Any:
    return obj.model_dump(mode="json") if hasattr(obj, "model_dump") else obj


def trace_json(tr: Trace) -> dict[str, Any]:
    return {
        "task": _dump(tr.envelope), "status": str(tr.status), "verdict": tr.verdict,
        "spend_usd": tr.spend_usd, "calls": tr.calls, "unpriced_calls": tr.unpriced_calls,
        "rows": [{"at": r.at.isoformat(), "step": r.step, "kind": r.kind, "detail": r.detail,
                  "data": r.data, "invocation": _dump(r.invocation) if r.invocation else None}
                 for r in tr.rows],
        "totals": [t.__dict__ for t in tr.totals],
        "reviews": [_dump(r) for r in tr.reviews],
        "approvals": [_dump(a) for a in tr.approvals],
    }


def outcome_json(out: core.RunOutcome) -> dict[str, Any]:
    return {"task_id": out.task_id, "status": str(out.status), "outcome": out.outcome,
            "holds": out.holds, "stopped": out.stopped, "spend_usd": out.spend_usd,
            "reviews": out.reviews, "review": _dump(out.review) if out.review else None,
            "result": _dump(out.result) if out.result else None}


def create_app(open_store: Callable[[], Store] = core.open_store,
               open_gateway: Callable[[Store], Gateway] = core.open_gateway,
               run_kwargs: dict[str, Any] | None = None,
               poll_seconds: float = 0.5,
               read_links: Callable[..., Any] = references.read_links,
               calendar: plan_calendar.Calendar | None = None) -> FastAPI:
    """`open_store`/`open_gateway` and `run_kwargs` (checkpoint and worktree paths) are
    injectable so tests can use temporary files and scripted models. `read_links` reads the
    web pages linked in a request (tests pass a fake, so they never go online)."""
    app = FastAPI(title="Ezra", docs_url=None, redoc_url=None, openapi_url=None)
    cal = calendar or plan_calendar.google_calendar()
    jobs: dict[str, Job] = {}
    jobs_lock = threading.Lock()
    extra = run_kwargs or {}

    @app.middleware("http")
    async def local_only(request: Request, call_next):
        if _hostname(request.headers.get("host") or "") not in LOCAL_HOSTS:
            return JSONResponse({"detail": "Ezra only answers on localhost."}, 403)
        if request.method not in ("GET", "HEAD") and not request.headers.get(CLIENT_HEADER):
            return JSONResponse({"detail": f"Missing {CLIENT_HEADER} header."}, 403)
        response = await call_next(request)
        response.headers["Content-Security-Policy"] = CSP
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    def with_store(fn: Callable[[Store], Any]) -> Any:
        store = open_store()
        try:
            return fn(store)
        finally:
            store.close()

    # -- reads ----------------------------------------------------------------------

    @app.get("/api/status")
    def status() -> dict[str, Any]:
        def read(store: Store) -> dict[str, Any]:
            limits = core.load_limits()
            return {"spent_today_usd": store.spend_since(start_of_local_day(
                        datetime.now(UTC))),
                    "daily_limit_usd": limits.daily_budget_usd,
                    "task_limit_usd": limits.task_budget_usd,
                    "pending_approvals": len(store.pending_approvals()),
                    "last_event_id": store.last_event_id(),
                    "running": sorted(t for t, j in jobs.items() if j.state == "running")}
        return with_store(read)

    @app.get("/api/tasks")
    def tasks(limit: int = 50) -> list[dict[str, Any]]:
        def read(store: Store) -> list[dict[str, Any]]:
            out = []
            for t in store.list_tasks(limit):
                reviews = store.reviews_for_task(t["task_id"])
                out.append({**t, "verdict": str(reviews[-1].verdict) if reviews else None,
                            "job": jobs[t["task_id"]].__dict__ if t["task_id"] in jobs
                            else None})
            return out
        return with_store(read)

    @app.get("/api/tasks/{task_id}")
    def task(task_id: str) -> dict[str, Any]:
        tr = with_store(lambda s: core.get_trace(s, task_id))
        if tr is None:
            raise HTTPException(404, f"No task '{task_id}'.")
        data = trace_json(tr)
        data["title"] = with_store(lambda s: s.task_title(task_id))
        data["job"] = jobs[task_id].__dict__ if task_id in jobs else None
        return data

    @app.get("/api/texts/{sha}")
    def text(sha: str) -> dict[str, str]:
        found = with_store(lambda s: s.get_text(sha))
        if found is None:
            raise HTTPException(404, "No stored text with that hash.")
        return {"sha": sha, "text": found}

    @app.get("/api/system")
    def system() -> dict[str, Any]:
        return with_store(system_view)

    @app.get("/api/tasks/{task_id}/diff")
    def diff(task_id: str) -> dict[str, Any]:
        """What the task changed on its branch, against where it started (read-only git)."""
        found = with_store(lambda s: s.get_task(task_id))
        if found is None:
            raise HTTPException(404, f"No task '{task_id}'.")
        env, _ = found
        branch = f"ezra/{task_id}"
        try:
            out = subprocess.run(["git", "diff", "--no-color", f"HEAD...{branch}"],
                                 cwd=env.project_ref, capture_output=True, text=True,
                                 timeout=20)
        except (OSError, subprocess.TimeoutExpired) as e:
            raise HTTPException(500, f"git diff failed: {e}") from e
        if out.returncode != 0:
            return {"branch": branch, "diff": "", "note": "No branch yet: the task hasn't "
                    "made changes."}
        text = out.stdout
        return {"branch": branch, "diff": text[:300_000],
                "truncated": len(text) > 300_000}

    @app.get("/api/agents/board")
    def board() -> dict[str, Any]:
        running = {t for t, j in jobs.items() if j.state == "running"}
        return with_store(lambda s: agent_board(s, running))

    @app.get("/api/agents")
    def agents() -> list[dict[str, Any]]:
        return with_store(agent_stats)

    @app.get("/api/map")
    def live_map(task_id: str | None = None) -> dict[str, Any]:
        """Which agents and tools a task used, with calls, tokens and cost. No model call."""
        return with_store(lambda s: build_map(s, task_id))

    # -- memory: facts about the user (the Memory page) --------------------------------

    def _memory_view(store: Store) -> dict[str, Any]:
        facts = ezra_memory.list_facts(store, include_forgotten=True)
        block = ezra_memory.facts_block(store)
        return {"facts": facts,
                "in_context": block.ids if block else [],
                "block_chars": len(block.text) if block else 0,
                "max_block_chars": ezra_memory.MAX_BLOCK_CHARS,
                "lessons_active": len(store.lessons(status=LessonStatus.ACTIVE))}

    @app.get("/api/memory")
    def memory_view() -> dict[str, Any]:
        return with_store(_memory_view)

    @app.get("/api/memory/{memory_id}/history")
    def memory_history(memory_id: str) -> list[dict[str, Any]]:
        return with_store(lambda s: ezra_memory.history(s, memory_id))

    # -- Ezra's own projects (~/Ezra/projects) -----------------------------------------

    @app.get("/api/projects")
    def project_list() -> list[dict[str, Any]]:
        return [{"name": p.name, "path": str(p.path), "about": p.description}
                for p in projects.list_projects()]

    @app.post("/api/projects")
    def project_new(body: ProjectBody) -> dict[str, Any]:
        try:
            p = projects.new_project(body.name, body.about)
        except projects.ProjectError as e:
            raise HTTPException(400, str(e)) from e
        return {"name": p.name, "path": str(p.path), "about": p.description}

    @app.post("/api/memory")
    def memory_add(body: MemoryBody) -> dict[str, Any]:
        try:
            return with_store(lambda s: ezra_memory.remember(s, body.text, "ui"))
        except ezra_memory.MemoryError_ as e:
            raise HTTPException(400, str(e)) from e

    @app.post("/api/memory/{memory_id}")
    def memory_edit(memory_id: str, body: MemoryBody) -> dict[str, Any]:
        try:
            return with_store(lambda s: ezra_memory.edit(s, memory_id, body.text, "ui"))
        except ezra_memory.MemoryError_ as e:
            raise HTTPException(404 if "No memory" in str(e) else 400, str(e)) from e

    @app.post("/api/memory/{memory_id}/forget")
    def memory_forget(memory_id: str) -> dict[str, Any]:
        if not with_store(lambda s: ezra_memory.forget(s, memory_id, "ui")):
            raise HTTPException(404, f"No memory {memory_id}.")
        return {"forgotten": memory_id}

    @app.get("/api/approvals")
    def approvals() -> list[dict[str, Any]]:
        return [_dump(a) for a in with_store(core.pending_approvals)]

    @app.get("/api/events")
    def events(after: int = 0, task_id: str | None = None) -> list[dict[str, Any]]:
        return with_store(lambda s: s.events_after(after, task_id))

    @app.get("/api/events/stream")
    def events_stream(request: Request, after: int = 0, task_id: str | None = None,
                      max_seconds: float = 3600.0) -> StreamingResponse:
        """Server-Sent Events: new rows from the events table as they're written."""
        def gen() -> Iterator[str]:
            last, deadline = after, time.monotonic() + max_seconds
            store = open_store()
            try:
                yield ": connected\n\n"
                while time.monotonic() < deadline:
                    rows = store.events_after(last, task_id)
                    for row in rows:
                        last = row["id"]
                        yield f"id: {row['id']}\ndata: {json.dumps(row, default=str)}\n\n"
                    if not rows:
                        yield ": keep-alive\n\n"
                        time.sleep(poll_seconds)
            finally:
                store.close()
        return StreamingResponse(gen(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache"})

    # -- actions ----------------------------------------------------------------------

    @app.post("/api/ask")
    def ask(body: AskBody) -> dict[str, Any]:
        if not body.request.strip():
            raise HTTPException(400, "Ask something first.")
        images = _images(body)
        store = open_store()
        try:
            result = core.ask(open_gateway(store), body.request, images=images,
                              read_links=read_links)
        except MissingCredentials as e:
            raise HTTPException(503, str(e)) from e
        except BudgetHold as hold:
            raise HTTPException(409, {"hold": _dump(hold.approval)}) from hold
        except (ModelRefusal, GatewayError, IntakeError) as e:
            raise HTTPException(502, str(e)) from e
        finally:
            store.close()
        return {"route": str(result.route), "answer": result.answer,
                "unsupported_reason": result.unsupported_reason, "title": result.task_title,
                "task": _dump(result.envelope) if result.envelope else None,
                "remembered": result.remembered, "forgotten": result.forgotten,
                "request_id": result.request_id,
                "cost_usd": sum(i.actual_cost_usd or 0.0 for i in result.invocations)}

    def start_job(task_id: str, action: str, fn: Callable[[Store, Gateway], Any]) -> Job:
        with jobs_lock:
            current = jobs.get(task_id)
            if current and current.state == "running":
                raise HTTPException(409, f"{task_id} already has a {current.action} "
                                         "in progress.")
            job = jobs[task_id] = Job(task_id=task_id, action=action)

        def work() -> None:
            store = open_store()
            try:
                out = fn(store, open_gateway(store))
                job.outcome = out.outcome
                job.state = "finished"
            except core.RunError as e:
                job.state, job.error = "failed", str(e)
            except MissingCredentials as e:
                job.state, job.error = "failed", str(e)
            except Exception as e:  # report anything else to the UI rather than vanish
                job.state, job.error = "failed", f"{type(e).__name__}: {e}"
            finally:
                store.close()

        threading.Thread(target=work, name=f"ezra-{action}-{task_id}", daemon=True).start()
        return job

    def precheck(task_id: str, fn: Callable[[Store], Any]) -> None:
        """Run the cheap checks in the request, so obvious refusals come back as errors
        instead of a failed background job."""
        try:
            with_store(fn)
        except core.RunError as e:
            raise HTTPException(409, str(e)) from e

    def _created(store: Store, task_id: str) -> None:
        found = store.get_task(task_id)
        if found is None:
            raise core.RunError(f"No task '{task_id}'.")
        if found[1] is not core.TaskStatus.CREATED:
            raise core.RunError(f"Task {task_id} is {found[1]}; only created tasks can be run.")

    @app.post("/api/tasks/{task_id}/run", status_code=202)
    def run(task_id: str, body: RunBody | None = None) -> dict[str, Any]:
        precheck(task_id, lambda s: _created(s, task_id))
        cap = body.task_budget_usd if body else None
        if cap is not None:
            limit = core.load_limits().task_budget_usd
            if not 0 < cap <= limit:
                raise HTTPException(400, f"A run's cap can only be lowered (max ${limit:.2f}).")
        memory = body.memory if body else None
        if memory not in (None, "off", "lessons", "frozen"):
            raise HTTPException(400, "memory must be off, lessons or frozen.")
        return start_job(task_id, "run", lambda s, gw: core.run_task(
            s, gw, task_id, task_budget_usd=cap, memory=memory, **extra)).__dict__

    @app.post("/api/tasks/{task_id}/learn", status_code=202)
    def learn(task_id: str) -> dict[str, Any]:
        @dataclass
        class _Done:
            outcome: str

        def go(s: Store, gw: Gateway) -> _Done:
            out = core.learn(s, gw, task_id)
            return _Done("skipped" if out.skipped and not out.reflected else "learned")
        return start_job(task_id, "learn", go).__dict__

    @app.get("/api/lessons")
    def lessons() -> list[dict[str, Any]]:
        found = with_store(lambda s: core.list_lessons(s, include_retired=True))
        return [_dump(x) for x in found]

    # Registered before /api/lessons/{lesson_id}, which would otherwise take "context".
    @app.get("/api/lessons/context")
    def lessons_context(q: str = "", limit: int = 5) -> dict[str, Any]:
        """Active lessons relevant to q, for the Mac app's own prompt. No model call."""
        if not 1 <= limit <= 10:
            raise HTTPException(400, "limit must be between 1 and 10.")
        found = with_store(lambda s: core.lesson_context(s, q, limit))
        return {"lessons": [{"lesson_id": x.lesson_id, "text": x.text} for x in found],
                "prompt_text": "\n".join(plain_line(x) for x in found)}

    @app.get("/api/lessons/{lesson_id}")
    def lesson(lesson_id: str) -> dict[str, Any]:
        found = with_store(lambda s: core.lesson_history(s, lesson_id))
        if found is None:
            raise HTTPException(404, f"No lesson '{lesson_id}'.")
        les, history = found
        return {"lesson": _dump(les), "history": history}

    @app.post("/api/lessons/{lesson_id}/retire")
    def retire(lesson_id: str) -> dict[str, Any]:
        try:
            done = with_store(lambda s: core.retire_lesson(s, lesson_id, "retired in the UI"))
            return _dump(done)
        except core.RunError as e:
            raise HTTPException(409, str(e)) from e

    @app.post("/api/tasks/{task_id}/resume", status_code=202)
    def resume(task_id: str) -> dict[str, Any]:
        return start_job(task_id, "resume", lambda s, gw: core.resume_task(
            s, gw, task_id, **extra)).__dict__

    @app.post("/api/tasks/{task_id}/review", status_code=202)
    def review(task_id: str) -> dict[str, Any]:
        return start_job(task_id, "review", lambda s, gw: core.review_task(
            s, gw, task_id, **extra)).__dict__

    @app.post("/api/tasks/{task_id}/abandon")
    def abandon(task_id: str) -> dict[str, Any]:
        try:
            before = with_store(lambda s: core.abandon_task(s, task_id, "abandoned in the UI"))
        except core.RunError as e:
            raise HTTPException(409, str(e)) from e
        return {"task_id": task_id, "status_before": str(before), "status": "failed"}

    @app.post("/api/approvals/{approval_id}", status_code=202)
    def answer(approval_id: str, body: AnswerBody) -> dict[str, Any]:
        rec = with_store(lambda s: s.get_approval(approval_id))
        if rec is None:
            raise HTTPException(404, f"No approval '{approval_id}'.")
        if rec.task_id is None:
            raise HTTPException(409, "That HOLD came from a question, not a task. "
                                     "Ask again instead.")
        return start_job(rec.task_id, "approve" if body.approved else "reject",
                         lambda s, gw: core.answer_hold(
                             s, gw, approval_id, body.approved,
                             extend_usd=body.extend_usd, **extra)).__dict__

    # -- conductor jobs: a long goal as checkpointed steps (plan first, then your go) ------

    def _job_view(store: Store, job_id: str) -> dict[str, Any]:
        found = store.get_job(job_id)
        if found is None:
            raise HTTPException(404, f"No job '{job_id}'.")
        plan_json, status, spent = found
        plan = json.loads(plan_json)
        return {"job_id": job_id, "status": status, "spent_usd": spent, "goal": plan["goal"],
                "budget_usd": plan["budget_usd"], "steps": plan["steps"]}

    @app.post("/api/conductor/jobs", status_code=201)
    def conductor_plan(body: ConductorJobBody) -> dict[str, Any]:
        """Plan a goal (one cheap model call). Nothing runs until you start it."""
        limits = core.load_limits()
        if body.budget_usd <= 0:
            raise HTTPException(400, "The budget must be above zero.")
        if body.budget_usd > limits.task_budget_usd and not body.confirmed_over_cap:
            raise HTTPException(409, f"A job budget above ${limits.task_budget_usd:.2f} needs "
                                     "your yes: send confirmed_over_cap once you've agreed.")
        if body.budget_usd > limits.daily_budget_usd:
            raise HTTPException(400, f"The daily cap is ${limits.daily_budget_usd:.2f}.")
        store = open_store()
        try:
            out = core.run_job(store, open_gateway(store), body.goal, body.budget_usd,
                               plan_only=True, **extra)
            return _job_view(store, out.job_id)
        except MissingCredentials as e:
            raise HTTPException(503, str(e)) from e
        except BudgetHold as hold:
            raise HTTPException(409, {"hold": _dump(hold.approval)}) from hold
        except (ModelRefusal, GatewayError, core.PlanError) as e:
            raise HTTPException(502, str(e)) from e
        finally:
            store.close()

    @app.get("/api/conductor/jobs/{job_id}")
    def conductor_job(job_id: str) -> dict[str, Any]:
        view = with_store(lambda s: _job_view(s, job_id))
        running = jobs.get(job_id)
        view["running"] = bool(running and running.state == "running")
        view["error"] = running.error if running else None
        return view

    @app.post("/api/conductor/jobs/{job_id}/start", status_code=202)
    def conductor_start(job_id: str) -> dict[str, Any]:
        """Run (or resume) a planned job in the background. Watch it with
        /api/events/stream?task_id=<job_id> or GET /api/conductor/jobs/<job_id>."""
        view = with_store(lambda s: _job_view(s, job_id))
        if view["status"] in ("done", "failed") and all(
                st["status"] == "done" for st in view["steps"]):
            raise HTTPException(409, "That job is already finished.")

        def go(s: Store, gw: Gateway) -> Any:
            res = core.resume_saved_job(s, gw, job_id, **extra)
            return SimpleNamespace(outcome={"status": res.status, "spent_usd": res.spent_usd})
        return start_job(job_id, "conductor", go).__dict__

    @app.get("/api/jobs/{task_id}")
    def job(task_id: str) -> dict[str, Any]:
        if task_id not in jobs:
            raise HTTPException(404, "No job for that task in this server session.")
        return jobs[task_id].__dict__

    # -- planner (D-017) ----------------------------------------------------------------

    @app.get("/api/plan")
    def plan(days: int = 7, start: dt.date | None = None) -> dict[str, Any]:
        """Items from `start` (default today) for `days` days, plus undated ones, and the
        clashes among them."""
        if not 1 <= days <= 366:
            raise HTTPException(400, "days must be between 1 and 366.")
        first = start or planner.local_today()
        items = with_store(lambda s: planner.upcoming(s, days, today=first))
        google = cal.view(first, first + dt.timedelta(days=days - 1))
        items = sorted(items + google.items, key=planner.plan_order)
        return {"items": [_dump(x) for x in items],
                "clashes": [c.as_json() for c in planner.find_clashes(items)],
                "calendar": google.as_json()}

    def _calendar_days(day: dt.date | None) -> list[PlanItem]:
        """Google Calendar events on one day, for a clash check (none if not signed in)."""
        return cal.view(day, day).items if day else []

    # Registered before /api/plan/{item_id}.
    @app.get("/api/plan/from-notes")
    def plan_from_notes() -> list[dict[str, Any]]:
        """"Found in your notes": dated lines not yet planned, and plans a note disagrees with."""
        return with_store(lambda s: plan_notes.suggestions(s, planner.local_today()))

    @app.get("/api/plan/clashes")
    def plan_clashes(days: int | None = None) -> list[dict[str, Any]]:
        today = planner.local_today()
        # Google is read for the next 30 days at most (or `days`, if fewer).
        google = cal.view(today, today + dt.timedelta(days=min(days or 30, 30) - 1)).items
        return [c.as_json() for c in with_store(
            lambda s: planner.upcoming_clashes(s, days, today=today, extra=google))]

    @app.post("/api/plan", status_code=201)
    def plan_add(body: PlanBody) -> dict[str, Any]:
        if body.source is PlanSource.GOOGLE:
            raise HTTPException(400, "Google Calendar events are read from Google, not added here.")
        try:
            if body.text is not None:
                fields = body.model_dump(exclude={"text", "source"}, exclude_defaults=True)
                if fields:
                    raise HTTPException(400, "Send either text or the fields, not both.")
                item, clashes = with_store(lambda s: planner.add_from_text(
                    s, body.text, source=body.source))
            else:
                item = PlanItem(**body.model_dump(exclude={"text"}))
                item, clashes = with_store(lambda s: planner.add(s, item))
        except (planner.PlanParseError, ValueError) as e:
            raise HTTPException(400, str(e)) from e
        google = _calendar_days(item.date)
        if google:
            clashes = with_store(lambda s: planner.clashes_for(s, item, extra=google))
        return {"item": _dump(item), "clashes": [c.as_json() for c in clashes]}

    @app.patch("/api/plan/{item_id}")
    def plan_update(item_id: str, body: PlanPatch) -> dict[str, Any]:
        changes = body.model_dump(exclude_unset=True)
        def go(s: Store) -> tuple[PlanItem, list[planner.Clash]]:
            item = s.update_plan_item(item_id, **changes)
            return item, planner.clashes_for(s, item, extra=_calendar_days(item.date))
        try:
            item, clashes = with_store(go)
        except KeyError as e:
            raise HTTPException(404, f"No plan item '{item_id}'.") from e
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        return {"item": _dump(item), "clashes": [c.as_json() for c in clashes]}

    @app.delete("/api/plan/{item_id}")
    def plan_delete(item_id: str) -> dict[str, Any]:
        try:
            return {"removed": _dump(with_store(lambda s: s.delete_plan_item(item_id)))}
        except KeyError as e:
            raise HTTPException(404, f"No plan item '{item_id}'.") from e

    # -- notes (Ezra Studio) ------------------------------------------------------------

    @app.get("/api/notes")
    def notes(limit: int = 200) -> list[dict[str, Any]]:
        if not 1 <= limit <= 1000:
            raise HTTPException(400, "limit must be between 1 and 1000.")
        return [_dump(n) for n in with_store(lambda s: s.notes(limit))]

    @app.post("/api/notes", status_code=201)
    def note_add(body: NoteBody) -> dict[str, Any]:
        try:
            note = Note(**body.model_dump())
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        return _dump(with_store(lambda s: s.add_note(note)))

    # Registered before /api/notes/{note_id}/...
    @app.get("/api/notes/brief")
    def notes_brief() -> list[dict[str, Any]]:
        """Per note: a preview or summary, and how it relates to the plan (list tags)."""
        return with_store(lambda s: plan_notes.briefs(s, planner.local_today()))

    @app.patch("/api/notes/{note_id}")
    def note_update(note_id: str, body: NotePatch) -> dict[str, Any]:
        changes = {k: v for k, v in body.model_dump(exclude_unset=True).items() if v is not None}
        try:
            return _dump(with_store(lambda s: s.update_note(note_id, **changes)))
        except KeyError as e:
            raise HTTPException(404, f"No note '{note_id}'.") from e
        except ValueError as e:
            raise HTTPException(400, "A note can't be blank." if "blank" in str(e)
                                else str(e)) from e

    @app.get("/api/notes/{note_id}/insights")
    def note_insights(note_id: str) -> dict[str, Any]:
        try:
            return with_store(lambda s: plan_notes.note_insights(
                s, note_id, planner.local_today()).as_json())
        except KeyError as e:
            raise HTTPException(404, f"No note '{note_id}'.") from e

    def _from_note(fn: Callable[..., Any], note_id: str, key: str) -> dict[str, Any]:
        try:
            item, clashes = with_store(lambda s: fn(s, note_id, key, planner.local_today()))
        except KeyError as e:
            raise HTTPException(404, f"No note '{note_id}'.") from e
        except LookupError as e:
            raise HTTPException(409, str(e)) from e
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        return {"item": _dump(item), "clashes": [c.as_json() for c in clashes]}

    @app.post("/api/notes/{note_id}/plan", status_code=201)
    def note_to_plan(note_id: str, body: SuggestionBody) -> dict[str, Any]:
        return _from_note(plan_notes.add_from_note, note_id, body.key)

    @app.post("/api/notes/{note_id}/move")
    def note_moves_plan(note_id: str, body: SuggestionBody) -> dict[str, Any]:
        return _from_note(plan_notes.move_to_note, note_id, body.key)

    @app.post("/api/notes/{note_id}/dismiss")
    def note_dismiss(note_id: str, body: SuggestionBody) -> dict[str, Any]:
        try:
            return _dump(with_store(lambda s: plan_notes.dismiss(s, note_id, body.key)))
        except KeyError as e:
            raise HTTPException(404, f"No note '{note_id}'.") from e

    @app.post("/api/notes/{note_id}/summarize")
    def note_summarize(note_id: str) -> dict[str, Any]:
        store = open_store()
        try:
            note, inv = note_summary.summarize_note(store, open_gateway(store), note_id)
        except KeyError as e:
            raise HTTPException(404, f"No note '{note_id}'.") from e
        except MissingCredentials as e:
            raise HTTPException(503, str(e)) from e
        except BudgetHold as hold:
            raise HTTPException(409, {"hold": _dump(hold.approval)}) from hold
        except (ModelRefusal, GatewayError, note_summary.SummaryError) as e:
            raise HTTPException(502, str(e)) from e
        finally:
            store.close()
        return {"note": _dump(note), "cost_usd": inv.actual_cost_usd or 0.0}

    @app.post("/api/notes/import")
    def notes_import(body: NotesImportBody) -> dict[str, int]:
        # Safe to repeat: notes already in the notebook (same words, same minute) are skipped.
        from ezra.notes_import import MAX_IMPORT_TEXT_CHARS
        if len(body.notes) > MAX_NOTES_PER_IMPORT:
            raise HTTPException(400, f"Send at most {MAX_NOTES_PER_IMPORT} notes at a time.")
        items = []
        for n in body.notes:
            if n.saved_at.tzinfo is None:
                raise HTTPException(400, "Every saved_at needs a time zone.")
            if len(n.text) > MAX_IMPORT_TEXT_CHARS:
                raise HTTPException(400, f"A note can be at most {MAX_IMPORT_TEXT_CHARS} "
                                         "characters.")
            items.append((n.text, n.saved_at))
        added, skipped = with_store(lambda s: s.import_notes(items, body.source))
        return {"added": added, "skipped": skipped}

    @app.delete("/api/notes/{note_id}")
    def note_delete(note_id: str) -> dict[str, Any]:
        try:
            return {"removed": _dump(with_store(lambda s: s.delete_note(note_id)))}
        except KeyError as e:
            raise HTTPException(404, f"No note '{note_id}'.") from e

    # -- the built UI, if present ---------------------------------------------------------

    if UI_DIST.is_dir():
        app.mount("/assets", StaticFiles(directory=UI_DIST / "assets"), name="assets")

        @app.get("/{path:path}", include_in_schema=False)
        def spa(path: str) -> FileResponse:
            return FileResponse(UI_DIST / "index.html")

    return app


def serve(port: int = 8765) -> None:
    import uvicorn
    uvicorn.run(create_app(), host="127.0.0.1", port=port, log_level="warning")
