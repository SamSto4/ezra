"""Planner: tasks, reminders and events in one local store, with clash checks (D-017).

The CLI, the local API (web app) and Clicker all go through these functions, so every
front sees the same items. Nothing here calls a model.
"""

from __future__ import annotations

import datetime as dt

from ezra.contracts import PlanItem, PlanKind, PlanSource
from ezra.planner.clashes import DEFAULT_EVENT_MINUTES, Clash, clashes_with, find_clashes
from ezra.planner.parser import PlanParseError, parse_plan
from ezra.store import Store

__all__ = ["DEFAULT_EVENT_MINUTES", "Clash", "PlanItem", "PlanKind", "PlanParseError",
           "PlanSource", "add", "add_from_text", "clashes_for", "find_clashes", "local_today",
           "parse_plan", "plan_order", "upcoming", "upcoming_clashes"]


def local_today() -> dt.date:
    """The user's local date. Tests replace this to pin "today"."""
    return dt.date.today()


def clashes_for(store: Store, item: PlanItem,
                extra: list[PlanItem] | None = None) -> list[Clash]:
    """Clashes between `item` and anything else saved on its day, plus `extra` items (Google
    Calendar events, which aren't stored)."""
    if item.date is None:
        return []
    others = store.plan_items(item.date, item.date, include_undated=False)
    others += [x for x in extra or [] if x.date == item.date]
    return clashes_with(item, others)


def add(store: Store, item: PlanItem, text: str | None = None) -> tuple[PlanItem, list[Clash]]:
    """Save `item` (clashes don't block it) and return the clashes it makes."""
    saved = store.add_plan_item(item, text=text)
    return saved, clashes_for(store, saved)


def add_from_text(store: Store, text: str, source: PlanSource = PlanSource.YOU,
                  today: dt.date | None = None) -> tuple[PlanItem, list[Clash]]:
    return add(store, parse_plan(text, today or local_today(), source), text=text)


def upcoming(store: Store, days: int = 7, today: dt.date | None = None,
             include_undated: bool = True) -> list[PlanItem]:
    """Dated items from today through the next `days - 1` days, then undated ones."""
    start = today or local_today()
    return store.plan_items(start, start + dt.timedelta(days=max(days, 1) - 1),
                            include_undated=include_undated)


def upcoming_clashes(store: Store, days: int | None = None, today: dt.date | None = None,
                     extra: list[PlanItem] | None = None) -> list[Clash]:
    """Clashes from today on (all future ones, or the next `days` days), counting `extra`
    items (Google Calendar events) too."""
    start = today or local_today()
    end = start + dt.timedelta(days=days - 1) if days else None
    more = [x for x in extra or [] if x.date and x.date >= start and (end is None or x.date <= end)]
    return find_clashes(store.plan_items(start, end, include_undated=False) + more)


def plan_order(item: PlanItem) -> tuple:
    """The Planner's order: dated first by day, untimed before timed, then by time."""
    return (item.date is None, item.date or dt.date.max, item.start is not None,
            item.start or dt.time.min, item.created_at)
