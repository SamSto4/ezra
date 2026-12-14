"""Command-line interface. A thin client over ezra.core: it parses arguments and prints."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import anthropic

from ezra import core, memory, planner, projects
from ezra.conductor.plan import PlanError
from ezra.contracts import AcceptanceCriterion, ModelInvocation
from ezra.gateway import BudgetHold, GatewayError, MissingCredentials, ModelRefusal
from ezra.intake import MAX_IMAGE_BYTES, Image, IntakeError, Route

EXIT_OK, EXIT_ERROR, EXIT_HOLD = 0, 1, 2


def _footer(invocations: list[ModelInvocation]) -> str:
    inv = invocations[-1]
    costs = [i.actual_cost_usd for i in invocations]
    cost = (f"${sum(costs):.6f}" if all(c is not None for c in costs) else "cost unknown")
    model = inv.model_id + (f" (fallback from {inv.requested_model})" if inv.fallback_used else "")
    calls = f" · {len(invocations)} calls" if len(invocations) > 1 else ""
    return (f"{model}{calls} · in {sum(i.input_tokens for i in invocations)} · "
            f"out {sum(i.output_tokens for i in invocations)} · "
            f"cache read {sum(i.cache_read_tokens for i in invocations)} / "
            f"write {sum(i.cache_creation_tokens for i in invocations)} · {cost} · "
            f"{sum(i.latency_ms for i in invocations) / 1000:.1f}s")


def _criterion_line(c: AcceptanceCriterion) -> str:
    how = f"{c.verification}:{c.check}" if c.check else str(c.verification)
    return f"  {c.id} [{c.severity} · {how}] {c.text}"


def _cmd_ask(args: argparse.Namespace) -> int:
    from ezra.artifact_creator.google_auth import GoogleAuthError
    from ezra.artifact_creator.hub import HubError
    store = core.open_store()
    try:
        try:
            images = [_load_image(p) for p in (args.image or [])]
        except (OSError, ValueError) as e:
            print(f"Couldn't attach that image: {e}", file=sys.stderr)
            return EXIT_ERROR
        project = None
        if args.project:
            try:
                project = projects.resolve(args.project)
            except projects.ProjectError as e:
                print(str(e), file=sys.stderr)
                return EXIT_ERROR
        handled = core.handle(store, core.open_gateway(store), " ".join(args.request),
                              images=images, project=project)
    except MissingCredentials as e:
        print(str(e), file=sys.stderr)
        return EXIT_ERROR
    except BudgetHold as hold:
        print(f"HOLD: {hold.approval.summary}", file=sys.stderr)
        print(f"Nothing was sent to the model. Approval id: {hold.approval.approval_id}",
              file=sys.stderr)
        return EXIT_HOLD
    except ModelRefusal as e:
        print(f"Claude declined this request ({e.invocation.failure_reason}).", file=sys.stderr)
        return EXIT_ERROR
    except GatewayError as e:
        print(f"Model call failed: {e.invocation.failure_reason}", file=sys.stderr)
        return EXIT_ERROR
    except IntakeError as e:
        print(f"Intake failed: {e}", file=sys.stderr)
        return EXIT_ERROR
    except (core.RunError, HubError, GoogleAuthError) as e:
        print(str(e), file=sys.stderr)
        return EXIT_ERROR
    except anthropic.AnthropicError as e:
        print(f"Couldn't reach Claude: {e}", file=sys.stderr)
        return EXIT_ERROR
    finally:
        store.close()

    result = handled.intake
    code = EXIT_OK
    if result.route in (Route.DIRECT, Route.MEMORY):
        print(result.answer)
        for row in result.remembered:
            print(f"  saved {row['memory_id']}: {row['text']}")
        for mid in result.forgotten:
            print(f"  forgot {mid}")
    elif result.route is Route.UNSUPPORTED:
        print(f"Ezra can't do this yet: {result.unsupported_reason}")
    elif result.route is Route.CODE:
        env = result.envelope
        print(f"Created task {env.task_id} for Code Joe: {result.task_title}")
        print(f"Goal: {env.description}")
        print("Acceptance criteria:")
        for c in env.acceptance_criteria:
            print(_criterion_line(c))
        for rule in env.constraints:
            print(f"  constraint: {rule}")
        print(f"Run it with: ezra run {env.task_id}    See it: ezra task {env.task_id}")
    else:
        for i, s in enumerate(handled.steps, 1):
            label = f"Step {i} ({s.route})" if result.route is Route.CHAIN else "Artifact Creator"
            print(f"{label}: {s.status}" + (f" · task {s.task_id}" if s.task_id else ""))
            print(f"  {s.summary}")
        if handled.stopped_reason:
            print(f"Stopped: {handled.stopped_reason}")
        statuses = {s.status for s in handled.steps}
        code = (EXIT_HOLD if "held" in statuses else
                EXIT_OK if statuses == {"done"} and not handled.stopped_reason else EXIT_ERROR)
    print(f"[{result.route}] " + _footer(result.invocations), file=sys.stderr)
    return code


IMAGE_SUFFIXES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
                  ".webp": "image/webp", ".gif": "image/gif"}


def _load_image(path: str) -> Image:
    p = Path(path).expanduser()
    media_type = IMAGE_SUFFIXES.get(p.suffix.lower())
    if media_type is None:
        raise ValueError(f"{p.name}: use a PNG, JPEG, WebP or GIF file")
    data = p.read_bytes()
    if len(data) > MAX_IMAGE_BYTES:
        raise ValueError(f"{p.name} is over 5 MB")
    return Image(media_type=media_type, data=data)


def _cmd_project(args: argparse.Namespace) -> int:
    try:
        if args.action == "new":
            p = projects.new_project(args.name, args.about)
            print(f"Made project {p.name} at {p.path}")
            print(f'Give Code Joe a task in it: ezra ask --project {p.name} "..."')
            return EXIT_OK
    except (projects.ProjectError, OSError) as e:
        print(f"Couldn't make that project: {e}", file=sys.stderr)
        return EXIT_ERROR
    found = projects.list_projects()
    if not found:
        print(f"No projects yet in {projects.PROJECTS_DIR}. Start one: ezra project new <name>")
    for p in found:
        print(f"{p.name:24} {p.description}")
    return EXIT_OK


def _cmd_facts(args: argparse.Namespace) -> int:
    store = core.open_store()
    try:
        if args.action == "add":
            row = memory.remember(store, " ".join(args.text), "cli")
            print(f"Saved {row['memory_id']}: {row['text']}")
        elif args.action == "edit":
            row = memory.edit(store, args.memory_id, " ".join(args.text), "cli")
            print(f"Updated {row['memory_id']} (v{row['version']}): {row['text']}")
        elif args.action == "forget":
            if not memory.forget(store, args.memory_id, "cli"):
                print(f"No memory '{args.memory_id}'.", file=sys.stderr)
                return EXIT_ERROR
            print(f"Forgot {args.memory_id}. It stays in the history.")
        else:
            rows = memory.list_facts(store)
            if not rows:
                print('Ezra remembers nothing yet. Try: ezra ask "remember that ..."')
            for r in rows:
                print(f"{r['memory_id']}  {r['created_at'][:10]}  [{r['source']}]  {r['text']}")
    except memory.MemoryError_ as e:
        print(str(e), file=sys.stderr)
        return EXIT_ERROR
    finally:
        store.close()
    return EXIT_OK


def _cmd_task(args: argparse.Namespace) -> int:
    store = core.open_store()
    try:
        view = core.get_task(store, args.task_id)
    finally:
        store.close()
    if view is None:
        print(f"No task '{args.task_id}'.", file=sys.stderr)
        return EXIT_ERROR
    env = view.envelope
    print(f"{env.task_id}  [{view.status}]  for {env.target_department}")
    print(f"Goal: {env.description}")
    print(f"Project: {env.project_ref}")
    print("Acceptance criteria:")
    for c in env.acceptance_criteria:
        print(_criterion_line(c))
    for rule in env.constraints:
        print(f"  constraint: {rule}")
    print(f"Spend so far: ${view.spend_usd:.6f} of ${env.budget.task_limit_usd:.2f}")
    for i, rev in enumerate(view.reviews, 1):
        print(f"Review {i}: {rev.verdict} (rule {rev.matched_rule}, {rev.tier})"
              + (f" - {rev.summary[:150]}" if rev.summary else ""))
    print("Events: " + ", ".join(e["kind"] for e in view.events))
    return EXIT_OK


_STEP_LABELS = {"setup": "worktree ready", "plan": "plan ready (Opus)",
                "builder": "Builder finished", "tester": "Tester finished",
                "checks": "tests and lint ran", "adjudicate": "Code Joe judged the failure",
                "package": "work committed on its branch",
                "review": "Guardian reviewed it", "revise": "Guardian sent it back (REVISE)",
                "deliver": "PASS: ready for you", "escalate": "ESCALATE: needs you",
                "finish": "stopped"}


def _step(node: str) -> None:
    print(f"  · {_STEP_LABELS.get(node, node)}", file=sys.stderr, flush=True)


def _print_outcome(out: core.RunOutcome) -> int:
    if out.outcome == "held":
        for h in out.holds:
            print(f"HOLD ({h['node']}): {h['summary']}")
            print(f"  Approve: ezra approve {h['approval_id']}    "
                  f"Reject: ezra reject {h['approval_id']}")
        print(f"Spent so far: ${out.spend_usd:.4f}. The task is paused and saved.")
        return EXIT_HOLD
    if out.outcome == "stopped":
        print(f"Code Joe stopped: {'; '.join(out.stopped) or 'unknown reason'}")
        print(f"Spent: ${out.spend_usd:.4f}")
        return EXIT_ERROR
    r, rev = out.result, out.review
    pytest_run = next((c for c in r.command_runs if c.command == "pytest"), None)
    passed = sum(c.outcome == "passed" for c in pytest_run.cases) if pytest_run else 0
    total = len(pytest_run.cases) if pytest_run else 0
    revised = " after one REVISE" if out.reviews > 1 else ""
    print(f"Guardian verdict: {rev.verdict}{revised} (rule {rev.matched_rule}, {rev.tier}).")
    print(f"Branch {r.branch}: {len(r.changed_files)} files. Tests {passed}/{total} passed. "
          f"Cost ${out.spend_usd:.4f}.")
    for c in rev.criteria_results:
        print(f"  {c.criterion_id}: {c.status}" + (f"  ({c.evidence[:90]})" if c.evidence
                                                   else ""))
    for f in rev.findings:
        print(f"  finding [{f.severity}] {f.code}: {f.message[:120]}")
    if rev.summary:
        print(f"Guardian: {rev.summary[:300]}")
    _print_learning(out.learning)
    if out.outcome == "passed":
        print(f"Nothing was merged. Merging {r.branch} is your call.")
        return EXIT_OK
    print("Escalated to you: Ezra won't try again on its own.")
    return EXIT_ERROR


def _print_learning(learn) -> None:
    if learn is None:
        return
    parts = []
    if learn.added:
        parts.append(f"{len(learn.added)} new lesson(s) ({', '.join(learn.added)})")
    if learn.merged:
        parts.append(f"{len(learn.merged)} reinforced")
    if learn.retired:
        parts.append(f"{len(learn.retired)} retired")
    if learn.rejected:
        parts.append(f"{len(learn.rejected)} rejected by the checks")
    if learn.rated:
        parts.append(f"{len(learn.rated)} rated")
    summary = "; ".join(parts) or "nothing new"
    cost = f" (${learn.cost_usd:.4f})" if learn.reflected else ""
    print(f"Learned: {summary}{cost}." + (f" {learn.skipped}." if learn.skipped else ""))
    if learn.added:
        print("  New lessons are live now. See them with: ezra lessons; undo one with: "
              "ezra lessons retire <id>")


def _run_guarded(fn, task_id: str | None = None) -> int:
    store = core.open_store()
    try:
        return _print_outcome(fn(store, core.open_gateway(store)))
    except KeyboardInterrupt:
        print("\nInterrupted. Nothing is lost: finished steps are saved."
              + (f" Continue with: ezra run {task_id} --resume" if task_id else ""),
              file=sys.stderr)
        return EXIT_ERROR
    except core.RunError as e:
        print(str(e), file=sys.stderr)
        return EXIT_ERROR
    except MissingCredentials as e:
        print(str(e), file=sys.stderr)
        return EXIT_ERROR
    finally:
        store.close()


def _cmd_run(args: argparse.Namespace) -> int:
    if args.resume:
        if args.task_budget is not None:
            print("--task-budget can't be changed on --resume.", file=sys.stderr)
            return EXIT_ERROR
        print(f"Resuming {args.task_id} from its last saved step…", file=sys.stderr)
        return _run_guarded(lambda store, gw: core.resume_task(
            store, gw, args.task_id, on_step=_step), args.task_id)
    print(f"Code Joe is working on {args.task_id}…", file=sys.stderr)
    return _run_guarded(lambda store, gw: core.run_task(
        store, gw, args.task_id, task_budget_usd=args.task_budget, on_step=_step,
        memory=args.memory), args.task_id)


def _print_job(out) -> int:
    print(f"Job {out.job_id}: {out.status} · spent ${out.spent_usd:.4f}")
    for st in out.plan.steps:
        dep = f" (after {', '.join(st.depends_on)})" if st.depends_on else ""
        print(f"  [{st.status:7}] {st.step_id} · {st.department} · ${st.budget_usd:.2f}{dep}: "
              f"{st.brief[:110]}")
        if st.result and st.status != "done":
            print("      " + st.result.strip().replace("\n", "\n      ")[:1200])
    if out.pending_approval:
        print(f"Waiting for your yes: {out.pending_approval}  (ezra approvals)")
    if out.status == "held":
        print(f"Continue with: ezra job --resume {out.job_id}")
    return EXIT_OK if out.status in ("done", "planned") else EXIT_ERROR


def _cmd_job(args: argparse.Namespace) -> int:
    store = core.open_store()
    try:
        gw = core.open_gateway(store)
        if args.resume:
            print(f"Resuming {args.resume}…", file=sys.stderr)
            return _print_job(core.resume_saved_job(store, gw, args.resume))
        if not args.goal:
            print("Give a goal, or --resume JOB_ID.", file=sys.stderr)
            return EXIT_ERROR
        return _print_job(core.run_job(store, gw, args.goal, args.budget,
                                       plan_only=args.plan_only))
    except KeyboardInterrupt:
        print("\nInterrupted. Finished steps are saved; use: ezra job --resume JOB_ID",
              file=sys.stderr)
        return EXIT_ERROR
    except (core.RunError, PlanError, MissingCredentials) as e:
        print(str(e), file=sys.stderr)
        return EXIT_ERROR
    finally:
        store.close()


def _cmd_review(args: argparse.Namespace) -> int:
    print(f"Guardian is reviewing {args.task_id}…", file=sys.stderr)
    return _run_guarded(lambda store, gw: core.review_task(
        store, gw, args.task_id, on_step=_step), args.task_id)


def _cmd_abandon(args: argparse.Namespace) -> int:
    store = core.open_store()
    try:
        before = core.abandon_task(store, args.task_id, args.reason or "")
    except core.RunError as e:
        print(str(e), file=sys.stderr)
        return EXIT_ERROR
    finally:
        store.close()
    print(f"Task {args.task_id} was {before}; it's now failed. Its branch "
          f"ezra/{args.task_id} and worktree were kept.")
    return EXIT_OK


def _print_artifact(out) -> int:
    print(out.summary or "(no summary)")
    for r in out.receipts:
        print(f"  changed: {r['server']}.{r['tool']}")
    for b in out.blocked:
        print(f"  blocked by Guardian: {b}")
    for a in out.pending:
        print(f"  waiting for you: {a.summary}\n    yes: ezra approve {a.approval_id}"
              f"   no: ezra reject {a.approval_id}")
    if out.review:
        print(f"Guardian: {out.review.verdict} (rule {out.review.matched_rule}) · "
              f"task {out.task_id} is {out.status}", file=sys.stderr)
    if out.invocations:
        print(_footer(out.invocations), file=sys.stderr)
    return EXIT_HOLD if out.pending else (EXIT_OK if str(out.status) == "done" else EXIT_ERROR)


def _cmd_act(args: argparse.Namespace) -> int:
    from ezra.artifact_creator.google_auth import GoogleAuthError
    from ezra.artifact_creator.hub import HubError
    from ezra.privacy import PrivacyConfigError
    store = core.open_store()
    try:
        return _print_artifact(core.act(store, core.open_gateway(store), " ".join(args.request)))
    except (core.RunError, MissingCredentials, HubError, GoogleAuthError,
            PrivacyConfigError) as e:
        print(str(e), file=sys.stderr)
        return EXIT_ERROR
    finally:
        store.close()


def _answer(args: argparse.Namespace, approved: bool) -> int | None:
    """Action approvals (Artifact Creator) are answered here; others return None."""
    from ezra.artifact_creator.agent import APPROVAL_KIND
    store = core.open_store()
    try:
        rec = store.get_approval(args.approval_id)
        if rec is None or rec.kind != APPROVAL_KIND:
            return None
        try:
            return _print_artifact(core.answer_action_approval(store, rec, approved))
        except (core.RunError, ValueError) as e:
            print(str(e), file=sys.stderr)
            return EXIT_ERROR
    finally:
        store.close()


def _cmd_google(args: argparse.Namespace) -> int:
    from ezra.artifact_creator.google_auth import GoogleAuth, GoogleAuthError, scopes_for
    from ezra.artifact_creator.policy import load_mcp_config
    auth = GoogleAuth()
    try:
        if args.action == "connect":
            if args.client_file:
                auth.save_client(args.client_file)
            servers = [n for n, s in load_mcp_config().servers.items()
                       if n == "google" or (s.auth == "google" and s.enabled)]
            print("Opening your browser to sign in to Google…", file=sys.stderr)
            auth.connect(scopes_for(servers))
            print("Connected. Ezra can now use your Google Drive, Docs, Sheets and Calendar.")
            print('Try: ezra ask "what is on my calendar tomorrow?"')
        elif args.action == "disconnect":
            auth.disconnect()
            print("Disconnected (the saved Google token was deleted). Google is off.")
        else:
            for line in auth.status_lines():
                print(line)
    except GoogleAuthError as e:
        print(str(e), file=sys.stderr)
        return EXIT_ERROR
    return EXIT_OK


def _cmd_approve(args: argparse.Namespace) -> int:
    handled = _answer(args, True)
    if handled is not None:
        return handled
    return _run_guarded(lambda store, gw: core.answer_hold(
        store, gw, args.approval_id, True, extend_usd=args.extend, on_step=_step))


def _cmd_reject(args: argparse.Namespace) -> int:
    handled = _answer(args, False)
    if handled is not None:
        return handled
    return _run_guarded(lambda store, gw: core.answer_hold(
        store, gw, args.approval_id, False, on_step=_step))


def _cmd_trace(args: argparse.Namespace) -> int:
    store = core.open_store()
    try:
        tr = core.get_trace(store, args.task_id)
        if tr is not None and args.text:
            text = store.get_text(args.text)
    finally:
        store.close()
    if tr is None:
        print(f"No task '{args.task_id}'.", file=sys.stderr)
        return EXIT_ERROR
    if args.text:
        if text is None:
            print(f"No stored text '{args.text}'.", file=sys.stderr)
            return EXIT_ERROR
        print(text)
        return EXIT_OK
    env = tr.envelope
    print(f"Trace {env.task_id}  [{tr.status}]  {env.description[:100]}")
    print(f"{'time':8}  {'step':10}  what happened")
    t0 = tr.rows[0].at if tr.rows else None
    for row in tr.rows:
        rel = f"+{(row.at - t0).total_seconds():6.1f}s" if t0 else ""
        print(f"{rel:8}  {row.step:10}  {row.detail}")
        if args.verbose and row.invocation is not None:
            inv = row.invocation
            print(f"{'':20}prompt {inv.prompt_version or '(not recorded)'}")
            for c in inv.context:
                print(f"{'':20}  context {c.label}: {c.chars} chars  (--text {c.sha[:12]})")
            if inv.response_hash:
                print(f"{'':20}  reply: ezra trace {env.task_id} --text "
                      f"{inv.response_hash[:12]}")
    print()
    print(f"{'operation':20} {'calls':>5} {'in':>8} {'out':>7} {'cache r':>8} "
          f"{'cache w':>8} {'cost':>9} {'time':>7}")
    for t in tr.totals:
        print(f"{t.operation:20} {t.calls:5} {t.input_tokens:8} {t.output_tokens:7} "
              f"{t.cache_read_tokens:8} {t.cache_creation_tokens:8} ${t.cost_usd:8.4f} "
              f"{t.latency_ms / 1000:6.1f}s")
    tot = lambda f: sum(getattr(t, f) for t in tr.totals)  # noqa: E731
    print(f"{'total':20} {tr.calls:5} {tot('input_tokens'):8} {tot('output_tokens'):7} "
          f"{tot('cache_read_tokens'):8} {tot('cache_creation_tokens'):8} "
          f"${tot('cost_usd'):8.4f} {tot('latency_ms') / 1000:6.1f}s")
    if tr.unpriced_calls:
        print(f"({tr.unpriced_calls} call(s) had no known price and are counted at their "
              "worst case.)")
    for i, rev in enumerate(tr.reviews, 1):
        print(f"Review {i}: {rev.verdict} (rule {rev.matched_rule}, {rev.tier})")
    for a in tr.approvals:
        print(f"Approval {a.approval_id}: {a.kind}, {a.status}")
    verdict = tr.verdict or "no Guardian verdict yet"
    print(f"Outcome: {tr.status}, {verdict}. Cost for this task: ${tr.spend_usd:.4f} "
          f"over {tr.calls} model calls.")
    return EXIT_OK


def _cmd_approvals(_: argparse.Namespace) -> int:
    store = core.open_store()
    try:
        pending = core.pending_approvals(store)
    finally:
        store.close()
    if not pending:
        print("No pending approvals.")
    for a in pending:
        print(f"{a.approval_id}  level {a.level}  {a.kind}  {a.created_at:%Y-%m-%d %H:%M}Z")
        print(f"    {a.summary}")
    return EXIT_OK


def _print_score(s) -> None:
    print(f"{s.kind} (benchmarks v{s.benchmark_version}): "
          + ("PASS" if s.passed else "FAIL") + ("" if s.clean or not s.passed else
                                                 " with warnings"))
    for g in s.gates:
        print(f"  gate     {g}")
    for w in s.warnings:
        print(f"  warning  {w}")
    if s.metrics:
        print("  " + " · ".join(f"{k} {v}" for k, v in s.metrics.items()))


def _cmd_bench(args: argparse.Namespace) -> int:
    if args.kind == "references":
        results = core.check_references()
        for ex, s, ok in results:
            want = "best: passes cleanly" if ex.expected_to_pass else "weak: gets caught"
            print(f"{'ok  ' if ok else 'FAIL'}  {ex.id:34} {want} "
                  f"({len(s.gates)} gates, {len(s.warnings)} warnings)")
        return EXIT_OK if all(ok for *_, ok in results) else EXIT_ERROR
    if not args.path:
        print("give a file to score, or - for stdin", file=sys.stderr)
        return EXIT_ERROR
    try:
        text = sys.stdin.read() if args.path == "-" else open(args.path, encoding="utf-8").read()
    except OSError as e:
        print(str(e), file=sys.stderr)
        return EXIT_ERROR
    s = core.benchmark(args.kind, text)
    _print_score(s)
    return EXIT_OK if s.passed else EXIT_ERROR


def _cmd_learn(args: argparse.Namespace) -> int:
    store = core.open_store()
    try:
        learn = core.learn(store, core.open_gateway(store), args.task_id)
    except MissingCredentials as e:
        print(str(e), file=sys.stderr)
        return EXIT_ERROR
    finally:
        store.close()
    if learn.skipped and not (learn.reflected or learn.rated):
        print(f"Nothing learned: {learn.skipped}.")
        return EXIT_OK
    _print_learning(learn)
    return EXIT_OK


def _lesson_line(lsn) -> str:
    scope = lsn.project or "any project"
    return (f"{lsn.lesson_id}  [{lsn.status} · {lsn.source} · {lsn.kind}]  {lsn.operation} · "
            f"{scope} · +{lsn.helpful}/-{lsn.harmful} · used {lsn.uses} · "
            f"seen in {len(lsn.evidence)} task(s) · v{lsn.version}\n"
            f"    When {lsn.trigger.rstrip('.')}: {lsn.text}")


def _cmd_lessons(args: argparse.Namespace) -> int:
    store = core.open_store()
    try:
        if args.action == "show":
            found = core.lesson_history(store, args.lesson_id)
            if found is None:
                print(f"No lesson '{args.lesson_id}'.", file=sys.stderr)
                return EXIT_ERROR
            lesson, history = found
            print(_lesson_line(lesson))
            print("Evidence: " + ", ".join(lesson.evidence))
            for h in history:
                print(f"  v{h['version']}  {h['created_at'][:19]}Z  {h['action']}"
                      + (f"  ({h['task_id']})" if h["task_id"] else "")
                      + (f"  {h['reason'][:120]}" if h["reason"] else ""))
            return EXIT_OK
        if args.action == "retire":
            try:
                lesson = core.retire_lesson(store, args.lesson_id)
            except core.RunError as e:
                print(str(e), file=sys.stderr)
                return EXIT_ERROR
            print(f"Retired {lesson.lesson_id}. It stays in the history but won't be used.")
            return EXIT_OK
        lessons = core.list_lessons(store, include_retired=args.all)
    finally:
        store.close()
    if not lessons:
        print("No lessons yet. Run a task with --memory lessons to start learning.")
    for lsn in lessons:
        print(_lesson_line(lsn))
    return EXIT_OK


def _cmd_experiment(args: argparse.Namespace) -> int:
    import tempfile
    from pathlib import Path

    from ezra import experiment as ex
    tasks = ex.load_tasks()
    if args.action == "validate":
        bad = 0
        with tempfile.TemporaryDirectory() as tmp:
            for t in tasks:
                check = ex.validate_task(t, Path(tmp))
                bad += not check.ok
                print(f"{'ok  ' if check.ok else 'FAIL'} {t.id} [{t.split} · {t.category}]"
                      + ("" if check.ok else f": {'; '.join(check.problems)}"))
        print(f"{len(tasks) - bad}/{len(tasks)} tasks are fair.")
        return EXIT_OK if not bad else EXIT_ERROR
    if args.action == "report":
        rows = ex.load_rows()
        if not rows:
            print("No results yet.")
            return EXIT_OK
        for arm, s in ex.summarize(rows).items():
            cps = (f"${s['cost_per_success_usd']:.4f}" if s["cost_per_success_usd"] is not None
                   else "n/a")
            print(f"{arm:15} held-out n={s['n']} runs={s['runs']}  hidden success "
                  f"{s['success_rate']:.0%}  Guardian PASS {s['guardian_pass_rate']:.0%}  "
                  f"mean cost ${s['mean_cost_usd']:.4f}  cost/success {cps}")
        for arm in ("lessons", "budget_matched"):
            d = ex.paired_difference(rows, arm)
            if d:
                print(f"{arm} - control: {d['diff']:+.1%} (95% CI {d['ci_low']:+.1%} to "
                      f"{d['ci_high']:+.1%}, {d['pairs']} paired tasks)")
        return EXIT_OK
    arms = args.arms.split(",") if getattr(args, "arms", None) else list(ex.ARMS)
    unknown = [a for a in arms if a not in ex.ARMS]
    if unknown:
        print(f"Unknown arm(s): {', '.join(unknown)}. Arms: {', '.join(ex.ARMS)}",
              file=sys.stderr)
        return EXIT_ERROR
    est = ex.estimate(tasks, arms, args.runs)
    print(f"{len(tasks)} tasks x {len(arms)} arm(s) x {args.runs} run(s) = {est.task_runs} "
          f"task runs + {est.reflections} reflections: about ${est.low_usd:.2f}-"
          f"${est.high_usd:.2f}.")
    if args.action == "estimate":
        return EXIT_OK
    if not args.confirm:
        print("Nothing was run. Live runs spend money: add --max-usd and --confirm once "
              "you've agreed to the cost.")
        return EXIT_HOLD
    try:
        for run in range(1, args.runs + 1):
            for arm in arms:
                print(f"Running {arm}, run {run}…", file=sys.stderr)
                ex.run_arm(arm, run, tasks, max_usd=args.max_usd, on_task=lambda r: print(
                    f"  {r.task}: {r.outcome}, hidden {'pass' if r.hidden_pass else 'FAIL'}, "
                    f"${r.cost_usd:.4f}", file=sys.stderr))
    except (core.RunError, MissingCredentials) as e:
        print(str(e), file=sys.stderr)
        return EXIT_ERROR
    print("Done. See the results with: ezra experiment report")
    return EXIT_OK


def _cmd_ui(args: argparse.Namespace) -> int:
    from ezra.api import UI_DIST, serve
    if not UI_DIST.is_dir():
        print("The UI isn't built yet: run `npm install && npm run build` in ui/. "
              "The API still runs.", file=sys.stderr)
    print(f"Ezra UI on http://127.0.0.1:{args.port} (this Mac only). Ctrl-C to stop.",
          file=sys.stderr)
    serve(args.port)
    return EXIT_OK


def _cmd_intake_ab(args: argparse.Namespace) -> int:
    import tempfile
    from pathlib import Path

    from ezra import experiment as ex
    from ezra.benchmarks import intake_ab as ab
    if args.action == "report":
        summary = ab.summarize(ab.load_rows())
        if not summary:
            print("No results yet.")
            return EXIT_OK
        for arm, s in summary.items():
            crit = (f"criteria {s['mean_criteria']:.1f} ({s['mean_model_criteria']:.1f} "
                    f"besides free checks), warnings {s['mean_warnings']:.1f}"
                    if s["code_routes"] else "no code routes")
            print(f"{arm:8} calls={s['calls']} runs={s['runs']} errors={s['errors']}  "
                  f"repairs {s['repair_rate']:.0%}  {crit}  output tokens "
                  f"{s['mean_output_tokens']:.0f}  ${s['mean_cost_usd']:.4f}/call  "
                  f"total ${s['total_cost_usd']:.4f}")
        return EXIT_OK
    requests = [(t.id, t.description) for t in ex.load_tasks()]
    arms = list(ab.ARMS)
    calls, usd = ab.estimate(len(requests), arms, args.runs)
    print(f"{len(requests)} requests x {len(arms)} arms x {args.runs} run(s) = {calls} intake "
          f"calls: about ${usd:.2f} (no coding tasks run).")
    if args.action == "estimate":
        return EXIT_OK
    if not args.confirm:
        print("Nothing was run. Live runs spend money: add --max-usd and --confirm once "
              "you've agreed to the cost.")
        return EXIT_HOLD
    spent = 0.0
    try:
        with tempfile.TemporaryDirectory() as tmp:
            project = ex.make_project(ex.EXPERIMENT_DIR / "fixture", Path(tmp) / "fixture")
            for run in range(1, args.runs + 1):
                for arm in arms:
                    print(f"Running {arm}, run {run}…", file=sys.stderr)
                    rows = ab.run_arm(arm, run, requests, project, args.max_usd - spent,
                                      on_row=lambda r: print(
                                          f"  {r.task}: {r.route}, {r.criteria} criteria, "
                                          f"{r.repairs} repair(s), ${r.cost_usd:.4f}"
                                          + (f", ERROR {r.error}" if r.error else ""),
                                          file=sys.stderr))
                    spent += sum(r.cost_usd for r in rows)
    except (core.RunError, MissingCredentials) as e:
        print(str(e), file=sys.stderr)
        return EXIT_ERROR
    print(f"Done, spent ${spent:.4f}. See the results with: ezra intake-ab report")
    return EXIT_OK


def _day(d) -> str:
    return f"{d:%a} {d.day} {d:%b}"  # "Tue 1 Dec"


def _hours(item) -> str:
    return f"{item.start:%H:%M}" + (f"–{item.end:%H:%M}" if item.end else "")


def _when(item) -> str:
    if item.date is None:
        return "anytime"
    out = _day(item.date)
    if item.start is not None:
        out += f" · {_hours(item)}"
    return out


def _plan_line(item) -> str:
    box = "[x]" if item.done else "[ ]"
    note = f"  ({item.note})" if item.note else ""
    return f"{box} {item.id}  {item.kind:<8} {item.title} · {_when(item)}{note}"


def _clash_line(c: planner.Clash, about=None) -> str:
    a, b = c.first, c.second
    if about is not None:
        other = b if a.id == about.id else a
        head = f"Clash: overlaps {other.title} ({_when(other)})"
    else:
        head = (f"Clash on {_day(c.date)}: {a.title} ({_hours(a)}) and "
                f"{b.title} ({_hours(b)})")
    out = f"{head}, {c.start:%H:%M}–{c.end:%H:%M}"
    titles = [x.title for x in (a, b) if x.id in c.assumed_end]
    if titles:
        out += (f" [no end time for {' and '.join(titles)}; assumed "
                f"{planner.DEFAULT_EVENT_MINUTES} min]")
    return out


def _cmd_notes(args: argparse.Namespace) -> int:
    store = core.open_store()
    try:
        if args.action == "import":
            from ezra.notes_import import read_folder
            folder = Path(args.folder).expanduser()
            if not folder.is_dir():
                print(f"No folder at {folder}", file=sys.stderr)
                return EXIT_ERROR
            found = read_folder(folder)
            added, skipped = store.import_notes([(n.text, n.saved_at) for n in found])
            print(f"Found {len(found)} note(s): added {added}, skipped {skipped} already there. "
                  "Nothing in the folder was changed.")
            return EXIT_OK
        notes = store.notes(args.limit)
        if not notes:
            print("No notes yet.")
        for n in notes:
            when = n.created_at.astimezone().strftime("%Y-%m-%d %H:%M")
            first = n.text.strip().splitlines()[0][:80]
            print(f"{when}  {n.title + ': ' if n.title else ''}{first}  [{n.source}]")
        return EXIT_OK
    finally:
        store.close()


def _cmd_plan(args: argparse.Namespace) -> int:
    store = core.open_store()
    try:
        if args.action == "add":
            text = " ".join(args.text)
            try:
                item, clashes = planner.add_from_text(store, text, today=planner.local_today())
            except (planner.PlanParseError, ValueError) as e:
                print(f"Couldn't add that: {e}", file=sys.stderr)
                return EXIT_ERROR
            print(f"Saved {item.kind} {item.id}: {item.title} · {_when(item)}")
            for c in clashes:
                print(_clash_line(c, about=item))
            return EXIT_OK
        if args.action == "clashes":
            found = planner.upcoming_clashes(store, args.days, today=planner.local_today())
            if not found:
                print("No clashes.")
            for c in found:
                print(_clash_line(c))
            return EXIT_OK
        if args.action in ("done", "rm"):
            try:
                if args.action == "done":
                    item = store.update_plan_item(args.item_id, done=True)
                    print(f"Done: {item.title}")
                else:
                    item = store.delete_plan_item(args.item_id)
                    print(f"Removed: {item.title}")
            except KeyError:
                print(f"No plan item '{args.item_id}'.", file=sys.stderr)
                return EXIT_ERROR
            return EXIT_OK
        items = planner.upcoming(store, args.days, today=planner.local_today())
        clashes = planner.find_clashes(items)
    finally:
        store.close()
    if not items:
        print(f"Nothing planned for the next {args.days} days. Add something with: "
              'ezra plan add "gym tomorrow 6pm"')
    clashing = {x.id for c in clashes for x in (c.first, c.second)}
    for item in items:
        print(_plan_line(item) + ("  ⚠ clash" if item.id in clashing else ""))
    return EXIT_OK


def _cmd_access(args: argparse.Namespace) -> int:
    from ezra.artifact_creator.access import AccessError, Mode
    access = core.open_files().access
    try:
        if args.action == "add":
            g = access.add(args.path, Mode.READ if args.read_only else Mode.WRITE)
            print(f"Allowed {g.path} ({g.mode}, {'folder' if g.is_dir else 'file'})")
        elif args.action == "remove":
            removed = access.remove(args.path)
            print("Removed." if removed else "That path wasn't on the list.")
        else:
            grants = access.grants()
            if not grants:
                print("Nothing allowed yet. Add a folder with: ezra access add <path>")
            for g in grants:
                print(f"{g.mode:5}  {'folder' if g.is_dir else 'file  '}  {g.path}")
    except AccessError as e:
        print(str(e), file=sys.stderr)
        return EXIT_ERROR
    return EXIT_OK


def _cmd_files(args: argparse.Namespace) -> int:
    from ezra.artifact_creator.files import FileOpError
    files = core.open_files()
    if args.action == "undo":
        try:
            r = files.undo(args.backup_id)
        except FileOpError as e:
            print(str(e), file=sys.stderr)
            return EXIT_ERROR
        print(f"Restored {r.path} (the current version was backed up as {r.backup_id})")
        return EXIT_OK
    backups = files.backups()[: args.limit]
    if not backups:
        print("No backups yet.")
    for b in backups:
        print(f"{b['backup_id']}  {b['at']}  {b['path']}")
    return EXIT_OK


def _cmd_memory(args: argparse.Namespace) -> int:
    from ezra.learner.memory import Category, MemoryError
    store = core.open_store()
    try:
        mem = core.open_memory(store)
        a = args.action
        if a == "add":
            f = mem.add(" ".join(args.text), Category(args.category), pinned=args.pin)
            print(f"Remembered ({f.fact_id}): {f.text}")
        elif a == "edit":
            f = mem.update(args.fact_id, " ".join(args.text), reason="you edited it")
            print(f"Updated ({f.fact_id}, v{f.version}): {f.text}")
        elif a == "forget":
            mem.retire(args.fact_id, "you asked Ezra to forget it")
            print("Forgotten. (Kept in the history: ezra memory history " + args.fact_id + ")")
        elif a == "pin":
            f = mem.update(args.fact_id, reason="you pinned it", pinned=not args.unpin)
            print(("Unpinned: " if args.unpin else "Pinned: ") + f.text)
        elif a == "history":
            for h in mem.history(args.fact_id):
                print(f"v{h['version']} {h['action']:9} {h['created_at'][:16]}  {h['text']}"
                      f"  ({h['reason']})")
        elif a == "learn":
            gw = core.open_gateway(store)
            from ezra.learner.profile import learn_pending
            out = learn_pending(mem, gw.call, force=True)
            if out.skipped:
                print(out.skipped)
            print(f"Looked at {out.observed} new item(s): {len(out.applied)} change(s) applied, "
                  f"{len(out.rejected)} rejected by Guardian, {len(out.dropped)} dropped.")
            for r in out.rejected:
                print(f"  Guardian said no: {r}")
            if out.invocations:
                print(_footer(out.invocations), file=sys.stderr)
        elif a == "import":
            from pathlib import Path

            from ezra.learner.profile import import_clicker_profile, import_notes
            n_facts = n_notes = 0
            if args.clicker_profile:
                n_facts = len(import_clicker_profile(mem, Path(args.clicker_profile)
                                                     .expanduser().read_text()))
            for folder in args.notes or []:
                files = sorted(Path(folder).expanduser().rglob("*.md")) + \
                    sorted(Path(folder).expanduser().rglob("*.txt"))
                n_notes += import_notes(mem, [(str(f), f.read_text(errors="ignore"))
                                              for f in files])
            print(f"Imported {n_facts} fact(s) and {n_notes} note(s). Learner reads the notes "
                  "in its next batches (or now: ezra memory learn).")
        else:
            facts = mem.facts()
            if not facts:
                print("Ezra doesn't remember anything about you yet.")
            for f in facts:
                print(f"{f.fact_id}  {f.category:10} {f.origin:8} {'📌 ' if f.pinned else ''}"
                      f"{f.text}")
            print(f"Readable copy: {mem.render()}  ·  {mem.pending_count()} new item(s) "
                  "waiting to be learned", file=sys.stderr)
    except MemoryError as e:
        print(str(e), file=sys.stderr)
        return EXIT_ERROR
    except MissingCredentials as e:
        print(str(e), file=sys.stderr)
        return EXIT_ERROR
    finally:
        store.close()
    return EXIT_OK


def _cmd_usage(args: argparse.Namespace) -> int:
    store = core.open_store()
    try:
        rep = core.usage(store, args.days)
    finally:
        store.close()
    if not rep.by_family:
        print(f"No model calls in the last {args.days} day(s).")
        return EXIT_OK
    print(f"Ezra's model usage, last {args.days} day(s) (Ezra's own calls only):")
    for r in rep.by_family:
        print(f"  {r.name:8} {rep.share(r):5.0%} of tokens · {r.total_tokens:>10,} tokens · "
              f"{r.calls:>4} calls · ${r.cost_usd:.4f}")
    print("Top operations:")
    for r in rep.by_operation[:5]:
        print(f"  {r.name:24} {r.total_tokens:>10,} tokens · ${r.cost_usd:.4f}")
    t = rep.total
    print(f"Total: {t.total_tokens:,} tokens · ${t.cost_usd:.4f}")
    return EXIT_OK


def _cmd_summary(args: argparse.Namespace) -> int:
    from datetime import date
    store = core.open_store()
    try:
        day = date.fromisoformat(args.date) if args.date else None
        out = core.summarize_day(store, core.open_gateway(store), day)
    except (MissingCredentials, ValueError) as e:
        print(str(e), file=sys.stderr)
        return EXIT_ERROR
    finally:
        store.close()
    print(out.text)
    print(("Checked by Guardian" if out.checked else "Plain facts (not a written summary)")
          + f" · saved to {out.path}", file=sys.stderr)
    return EXIT_OK


def _cmd_schedule(args: argparse.Namespace) -> int:
    from ezra.autonomy.schedules import ScheduleError, Scheduler
    store = core.open_store()
    try:
        sch = Scheduler(store)
        a = args.action
        if a == "add":
            s = sch.add(args.when, " ".join(args.job))
            print(f"Scheduled {s.schedule_id}: {s.job!r} {s.spec} (next: {s.next_run[:16]})")
            print("Make sure the scheduler runs: ezra schedule install", file=sys.stderr)
        elif a == "remove":
            sch.remove(args.schedule_id)
            print("Removed.")
        elif a in ("pause", "resume"):
            s = sch.set_enabled(args.schedule_id, a == "resume")
            print(f"{s.schedule_id} is {'on' if s.enabled else 'paused'}.")
        elif a == "runs":
            for r in sch.runs(args.schedule_id):
                print(f"{r['started_at'][:16]}  {'ok  ' if r['ok'] else 'FAIL'}  {r['result']}")
        elif a == "tick":
            gw = None
            def run(job: str) -> str:
                nonlocal gw
                gw = gw or core.open_gateway(store)
                return core.run_scheduled_job(store, gw, job)
            for s, ok, result in sch.tick(run):
                print(f"{s.schedule_id} {'ok' if ok else 'FAILED'}: {result[:300]}")
                if not s.enabled:
                    print(f"{s.schedule_id} paused after repeated failures. "
                          f"Resume with: ezra schedule resume {s.schedule_id}")
        elif a == "install":
            import shutil
            from pathlib import Path

            from ezra.autonomy.schedules import LAUNCHD_LABEL, launchd_plist
            from ezra.config import DATA_DIR, PROJECT_ROOT
            ezra_bin = shutil.which("ezra") or str(PROJECT_ROOT / ".venv" / "bin" / "ezra")
            plist = Path.home() / "Library" / "LaunchAgents" / f"{LAUNCHD_LABEL}.plist"
            plist.parent.mkdir(parents=True, exist_ok=True)
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            plist.write_text(launchd_plist(ezra_bin, str(PROJECT_ROOT), str(DATA_DIR)))
            print(f"Wrote {plist}. Turn it on with:\n  launchctl bootstrap gui/$(id -u) {plist}"
                  f"\nTurn it off with:\n  launchctl bootout gui/$(id -u) {plist}")
        else:
            items = sch.all()
            if not items:
                print('No schedules. Add one: ezra schedule add "daily 08:00" summary')
            for s in items:
                state = "on    " if s.enabled else "paused"
                print(f"{s.schedule_id}  {state}  {s.spec:18}  next {s.next_run[:16]}  {s.job}")
    except ScheduleError as e:
        print(str(e), file=sys.stderr)
        return EXIT_ERROR
    finally:
        store.close()
    return EXIT_OK


def _cmd_serve(args: argparse.Namespace) -> int:  # pragma: no cover - long-running server
    from ezra.autonomy.api import build_routes, load_or_create_token, make_server
    token = load_or_create_token()
    server = make_server(args.port, token, build_routes(core.open_store, core.open_gateway))
    print(f"Ezra's API is on http://127.0.0.1:{args.port} (token in .ezra/api_token). "
          "Ctrl-C stops it.", file=sys.stderr)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return EXIT_OK


def _cmd_mcp(args: argparse.Namespace) -> int:  # pragma: no cover - long-running server
    if args.server == "google":
        from ezra.artifact_creator.google_server import serve_stdio
    elif args.server == "video":
        from ezra.artifact_creator.video_server import serve_stdio
    else:
        from ezra.artifact_creator.files_server import serve_stdio
    serve_stdio()
    return EXIT_OK


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ezra", description="Ezra, your AI agent.")
    sub = parser.add_subparsers(dest="command", required=True)
    p_ask = sub.add_parser("ask", help="Ask Ezra a question or give it a coding task")
    p_ask.add_argument("request", nargs="+")
    p_ask.add_argument("--image", action="append", metavar="PATH",
                       help="Attach an image (PNG, JPEG, WebP or GIF); repeat for more")
    p_ask.add_argument("--project", metavar="NAME",
                       help="Code Joe works in ~/Ezra/projects/NAME instead of the playground")
    p_ask.set_defaults(func=_cmd_ask)
    p_prj = sub.add_parser("project", help="Ezra's own projects in ~/Ezra/projects")
    p_prj.set_defaults(func=_cmd_project, action="list")
    prj_sub = p_prj.add_subparsers(dest="action")
    prj_sub.add_parser("list", help="Your projects (default)")
    p_pnew = prj_sub.add_parser("new", help="Start a project: a folder with its own git repo")
    p_pnew.add_argument("name")
    p_pnew.add_argument("--about", default="", help="One line for the README")
    p_fct = sub.add_parser("facts", help="Facts you asked Ezra to remember (\"remember ...\")")
    p_fct.set_defaults(func=_cmd_facts, action="list")
    fct_sub = p_fct.add_subparsers(dest="action")
    fct_sub.add_parser("list", help="List remembered facts (default)")
    p_fadd = fct_sub.add_parser("add", help="Remember a fact")
    p_fadd.add_argument("text", nargs="+")
    p_fedit = fct_sub.add_parser("edit", help="Change a fact")
    p_fedit.add_argument("memory_id")
    p_fedit.add_argument("text", nargs="+")
    p_fforget = fct_sub.add_parser("forget", help="Forget a fact (kept in history)")
    p_fforget.add_argument("memory_id")
    p_task = sub.add_parser("task", help="Show a saved task")
    p_task.add_argument("task_id")
    p_task.set_defaults(func=_cmd_task)
    p_tr = sub.add_parser("trace", help="Show every step, model call and cost of a task")
    p_tr.add_argument("task_id")
    p_tr.add_argument("-v", "--verbose", action="store_true",
                      help="Also show prompt versions and injected context per call")
    p_tr.add_argument("--text", metavar="SHA", default=None,
                      help="Print one stored prompt, context or reply by its hash")
    p_tr.set_defaults(func=_cmd_trace)
    p_ui = sub.add_parser("ui", help="Open Ezra's local web UI")
    p_ui.add_argument("--port", type=int, default=8765)
    p_ui.set_defaults(func=_cmd_ui)
    p_apr = sub.add_parser("approvals", help="List decisions waiting for you")
    p_apr.set_defaults(func=_cmd_approvals)
    p_run = sub.add_parser("run", help="Have Code Joe work on a created task")
    p_run.add_argument("task_id")
    p_run.add_argument("--task-budget", type=float, default=None,
                       help="Lower the task's budget cap for this run (USD)")
    p_run.add_argument("--resume", action="store_true",
                       help="Continue a task that was cut off (crash or Ctrl-C)")
    p_run.add_argument("--memory", choices=["off", "lessons", "frozen"], default=None,
                       help="lessons: use and learn; frozen: use without learning "
                            "(default: config/learning.yaml)")
    p_run.set_defaults(func=_cmd_run)
    p_job = sub.add_parser("job", help="Run a long goal as a plan of checkpointed steps")
    p_job.add_argument("goal", nargs="?", help="What you want done")
    p_job.add_argument("--budget", type=float, default=2.0,
                       help="Most the whole job may spend, USD (default 2). Each step is still "
                            "capped by the per-task limit; going over $2 per task or $8 per "
                            "day needs your approval (D-009).")
    p_job.add_argument("--plan-only", action="store_true",
                       help="Make and save the plan, show it, run nothing")
    p_job.add_argument("--resume", metavar="JOB_ID", help="Continue a job that stopped")
    p_job.set_defaults(func=_cmd_job)
    p_rv = sub.add_parser("review", help="Give Guardian review to a task that never got one")
    p_rv.add_argument("task_id")
    p_rv.set_defaults(func=_cmd_review)
    p_ab = sub.add_parser("abandon", help="Close a stuck task as failed (keeps its branch)")
    p_ab.add_argument("task_id")
    p_ab.add_argument("--reason", default=None)
    p_ab.set_defaults(func=_cmd_abandon)
    p_ok = sub.add_parser("approve", help="Approve a HOLD and resume the task")
    p_ok.add_argument("approval_id")
    p_ok.add_argument("--extend", type=float, default=None,
                      help="How much to raise the cap (USD). Default: just enough")
    p_ok.set_defaults(func=_cmd_approve)
    p_no = sub.add_parser("reject", help="Reject a HOLD and stop the task")
    p_no.add_argument("approval_id")
    p_no.set_defaults(func=_cmd_reject)
    p_b = sub.add_parser("bench", help="Score an output against the reference benchmarks")
    p_b.add_argument("kind", choices=["criteria", "standard", "answer", "review", "eval",
                                      "references"],
                     help="what the file is; 'references' self-checks docs/reference-outputs")
    p_b.add_argument("path", nargs="?", help="file to score, or - for stdin")
    p_b.set_defaults(func=_cmd_bench)
    p_learn = sub.add_parser("learn", help="Learn lessons from a finished task")
    p_learn.add_argument("task_id")
    p_learn.set_defaults(func=_cmd_learn)
    p_les = sub.add_parser("lessons", help="List, inspect or retire learned lessons")
    p_les.set_defaults(func=_cmd_lessons, action="list")
    les_sub = p_les.add_subparsers(dest="action")
    p_list = les_sub.add_parser("list", help="List lessons (default)")
    p_list.add_argument("--all", action="store_true", help="Include retired lessons")
    p_show = les_sub.add_parser("show", help="A lesson and its version history")
    p_show.add_argument("lesson_id")
    p_ret = les_sub.add_parser("retire", help="Stop using a lesson (kept in history)")
    p_ret.add_argument("lesson_id")
    p_les.add_argument("--all", action="store_true", help="Include retired lessons")
    p_ex = sub.add_parser("experiment", help="The progressive learning experiment")
    ex_sub = p_ex.add_subparsers(dest="action", required=True)
    ex_sub.add_parser("validate", help="Check every task is fair (no model calls)")
    ex_sub.add_parser("report", help="Summarize the results so far")
    for name, text in (("estimate", "Estimate the cost of a run (no model calls)"),
                       ("run", "Run arms live (spends money; needs --confirm)")):
        p = ex_sub.add_parser(name, help=text)
        p.add_argument("--arms", default=None, help="Comma-separated: control,lessons,"
                       "budget_matched (default: all)")
        p.add_argument("--runs", type=int, default=3, help="Runs per arm (default 3)")
        if name == "run":
            p.add_argument("--max-usd", type=float, required=True,
                           help="Hard cap on spend for this whole command")
            p.add_argument("--confirm", action="store_true",
                           help="You've seen the estimate and agree to spend up to --max-usd")
    p_ex.set_defaults(func=_cmd_experiment)
    p_ab = sub.add_parser("intake-ab", help="Intake with vs without the best criteria example")
    ab_sub = p_ab.add_subparsers(dest="action", required=True)
    ab_sub.add_parser("report", help="Summarize the results so far")
    for name, text in (("estimate", "Estimate the cost (no model calls)"),
                       ("run", "Run both arms live (spends money; needs --confirm)")):
        p = ab_sub.add_parser(name, help=text)
        p.add_argument("--runs", type=int, default=3, help="Runs per arm (default 3)")
        if name == "run":
            p.add_argument("--max-usd", type=float, required=True,
                           help="Hard cap on spend for this whole command")
            p.add_argument("--confirm", action="store_true",
                           help="You've seen the estimate and agree to spend up to --max-usd")
    p_ab.set_defaults(func=_cmd_intake_ab)
    p_plan = sub.add_parser("plan", help="Your tasks, reminders and events (Planner)")
    p_plan.set_defaults(func=_cmd_plan, action="list", days=7)
    plan_sub = p_plan.add_subparsers(dest="action")
    p_padd = plan_sub.add_parser("add", help='Add from a phrase: "dentist Tuesday at 4pm"')
    p_padd.add_argument("text", nargs="+")
    p_plist = plan_sub.add_parser("list", help="What's coming up (default)")
    p_plist.add_argument("--days", type=int, default=7, help="How many days ahead (default 7)")
    p_pcl = plan_sub.add_parser("clashes", help="Events whose times overlap")
    p_pcl.add_argument("--days", type=int, default=None, help="Only the next N days")
    p_pdone = plan_sub.add_parser("done", help="Mark an item done")
    p_pdone.add_argument("item_id")
    p_prm = plan_sub.add_parser("rm", help="Delete an item")
    p_prm.add_argument("item_id")


    p_notes = sub.add_parser("notes",
                             help="Your notes (one notebook for the notch and Studio)")
    p_notes.set_defaults(func=_cmd_notes, action="list", limit=20)
    notes_sub = p_notes.add_subparsers(dest="action")
    p_nlist = notes_sub.add_parser("list", help="Newest notes (default)")
    p_nlist.add_argument("--limit", type=int, default=20)
    p_nimp = notes_sub.add_parser("import", help="Copy the notch app's old daily note files in "
                                  "(skips ones already there; changes nothing in the folder)")
    p_nimp.add_argument("folder", help='e.g. "~/Documents/Ezra Notes"')

    p_acc = sub.add_parser("access", help="Choose which files and folders Ezra may use")
    acc_sub = p_acc.add_subparsers(dest="action")
    acc_sub.add_parser("list", help="Show the access list (default)")
    p_add = acc_sub.add_parser("add", help="Allow a file or folder")
    p_add.add_argument("path")
    p_add.add_argument("--read-only", action="store_true", help="Ezra may read but not change it")
    p_rm = acc_sub.add_parser("remove", help="Take a file or folder off the list")
    p_rm.add_argument("path")
    p_acc.set_defaults(func=_cmd_access, action="list")

    p_fl = sub.add_parser("files", help="Backups of files Ezra changed, and undo")
    fl_sub = p_fl.add_subparsers(dest="action")
    p_bk = fl_sub.add_parser("backups", help="Recent backups (default)")
    p_bk.add_argument("--limit", type=int, default=20)
    p_un = fl_sub.add_parser("undo", help="Put a file back as it was before a change")
    p_un.add_argument("backup_id")
    p_fl.set_defaults(func=_cmd_files, action="backups", limit=20)

    p_act = sub.add_parser("act", help="Have Artifact Creator work on your files, Docs, "
                                       "Sheets or Calendar")
    p_act.add_argument("request", nargs="+")
    p_act.set_defaults(func=_cmd_act)

    p_g = sub.add_parser("google", help="Connect Ezra to your Google account")
    g_sub = p_g.add_subparsers(dest="action")
    g_sub.add_parser("status", help="Are you connected? (default)")
    p_gc = g_sub.add_parser("connect", help="Sign in to Google in your browser")
    p_gc.add_argument("--client-file", help="The OAuth client JSON you downloaded from Google")
    g_sub.add_parser("disconnect", help="Forget the saved Google sign-in")
    p_g.set_defaults(func=_cmd_google, action="status")

    p_mem = sub.add_parser("memory", help="What Ezra remembers about you (Learner)")
    mem_sub = p_mem.add_subparsers(dest="action")
    mem_sub.add_parser("list", help="Everything Ezra remembers (default)")
    p_ma = mem_sub.add_parser("add", help="Tell Ezra something to remember")
    p_ma.add_argument("text", nargs="+")
    p_ma.add_argument("--category", default="fact",
                      choices=["preference", "project", "tool", "routine", "person", "goal",
                               "fact"])
    p_ma.add_argument("--pin", action="store_true", help="Always include it in context")
    p_me = mem_sub.add_parser("edit", help="Change a memory")
    p_me.add_argument("fact_id")
    p_me.add_argument("text", nargs="+")
    p_mf = mem_sub.add_parser("forget", help="Forget a memory (history is kept)")
    p_mf.add_argument("fact_id")
    p_mp = mem_sub.add_parser("pin", help="Always include a memory in context")
    p_mp.add_argument("fact_id")
    p_mp.add_argument("--unpin", action="store_true")
    p_mh = mem_sub.add_parser("history", help="Every version of a memory")
    p_mh.add_argument("fact_id")
    mem_sub.add_parser("learn", help="Learn from new messages and reads now")
    p_mi = mem_sub.add_parser("import", help="One-time import (e.g. from Clicker)")
    p_mi.add_argument("--clicker-profile", help="Clicker's profile.md (one fact per bullet)")
    p_mi.add_argument("--notes", action="append", help="A folder of notes (.md/.txt)")
    p_mem.set_defaults(func=_cmd_memory, action="list")

    p_use = sub.add_parser("usage", help="Which models use the most tokens and money")
    p_use.add_argument("--days", type=int, default=7)
    p_use.set_defaults(func=_cmd_usage)

    p_sum = sub.add_parser("summary", help="Today's summary (written by Learner, "
                                           "checked by Guardian)")
    p_sum.add_argument("--date", help="YYYY-MM-DD (default: today)")
    p_sum.set_defaults(func=_cmd_summary)

    p_sch = sub.add_parser("schedule", help="Workflows Ezra runs on its own, on a schedule")
    sch_sub = p_sch.add_subparsers(dest="action")
    sch_sub.add_parser("list", help="Your schedules (default)")
    p_sa = sch_sub.add_parser("add", help='e.g. ezra schedule add "daily 08:00" summary')
    p_sa.add_argument("when", help='"daily 08:00", "weekdays 18:30", "weekly mon 09:00", '
                                   '"every 2 hours"')
    p_sa.add_argument("job", nargs="+", help="summary, learn, or a request")
    for name in ("remove", "pause", "resume", "runs"):
        p = sch_sub.add_parser(name)
        p.add_argument("schedule_id")
    sch_sub.add_parser("tick", help="Run what's due now (launchd calls this)")
    sch_sub.add_parser("install", help="Set up the launchd job that runs due schedules")
    p_sch.set_defaults(func=_cmd_schedule, action="list")

    p_srv = sub.add_parser("serve", help="Run Ezra's local API for Clicker (127.0.0.1)")
    p_srv.add_argument("--port", type=int, default=8766)
    p_srv.set_defaults(func=_cmd_serve)

    p_mcp = sub.add_parser("mcp", help="Run one of Ezra's MCP servers (for MCP clients)")
    p_mcp.add_argument("server", choices=["files", "google", "video"])
    p_mcp.set_defaults(func=_cmd_mcp)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    from ezra.privacy import PrivacyConfigError
    try:
        return args.func(args)
    except PrivacyConfigError as e:  # a settings mistake: say which, no traceback
        print(f"Privacy settings: {e}", file=sys.stderr)
        return EXIT_ERROR


if __name__ == "__main__":
    raise SystemExit(main())
