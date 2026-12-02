"""Ezra's memory of the user: facts, preferences and answers the user asked it to keep.

One memory, three drawers (docs: ezra-expansion plan, item 4):
- facts   (this module): about the user. Saved only when the user asks ("remember ..."),
                         or added and edited by hand on the Memory page.
- lessons (ezra.learner): about doing tasks well. Untouched here.
- history (the store):   every task, call and verdict. Already recorded.

Every intake call gets the active facts as a small block of system text, sent after the
static prompt and cached. The block is capped at MAX_BLOCK_CHARS (about 500 tokens); when
there are more facts than fit, the most recently used and saved ones go in first.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ezra.contracts import new_id
from ezra.store import Store

MAX_BLOCK_CHARS = 2000
MAX_FACT_CHARS = 500
SOURCES = ("ezra", "ui", "cli", "clicker")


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


def remember(store: Store, text: str, source: str = "ezra",
             task_id: str | None = None) -> dict[str, Any]:
    text = _clean(text)
    for row in store.list_memories():
        if row["text"].casefold() == text.casefold():
            return row  # already known: don't keep duplicates
    row = store.add_memory(new_id("mem"), text, source)
    store.log_event(task_id, "memory_saved", memory_id=row["memory_id"], source=source)
    return row


def edit(store: Store, memory_id: str, text: str, source: str = "ui",
         task_id: str | None = None) -> dict[str, Any]:
    row = store.update_memory(memory_id, _clean(text), source)
    if row is None:
        raise MemoryError_(f"No memory {memory_id}.")
    store.log_event(task_id, "memory_edited", memory_id=memory_id, source=source)
    return row


def forget(store: Store, memory_id: str, source: str = "ezra",
           task_id: str | None = None) -> bool:
    ok = store.forget_memory(memory_id, source)
    if ok:
        store.log_event(task_id, "memory_forgotten", memory_id=memory_id, source=source)
    return ok


def facts_block(store: Store) -> FactsBlock | None:
    """The system text intake gets, or None when Ezra remembers nothing yet."""
    rows = store.list_memories()
    if not rows:
        return None
    rows.sort(key=lambda r: (r["last_used_at"] or "", r["updated_at"]), reverse=True)
    head = ("## What Ezra remembers about the user\n\n"
            "Facts the user asked Ezra to keep. Use them when they help. Each has an id "
            "for the \"forget\" list.\n")
    lines, ids, size = [], [], len(head)
    for r in rows:
        line = f"- [{r['memory_id']}] {r['text']}"
        if size + len(line) + 1 > MAX_BLOCK_CHARS:
            break
        lines.append(line)
        ids.append(r["memory_id"])
        size += len(line) + 1
    lines.sort()  # stable order keeps the cached block identical between requests
    return FactsBlock(text=head + "\n".join(lines), ids=ids, left_out=len(rows) - len(ids))
