"""Schedule clashes: two timed items (events or reminders) on the same day whose times overlap.

Times are half-open intervals, [start, end): an event ending at 17:00 and one starting at
17:00 are back to back, not a clash. An event with no end time is treated as lasting
DEFAULT_EVENT_MINUTES for this check only; the stored item keeps end = None. A reminder with a
time ("remind me dentist Tuesday 4pm") counts like an event: anything with a set time can clash.
Tasks, untimed items and done items never do.
"""

from __future__ import annotations

import datetime as dt
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass

from ezra.contracts import PlanItem, PlanKind

DEFAULT_EVENT_MINUTES = 60
_LAST_MINUTE = 24 * 60 - 1  # 23:59; events don't run past midnight yet


@dataclass(frozen=True)
class Clash:
    first: PlanItem  # the one that starts first
    second: PlanItem
    date: dt.date
    start: dt.time  # the overlap window
    end: dt.time
    assumed_end: tuple[str, ...] = ()  # ids of items whose end was assumed

    def as_json(self) -> dict:
        return {"first": self.first.model_dump(mode="json"),
                "second": self.second.model_dump(mode="json"),
                "date": self.date.isoformat(), "start": self.start.isoformat(),
                "end": self.end.isoformat(), "assumed_end": list(self.assumed_end)}


def _minutes(t: dt.time) -> int:
    return t.hour * 60 + t.minute


def _time(m: int) -> dt.time:
    return dt.time(m // 60, m % 60)


def span(item: PlanItem, default_minutes: int = DEFAULT_EVENT_MINUTES) -> tuple[int, int] | None:
    """The minutes of the day a timed item takes up, or None for a task or an item with no date
    or start."""
    if item.kind is PlanKind.TASK or item.date is None or item.start is None:
        return None
    start = _minutes(item.start)
    end = _minutes(item.end) if item.end else min(start + default_minutes, _LAST_MINUTE)
    return (start, end) if end > start else None


def find_clashes(items: Iterable[PlanItem], default_minutes: int = DEFAULT_EVENT_MINUTES,
                 include_done: bool = False) -> list[Clash]:
    """Every overlapping pair of events, by date then overlap start. Done items are skipped
    unless include_done; tasks and untimed items never clash."""
    by_day: dict[dt.date, list[tuple[int, int, PlanItem]]] = defaultdict(list)
    for item in items:
        if item.done and not include_done:
            continue
        s = span(item, default_minutes)
        if s is not None:
            by_day[item.date].append((*s, item))
    out: list[Clash] = []
    for day in sorted(by_day):
        events = sorted(by_day[day], key=lambda e: (e[0], e[1], e[2].id))
        for i, (s1, e1, a) in enumerate(events):
            for s2, e2, b in events[i + 1:]:
                if s2 >= e1:
                    break  # sorted by start: nothing later overlaps a either
                lo, hi = max(s1, s2), min(e1, e2)
                if lo < hi:
                    assumed = tuple(x.id for x in (a, b) if x.end is None)
                    out.append(Clash(a, b, day, _time(lo), _time(hi), assumed))
    return sorted(out, key=lambda c: (c.date, c.start, c.first.id, c.second.id))


def clashes_with(item: PlanItem, others: Iterable[PlanItem],
                 default_minutes: int = DEFAULT_EVENT_MINUTES) -> list[Clash]:
    """The clashes that involve `item`."""
    pool = [o for o in others if o.id != item.id] + [item]
    return [c for c in find_clashes(pool, default_minutes)
            if item.id in (c.first.id, c.second.id)]
