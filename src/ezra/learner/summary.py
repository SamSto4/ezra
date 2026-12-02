"""Learner's daily summary, checked by Guardian before you see it.

1. Plain code gathers the day's facts from the store: your messages, tasks and their
   verdicts, what's waiting for you, memory changes, and model usage. (No model call.)
2. One model call (learner.summarize) turns that into a short, readable summary.
3. Guardian (guardian.summary_check) checks every claim against the facts. If it finds a
   claim the facts don't support, you get the plain facts instead of the written summary,
   so a summary never tells you something that didn't happen.
Saved to .ezra/memory/summaries/YYYY-MM-DD.md.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, ValidationError

from ezra.code_joe.agents import _schema
from ezra.contracts import Department, ModelInvocation
from ezra.learner.memory import Memory
from ezra.learner.usage import usage_report
from ezra.store import Store, _ts

OPERATION = "learner.summarize"
CHECK_OPERATION = "guardian.summary_check"


class _Check(BaseModel):
    model_config = ConfigDict(extra="forbid")
    supported: bool
    unsupported_claims: list[str]


CHECK_SCHEMA = _schema(_Check)

SYSTEM = """\
You are Learner, writing the user's daily summary of their work with Ezra (their personal AI
agent). Use ONLY the facts given. Write in plain, friendly language, in Markdown:
- a one-line headline of the day,
- "Done": what got finished (task titles in your words),
- "Waiting for you": approvals and anything held or escalated, with the command to answer,
- "Learned about you": memory changes, marking inferred ones as guesses,
- "Models": which models used the most tokens and what it cost.
Skip a section with nothing in it. No more than 200 words. Don't add advice or invent
anything that isn't in the facts.
"""

CHECK_SYSTEM = """\
You are Guardian, Ezra's independent reviewer. Compare a daily summary with the facts it was
written from. supported = true only if every claim in the summary (tasks, statuses, numbers,
costs, memory changes) appears in the facts. List each claim that doesn't.
"""


@dataclass
class SummaryOutcome:
    day: date
    text: str
    checked: bool                 # Guardian approved the written version
    path: Path | None = None
    unsupported: list[str] = field(default_factory=list)
    invocations: list[ModelInvocation] = field(default_factory=list)


def _bounds(day: date) -> tuple[str, str]:
    """The user's local day, as UTC timestamps in the store's format."""
    start = datetime.combine(day, time.min).astimezone()
    return _ts(start), _ts(start + timedelta(days=1))


def day_facts(store: Store, memory: Memory, day: date) -> dict[str, Any]:
    start, end = _bounds(day)
    with store._lock:
        msgs = store.conn.execute(
            "SELECT text FROM observations WHERE kind='message' AND created_at >= ? "
            "AND created_at < ? ORDER BY created_at", (start, end)).fetchall()
        tasks = store.conn.execute(
            "SELECT task_id, target, status, description FROM tasks WHERE created_at >= ? "
            "AND created_at < ? ORDER BY created_at", (start, end)).fetchall()
        changes = store.conn.execute(
            "SELECT action, reason, record FROM memory_fact_history WHERE created_at >= ? AND "
            "created_at < ? ORDER BY id", (start, end)).fetchall()
    usage = usage_report(store, days=1, now=datetime.fromisoformat(end))
    return {
        "date": day.isoformat(),
        "messages": [m["text"][:300] for m in msgs][:30],
        "tasks": [{"id": t["task_id"], "department": t["target"], "status": t["status"],
                   "what": t["description"][:200]} for t in tasks],
        "waiting_for_you": [{"approval": a.approval_id, "what": a.summary}
                            for a in store.pending_approvals()],
        "memory_changes": [{"action": c["action"], "fact": json.loads(c["record"])["text"],
                            "origin": json.loads(c["record"])["origin"]} for c in changes],
        "models": [{"model": r.name, "calls": r.calls, "tokens": r.total_tokens,
                    "cost_usd": round(r.cost_usd, 4)} for r in usage.by_family],
    }


def plain_summary(facts: dict[str, Any]) -> str:
    lines = [f"# Ezra, {facts['date']}", ""]
    done = [t for t in facts["tasks"] if t["status"] == "done"]
    other = [t for t in facts["tasks"] if t["status"] != "done"]
    if done:
        lines += ["## Done"] + [f"- {t['what']}" for t in done] + [""]
    if other or facts["waiting_for_you"]:
        lines += ["## Waiting for you"]
        lines += [f"- {t['what']} ({t['status']})" for t in other]
        lines += [f"- {w['what']}: `ezra approve {w['approval']}`"
                  for w in facts["waiting_for_you"]]
        lines.append("")
    if facts["memory_changes"]:
        lines += ["## Learned about you"] + [
            f"- {c['action']}: {c['fact']}" + (" (a guess)" if c["origin"] == "inferred" else "")
            for c in facts["memory_changes"]] + [""]
    if facts["models"]:
        lines += ["## Models"] + [f"- {m['model']}: {m['tokens']:,} tokens, ${m['cost_usd']:.4f}"
                                  for m in facts["models"]] + [""]
    if len(lines) == 2:
        lines.append("Nothing happened today.")
    return "\n".join(lines)


def daily_summary(store: Store, memory: Memory, call: Callable[..., Any],
                  day: date | None = None) -> SummaryOutcome:
    day = day or datetime.now().astimezone().date()
    facts = day_facts(store, memory, day)
    facts_json = json.dumps(facts, ensure_ascii=False, indent=1)
    out = SummaryOutcome(day, plain_summary(facts), checked=False)
    has_anything = any(facts[k] for k in ("messages", "tasks", "waiting_for_you",
                                          "memory_changes", "models"))
    if has_anything:
        resp = call(operation=OPERATION, department=Department.LEARNER, system=SYSTEM,
                    messages=[{"role": "user", "content": f"## Facts\n{facts_json}"}],
                    max_tokens=1_500, context=[("facts", facts_json)])
        out.invocations.append(resp.invocation)
        written = resp.text.strip()
        if written and not resp.truncated:
            chk = call(operation=CHECK_OPERATION, department=Department.GUARDIAN,
                       system=CHECK_SYSTEM,
                       messages=[{"role": "user", "content":
                                  f"## Facts\n{facts_json}\n\n## Summary\n{written}"}],
                       max_tokens=1_000,
                       output_format={"type": "json_schema", "schema": CHECK_SCHEMA},
                       context=[("facts", facts_json), ("summary", written)])
            out.invocations.append(chk.invocation)
            try:
                verdict = _Check.model_validate_json(chk.text)
            except ValidationError:
                verdict = _Check(supported=False, unsupported_claims=["check unreadable"])
            if verdict.supported and not verdict.unsupported_claims:
                out.text, out.checked = written, True
            else:
                out.unsupported = verdict.unsupported_claims[:10]
    folder = memory.folder / "summaries"
    folder.mkdir(parents=True, exist_ok=True)
    out.path = folder / f"{day.isoformat()}.md"
    note = "" if out.checked or not has_anything else (
        "\n\n_Guardian couldn't confirm the written summary, so these are the plain facts._")
    out.path.write_text(out.text + note + "\n")
    store.log_event(None, "daily_summary", day=day.isoformat(), checked=out.checked,
                    unsupported=len(out.unsupported))
    return out
