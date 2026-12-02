"""Google Calendar in the Planner: read-only, never stored.

Your primary Google Calendar's events are shown next to your own plan items and count in
the clash check. Ezra never writes to the calendar from here, and nothing from it is saved:
each event becomes a PlanItem with source "google" and an id starting "gcal_", made fresh
on every read. Answers are cached for a minute, so the page refreshing doesn't call Google
again and again.

Times arrive with a UTC offset and are shown in your local time. An all-day event is a dated
item with no time, so it never clashes. An event that runs past midnight is cut at 23:59
on its first day (the Planner doesn't do overnight events yet).
"""

from __future__ import annotations

import datetime as dt
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from ezra.contracts import PlanItem, PlanKind, PlanSource

CACHE_SECONDS = 60
_LAST = dt.time(23, 59)


@dataclass
class CalendarView:
    connected: bool
    items: list[PlanItem] = field(default_factory=list)
    error: str = ""

    def as_json(self) -> dict[str, Any]:
        return {"connected": self.connected, "error": self.error, "count": len(self.items)}


def _local(value: str, tz: dt.tzinfo | None) -> dt.datetime:
    return dt.datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(tz)


def to_items(events: list[dict], start: dt.date, end: dt.date,
             tz: dt.tzinfo | None = None) -> list[PlanItem]:
    """Google events (as GoogleApi.list_events gives them) as Planner items between `start`
    and `end` (inclusive). `tz` is the local time zone (default: this computer's)."""
    out: list[PlanItem] = []
    for e in events:
        if e.get("status") == "cancelled":
            continue
        title = (e.get("summary") or "").strip() or "(no title)"
        s, f = e.get("start") or {}, e.get("end") or {}
        base = f"gcal_{e.get('id', '')}"
        if "date" in s:  # all day; Google's end date is exclusive
            first = dt.date.fromisoformat(s["date"])
            last = dt.date.fromisoformat(f.get("date", s["date"])) - dt.timedelta(days=1)
            day = max(first, start)
            while day <= min(max(last, first), end):
                out.append(PlanItem(id=f"{base}_{day.isoformat()}", kind=PlanKind.EVENT,
                                    title=title, date=day, source=PlanSource.GOOGLE))
                day += dt.timedelta(days=1)
            continue
        if "dateTime" not in s:
            continue
        a = _local(s["dateTime"], tz)
        b = _local(f["dateTime"], tz) if "dateTime" in f else None
        if not start <= a.date() <= end:
            continue
        begin = a.time().replace(second=0, microsecond=0)
        finish = None
        if b is not None:
            finish = b.time().replace(second=0, microsecond=0) if b.date() == a.date() else _LAST
            if finish <= begin:
                finish = None
        out.append(PlanItem(id=base, kind=PlanKind.EVENT, title=title, date=a.date(),
                            start=begin, end=finish, source=PlanSource.GOOGLE))
    return out


class Calendar:
    """Reads the calendar through a `list_events(time_min, time_max)` function (GoogleApi's),
    or shows nothing when `connected()` says you aren't signed in."""

    def __init__(self, connected: Callable[[], bool],
                 list_events: Callable[[str, str], list[dict]],
                 tz: dt.tzinfo | None = None, now: Callable[[], float] = time.monotonic):
        self._connected, self._list, self._tz, self._now = connected, list_events, tz, now
        self._cache: dict[tuple[dt.date, dt.date], tuple[float, CalendarView]] = {}
        self._lock = threading.Lock()

    def view(self, start: dt.date, end: dt.date) -> CalendarView:
        if not self._connected():
            return CalendarView(connected=False)
        key = (start, end)
        with self._lock:
            hit = self._cache.get(key)
            if hit and self._now() - hit[0] < CACHE_SECONDS:
                return hit[1]
        tz = self._tz or dt.datetime.now().astimezone().tzinfo
        lo = dt.datetime.combine(start, dt.time.min, tz).isoformat()
        hi = dt.datetime.combine(end + dt.timedelta(days=1), dt.time.min, tz).isoformat()
        try:
            got = CalendarView(True, to_items(self._list(lo, hi), start, end, tz))
        except Exception as e:  # noqa: BLE001 - the plan must still show if Google fails
            # Not cached, so the next refresh tries again.
            return CalendarView(True, error=f"Couldn't read Google Calendar: {e}"[:300])
        with self._lock:
            self._cache[key] = (self._now(), got)
        return got

    def forget(self) -> None:
        with self._lock:
            self._cache.clear()


def google_calendar() -> Calendar:
    """The real one: your primary calendar, through Ezra's Google sign-in."""
    from ezra.artifact_creator.google_auth import GoogleAuth
    from ezra.artifact_creator.google_server import GoogleApi

    auth = GoogleAuth()
    api: list[GoogleApi] = []

    def list_events(lo: str, hi: str) -> list[dict]:
        if not api:
            api.append(GoogleApi(auth.access_token))
        return api[0].list_events(lo, hi)

    return Calendar(auth.connected, list_events)
