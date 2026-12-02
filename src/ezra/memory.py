"""Facts the user asks Ezra to keep ("remember that ..."), stored in Learner's memory.

There is one memory of the user: Learner's (ezra.learner.memory, decision D-020). This
module is the small front door the intake "memory" route, `ezra facts` and the Studio
Memory page use. It keeps their simple shape (a row with memory_id, text, version, ...),
but every fact lives in Learner's tables, next to what Learner learns on its own.

- remember / edit / forget: change a fact. Saved only when the user asks, or by hand.
- facts_block: the system text intake gets: every usable fact with its id (so "forget"
  can name it), in a stable order so the cached prefix stays identical between requests.
- Facts saved before the merge (the 29 Nov "memories" table) move into Learner once, the
  first time this module touches a store. The old rows are marked forgotten with the reason
  "moved to Learner"; their history stays.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ezra.learner.memory import Category, Fact, FactStatus, Memory, MemoryError, Origin
from ezra.store import Store

MAX_BLOCK_CHARS = 2000
MAX_FACT_CHARS = 400  # Learner's limit per fact
SOURCES = ("ezra", "ui", "cli", "clicker")
_ACTIONS = {"add": "saved", "update": "edited", "retire": "forgotten"}


class MemoryError_(ValueError):
    """A memory change that can't be made, with a reason a person can read."""


@dataclass
class FactsBlock:
    text: str
    ids: list[str]
    left_out: int


def _clean(text: str) -> str:
    text = " ".join(text.split())
    if not text:
        raise MemoryError_("A memory can't be empty.")
    if len(text) > MAX_FACT_CHARS:
        raise MemoryError_(f"Keep a memory under {MAX_FACT_CHARS} characters.")
    return text


def _source(reason: str) -> str:
    # Learner keeps a free-text reason per change; this module writes "... (source)".
    if reason.endswith(")") and "(" in reason:
        src = reason[reason.rfind("(") + 1:-1]
        if src in SOURCES:
            return src
    return "learner"


def _row(mem: Memory, f: Fact) -> dict[str, Any]:
    hist = mem.history(f.fact_id)
    return {"memory_id": f.fact_id, "text": f.text,
            "source": _source(hist[0]["reason"]) if hist else "learner",
            "category": str(f.category), "origin": str(f.origin), "pinned": f.pinned,
            "active": int(f.status is FactStatus.ACTIVE), "version": f.version,
            "created_at": f.created_at.isoformat(), "updated_at": f.updated_at.isoformat(),
            "last_used_at": None}


def _memory(store: Store) -> Memory:
    mem = Memory(store)
    _move_legacy(store, mem)
    return mem


def _move_legacy(store: Store, mem: Memory) -> None:
    """Move facts from the 29 Nov `memories` table into Learner, once per fact."""
    try:
        rows = store.list_memories()
    except Exception:  # noqa: BLE001 - a store without the old table has nothing to move
        return
    known = {f.text.casefold() for f in mem.facts()}
    for r in rows:
        if r["text"].casefold() not in known:
            mem.add(r["text"][:MAX_FACT_CHARS], Category.FACT, Origin.SAID,
                    reason=f"moved from the 29 Nov facts, {r['memory_id']} ({r['source']})")
            known.add(r["text"].casefold())
        store.forget_memory(r["memory_id"], "moved to Learner")


def remember(store: Store, text: str, source: str = "ezra",
             task_id: str | None = None) -> dict[str, Any]:
    text = _clean(text)
    mem = _memory(store)
    for f in mem.facts():
        if f.text.casefold() == text.casefold():
            return _row(mem, f)  # already known: don't keep duplicates
    try:
        f = mem.add(text, Category.FACT, Origin.SAID,
                    reason=f"you asked Ezra to keep it ({source})")
    except MemoryError as e:
        raise MemoryError_(str(e)) from e
    store.log_event(task_id, "memory_saved", memory_id=f.fact_id, source=source)
    return _row(mem, f)


def edit(store: Store, memory_id: str, text: str, source: str = "ui",
         task_id: str | None = None) -> dict[str, Any]:
    text = _clean(text)
    mem = _memory(store)
    try:
        f = mem.update(memory_id, text, reason=f"you edited it ({source})")
    except MemoryError as e:
        raise MemoryError_(f"No memory {memory_id}." if "No active" in str(e) else str(e)) from e
    store.log_event(task_id, "memory_edited", memory_id=memory_id, source=source)
    return _row(mem, f)


def forget(store: Store, memory_id: str, source: str = "ezra",
           task_id: str | None = None) -> bool:
    mem = _memory(store)
    try:
        mem.retire(memory_id, f"you asked Ezra to forget it ({source})")
    except MemoryError:
        return False
    store.log_event(task_id, "memory_forgotten", memory_id=memory_id, source=source)
    return True


def list_facts(store: Store, include_forgotten: bool = False) -> list[dict[str, Any]]:
    mem = _memory(store)
    facts = sorted(mem.facts(include_retired=include_forgotten), key=lambda f: f.created_at)
    return [_row(mem, f) for f in facts]


def history(store: Store, memory_id: str) -> list[dict[str, Any]]:
    return [{"version": h["version"], "action": _ACTIONS.get(h["action"], h["action"]),
             "text": h["text"], "source": _source(h["reason"]), "reason": h["reason"],
             "created_at": h["created_at"]}
            for h in _memory(store).history(memory_id)]


def facts_block(store: Store) -> FactsBlock | None:
    """The system text intake gets, or None when Ezra remembers nothing yet.
    Pinned facts and facts you stated go first, then the most recently changed."""
    mem = _memory(store)
    facts = mem.usable()
    if not facts:
        return None
    facts.sort(key=lambda f: (f.pinned, f.origin is not Origin.INFERRED, f.updated_at),
               reverse=True)
    head = ("## What Ezra remembers about the user\n\n"
            "From Learner's memory. Use these when they help. Each has an id for the "
            "\"forget\" list.\n")
    lines, ids, size = [], [], len(head)
    for f in facts:
        line = f"- [{f.fact_id}] {f.text}" + (" (inferred)" if f.origin is Origin.INFERRED
                                              else "")
        if size + len(line) + 1 > MAX_BLOCK_CHARS:
            break
        lines.append(line)
        ids.append(f.fact_id)
        size += len(line) + 1
    lines.sort()  # stable order keeps the cached block identical between requests
    return FactsBlock(text=head + "\n".join(lines), ids=ids, left_out=len(facts) - len(ids))
