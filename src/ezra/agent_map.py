"""The live map: which agents and tools a request is using, and what each has cost so far.

Built only from the events Ezra already records (model_call_started/finished, web_fetch,
tool_call, checks_started/checks_ran, memory_*, intake_image), so drawing the map never
calls a model and costs nothing. The UI refreshes it from the live events stream.

A node is "active" while something it started hasn't finished (a model call, a web fetch,
a test run), or for a few seconds after an instant action (a file read, a memory save).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from typing import Any

from ezra.store import Store

# Context window used for the centre ring (tokens). Both models Ezra routes to have at
# least this much; the ring is a guide to how full a call was, not a hard limit.
CONTEXT_WINDOW = 200_000
RECENT_SECONDS = 4.0


@dataclass
class Node:
    id: str
    kind: str  # "agent" or "tool"
    label: str
    does: str
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    active: bool = False
    last_at: str | None = None
    _open: int = field(default=0, repr=False)


AGENTS = (
    ("intake", "Intake", "Reads your request and decides what to do with it",
     ("ezra.intake",)),
    ("planner", "Planner", "Plans the change and settles test disputes",
     ("code_joe.plan", "code_joe.adjudicate")),
    ("builder", "Builder", "Writes the code", ("builder.implement",)),
    ("tester", "Tester", "Writes the acceptance tests", ("tester.write_tests",)),
    ("guardian", "Guardian", "Reviews the finished work", ("guardian.tier2",)),
    ("learner", "Learner", "Turns results into lessons", ("learner.reflect",)),
)
TOOLS = (
    ("web", "Web", "Reads the pages you link"),
    ("images", "Images", "Pictures you attached"),
    ("memory", "Memory", "What Ezra remembers about you"),
    ("files", "Files", "Reads and writes project files"),
    ("sandbox", "Sandbox", "Runs the tests and the linter offline"),
)
_BY_OP = {op: aid for aid, _, _, ops in AGENTS for op in ops}


def _age(at: str, now: datetime) -> float:
    try:
        return (now - datetime.fromisoformat(at)).total_seconds()
    except ValueError:
        return 1e9


def build_map(store: Store, task_id: str | None = None,
              now: datetime | None = None) -> dict[str, Any]:
    """The map for one task (or request). With no task_id, the most recent one."""
    if task_id is None:
        row = store.conn.execute("SELECT task_id FROM events WHERE task_id IS NOT NULL "
                                 "ORDER BY id DESC LIMIT 1").fetchone()
        task_id = row["task_id"] if row else None
    now = now or datetime.now(UTC)
    nodes = {aid: Node(aid, "agent", label, does) for aid, label, does, _ in AGENTS}
    nodes.update({tid: Node(tid, "tool", label, does) for tid, label, does in TOOLS})
    centre: dict[str, Any] = {"model": None, "context_tokens": 0,
                              "context_window": CONTEXT_WINDOW, "context_pct": 0.0}
    totals = {"calls": 0, "input_tokens": 0, "output_tokens": 0, "cost_usd": 0.0}
    events = store.events_for_task(task_id) if task_id else []

    def seen(node: Node, at: str, instant: bool = False) -> None:
        node.last_at = at
        if instant and _age(at, now) <= RECENT_SECONDS:
            node.active = True

    for ev in events:
        kind, at = ev["kind"], ev["at"]
        if kind in ("model_call_started", "model_call_finished"):
            node = nodes.get(_BY_OP.get(ev.get("operation", ""), ""))
            if node is None:
                continue
            if kind == "model_call_started":
                node._open += 1
                centre["model"] = ev.get("model")
                tokens = int(ev.get("counted_input_tokens") or 0)
                centre["context_tokens"] = tokens
                centre["context_pct"] = round(100 * tokens / CONTEXT_WINDOW, 1)
            else:
                node._open = max(0, node._open - 1)
                node.calls += 1
                node.input_tokens += int(ev.get("input_tokens") or 0) + \
                    int(ev.get("cache_read_tokens") or 0) + \
                    int(ev.get("cache_creation_tokens") or 0)
                node.output_tokens += int(ev.get("output_tokens") or 0)
                node.cost_usd += float(ev.get("cost_usd") or 0.0)
            seen(node, at)
        elif kind == "web_fetch_started":
            nodes["web"]._open += 1
            seen(nodes["web"], at)
        elif kind == "web_fetch":
            web = nodes["web"]
            web._open = max(0, web._open - 1)
            web.calls += 1
            web.input_tokens += int(ev.get("chars") or 0) // 4  # rough: 4 characters/token
            seen(web, at, instant=True)
        elif kind == "intake_image":
            nodes["images"].calls += 1
            seen(nodes["images"], at, instant=True)
        elif kind in ("memory_read", "memory_saved", "memory_edited", "memory_forgotten"):
            nodes["memory"].calls += 1
            seen(nodes["memory"], at, instant=True)
        elif kind == "tool_call":
            nodes["files"].calls += 1
            seen(nodes["files"], at, instant=True)
        elif kind == "checks_started":
            nodes["sandbox"]._open += 1
            seen(nodes["sandbox"], at)
        elif kind == "checks_ran":
            sb = nodes["sandbox"]
            sb._open = max(0, sb._open - 1)
            sb.calls += 1
            seen(sb, at)

    out = []
    for n in nodes.values():
        n.active = n.active or n._open > 0
        n.cost_usd = round(n.cost_usd, 6)
        if n.kind == "agent":
            totals["calls"] += n.calls
            totals["input_tokens"] += n.input_tokens
            totals["output_tokens"] += n.output_tokens
            totals["cost_usd"] += n.cost_usd
        d = asdict(n)
        d.pop("_open")
        out.append(d)
    totals["cost_usd"] = round(totals["cost_usd"], 6)
    return {"task_id": task_id, "title": store.task_title(task_id) if task_id else None,
            "centre": centre, "nodes": out, "totals": totals,
            "last_event_id": store.last_event_id()}
