"""Turn a short phrase into a PlanItem, with fixed rules and no model call.

    "remind me I have the dentist on Tuesday at 4 pm"  -> event, Tuesday, 16:00, "the dentist"
    "gym tomorrow 6:30pm for 90 min"                    -> event, tomorrow, 18:30-20:00, "gym"
    "karate tuesday 4:30-6pm"                           -> event, Tuesday, 16:30-18:00
    "remind me to call mom tomorrow"                    -> reminder, tomorrow
    "buy protein powder"                                -> task, no date

The rules (also in docs/decisions.md D-017):
- Kind: "remind me to/about ..." is a reminder. Otherwise anything with a time is an event,
  and so is "remind me I have ..." with a date. Everything else is a task.
- Dates: today, tonight, tomorrow, the day after tomorrow, in N days, a weekday, "next"
  weekday, 2026-12-03, "Dec 3", "3rd of December". A weekday means the soonest one, today
  included ("Tuesday" said on a Tuesday is today); "next Tuesday" never means today. A month
  and day with no year is the next one to come (today included).
- Times: 4pm, 4:30 pm, 16:30, at 4, noon, midnight, and ranges like 4-5pm or "from 4:30 to
  6 pm". Without am/pm, 1-6 o'clock is afternoon and 7-11 morning ("tonight" makes every
  time evening). A time with no date means today.
- "for 90 min" / "for 1.5 hours" / "for an hour" sets the end from the start.
- No end time is invented: "at 4 pm" stores start 16:00 and end None.
- The title is the user's own words, exactly: only the date, time and "remind me ..." parts
  are cut out. No capitalising, no dropped articles, inner spacing kept.
"""

from __future__ import annotations

import datetime as dt
import re

from ezra.contracts import PlanItem, PlanKind, PlanSource


class PlanParseError(ValueError):
    """The phrase couldn't be turned into a valid item (e.g. it had no title)."""


_WEEKDAYS = {"monday": 0, "mon": 0, "tuesday": 1, "tue": 1, "tues": 1, "wednesday": 2,
             "wed": 2, "thursday": 3, "thu": 3, "thur": 3, "thurs": 3, "friday": 4, "fri": 4,
             "saturday": 5, "sat": 5, "sunday": 6, "sun": 6}
_MONTHS = {"january": 1, "jan": 1, "february": 2, "feb": 2, "march": 3, "mar": 3, "april": 4,
           "apr": 4, "may": 5, "june": 6, "jun": 6, "july": 7, "jul": 7, "august": 8, "aug": 8,
           "september": 9, "sep": 9, "sept": 9, "october": 10, "oct": 10, "november": 11,
           "nov": 11, "december": 12, "dec": 12}
_WD_FULL = "|".join(k for k in _WEEKDAYS if k.endswith("day"))
_WD_SHORT = "|".join(sorted((k for k in _WEEKDAYS if not k.endswith("day")), key=len,
                            reverse=True))
_MO = "|".join(sorted(_MONTHS, key=len, reverse=True))
_ON = r"(?:\bon\s+)?"
_I = re.IGNORECASE

_PREFIX = re.compile(r"^\s*(?:please\s+)?remind\s+me\s+(?:that\s+)?", _I)
_REMINDER_LEAD = re.compile(r"^(?:to|about|of)\s+", _I)
_APPOINTMENT_LEAD = re.compile(r"^(?:i\s+have|i've\s+got|i\s+got|i\s+have\s+got|there's|"
                               r"there\s+is)\s+", _I)

_ISO = re.compile(_ON + r"\b(\d{4})-(\d{2})-(\d{2})\b", _I)
_RELATIVE = re.compile(_ON + r"\b(?:(the\s+)?day\s+after\s+tomorrow|today|tonight|tomorrow|"
                       r"tmrw|in\s+(\d{1,3})\s+days?)\b", _I)
_WEEKDAY = re.compile(_ON + rf"\b(?:(this|next)\s+)?({_WD_FULL})\b", _I)
# "sat", "sun", "wed" are also ordinary words ("sat nav", "sun cream"), so a short form
# only counts after on/this/next, or right before a time, a comma or the end.
_WEEKDAY_SHORT = re.compile(rf"(?:\b(on|this|next)\s+({_WD_SHORT})\b\.?|"
                            rf"\b({_WD_SHORT})\b\.?(?=\s*(?:$|,|\d|at\b)))", _I)
_MONTH_DAY = re.compile(_ON + rf"\b({_MO})\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?\b", _I)
_DAY_MONTH = re.compile(_ON + rf"\b(?:the\s+)?(\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?"
                        rf"({_MO})\b\.?", _I)

_MER = r"(a\.?m\.?|p\.?m\.?)"
_T = r"(\d{1,2})(?::([0-5]\d))?\s*" + _MER + "?"
_RANGE = re.compile(r"(?:\b(from|between)\s+)?\b" + _T + r"\s*(?:-|–|—|\bto\b|\buntil\b|"
                    r"\btill\b|\band\b)\s*" + _T + r"(?![\w:])", _I)
_TIME_MER = re.compile(r"(?:\bat\s+)?\b(\d{1,2})(?::([0-5]\d))?\s*" + _MER + r"(?!\w)", _I)
_TIME_24 = re.compile(r"(?:\bat\s+)?\b([01]?\d|2[0-3]):([0-5]\d)\b", _I)
_TIME_AT = re.compile(r"\bat\s+(\d{1,2})\b(?!\s*(?:st|nd|rd|th|%|/|\.\d))", _I)
_TIME_WORD = re.compile(r"(?:\bat\s+)?\b(noon|midday|midnight)\b", _I)

_DURATION = re.compile(
    r"\bfor\s+(?:(?P<h>\d+(?:\.\d+)?)\s*(?:h|hrs?|hours?)(?:\s*(?:and\s+)?(?P<hm>\d+)\s*"
    r"(?:m|mins?|minutes?))?|(?P<m>\d+)\s*(?:m|mins?|minutes?)|(?P<one>an|one)\s+hour|"
    r"(?P<half>half\s+an\s+hour))\b", _I)

# Connector words left dangling where a date or time was cut out ("dentist on", "gym at").
_EDGE_WORDS = re.compile(r"(?:\s+(?:on|at|for|from|by|and))+$", _I)


def _cut(text: str, m: re.Match) -> str:
    """Remove a matched date/time phrase. Only the seam is tidied (to one space): the user's
    own spacing elsewhere is kept exactly."""
    left, right = text[:m.start()], text[m.end():]
    if not left.strip() or not right.strip():
        return left.rstrip() + right.lstrip() if left.strip() else right.lstrip()
    joiner = "" if right.lstrip()[:1] in ".,;:!?)" else " "
    return left.rstrip() + joiner + right.lstrip()


def _next_weekday(today: dt.date, weekday: int, allow_today: bool) -> dt.date:
    ahead = (weekday - today.weekday()) % 7
    if ahead == 0 and not allow_today:
        ahead = 7
    return today + dt.timedelta(days=ahead)


def _month_day(today: dt.date, month: int, day: int) -> dt.date:
    try:
        d = dt.date(today.year, month, day)
        return d if d >= today else dt.date(today.year + 1, month, day)
    except ValueError as e:
        raise PlanParseError(f"There's no {day} in month {month}.") from e


def _find_date(text: str, today: dt.date) -> tuple[str, dt.date | None, bool]:
    """(text without the date, the date, whether it said 'tonight')."""
    if m := _ISO.search(text):
        try:
            return _cut(text, m), dt.date(*map(int, m.groups())), False
        except ValueError as e:
            raise PlanParseError(f"'{m.group(0).strip()}' isn't a real date.") from e
    if m := _RELATIVE.search(text):
        word = m.group(0).lower()
        if "after" in word:
            d = today + dt.timedelta(days=2)
        elif m.group(2):
            d = today + dt.timedelta(days=int(m.group(2)))
        elif "tomorrow" in word or "tmrw" in word:
            d = today + dt.timedelta(days=1)
        else:
            d = today
        return _cut(text, m), d, "tonight" in word
    if m := _MONTH_DAY.search(text):
        return _cut(text, m), _month_day(today, _MONTHS[m.group(1).lower()], int(m.group(2))), \
            False
    if m := _DAY_MONTH.search(text):
        return _cut(text, m), _month_day(today, _MONTHS[m.group(2).lower()], int(m.group(1))), \
            False
    if m := _WEEKDAY.search(text):
        nxt = (m.group(1) or "").lower() == "next"
        return _cut(text, m), _next_weekday(today, _WEEKDAYS[m.group(2).lower()],
                                            allow_today=not nxt), False
    if m := _WEEKDAY_SHORT.search(text):
        nxt = (m.group(1) or "").lower() == "next"
        name = (m.group(2) or m.group(3)).lower()
        return _cut(text, m), _next_weekday(today, _WEEKDAYS[name], allow_today=not nxt), False
    return text, None, False


def _hour24(hour: int, minute: int, mer: str | None, evening: bool) -> dt.time:
    if minute > 59 or hour > 23 or (mer and not 1 <= hour <= 12):
        raise PlanParseError(f"{hour}:{minute:02d} isn't a time of day.")
    if mer:
        pm = mer.lower().startswith("p")
        hour = hour % 12 + (12 if pm else 0)
    elif 1 <= hour <= 11 and (evening or hour <= 6):
        hour += 12
    return dt.time(hour, minute)


def _find_times(text: str, evening: bool) -> tuple[str, dt.time | None, dt.time | None]:
    if m := _RANGE.search(text):
        lead, h1, m1, mer1, h2, m2, mer2 = m.groups()
        # A bare "2 to 3" could be anything ("buy 2 to 3 apples"); a range needs a clue.
        joined_by_and = re.search(r"\band\b", m.group(0), _I) is not None
        if (lead or mer1 or mer2 or m1 or m2) and (lead == "between" or not joined_by_and):
            end = _hour24(int(h2), int(m2 or 0), mer2, evening)
            if mer1 or not mer2:
                start = _hour24(int(h1), int(m1 or 0), mer1, evening)
            else:  # "4-5pm": the end's am/pm carries over, unless that puts start after end
                start = _hour24(int(h1), int(m1 or 0), mer2, evening)
                if start >= end:
                    start = _hour24(int(h1), int(m1 or 0), "pm" if mer2.lower()[0] == "a"
                                    else "am", evening)
            return _cut(text, m), start, end
    if m := _TIME_WORD.search(text):
        t = dt.time(12, 0) if m.group(1).lower() in ("noon", "midday") else dt.time(0, 0)
        return _cut(text, m), t, None
    if m := _TIME_MER.search(text):
        return _cut(text, m), _hour24(int(m.group(1)), int(m.group(2) or 0), m.group(3),
                                      evening), None
    if m := _TIME_24.search(text):
        return _cut(text, m), _hour24(int(m.group(1)), int(m.group(2)), None, evening), None
    if m := _TIME_AT.search(text):
        return _cut(text, m), _hour24(int(m.group(1)), 0, None, evening), None
    return text, None, None


def _find_duration(text: str) -> tuple[str, int | None]:
    m = _DURATION.search(text)
    if not m:
        return text, None
    if m.group("half"):
        minutes = 30
    elif m.group("one"):
        minutes = 60
    elif m.group("m"):
        minutes = int(m.group("m"))
    else:
        minutes = round(float(m.group("h")) * 60) + int(m.group("hm") or 0)
    return _cut(text, m), minutes


def _title(text: str) -> str:
    """What's left after the date, time and "remind me" parts are cut: the user's own words,
    exactly. Only whitespace, commas and dashes at the two ends, and a connector word left
    dangling by a cut, are removed. No capitalising, no dropped articles."""
    t = text.strip(" \t\n,;:-–—")
    prev = None
    while prev != t:
        prev, t = t, _EDGE_WORDS.sub("", t).strip(" \t\n,;:-–—")
    return t


def has_date(text: str, today: dt.date) -> bool:
    """Whether `text` names a day ("Thursday", "tomorrow", "3 Dec", "2026-12-04"). Notes use
    this: a line with only a time ("run at 7am") isn't treated as a plan."""
    try:
        return _find_date(text, today)[1] is not None
    except PlanParseError:
        return False


def parse_plan(text: str, today: dt.date, source: PlanSource = PlanSource.YOU) -> PlanItem:
    """The item `text` describes, not yet saved. `today` is the local date the phrase is
    relative to; pass it in so the result is reproducible."""
    rest = text.strip()
    if not rest:
        raise PlanParseError("Nothing to plan: the text is empty.")
    reminder = appointment = False
    if m := _PREFIX.match(rest):
        rest = rest[m.end():]
        if m2 := _REMINDER_LEAD.match(rest):
            reminder, rest = True, rest[m2.end():]
        elif m2 := _APPOINTMENT_LEAD.match(rest):
            appointment, rest = True, rest[m2.end():]
        else:
            reminder = True

    rest, day, evening = _find_date(rest, today)
    rest, minutes = _find_duration(rest)
    rest, start, end = _find_times(rest, evening)
    if start is not None and end is None and minutes:
        total = start.hour * 60 + start.minute + minutes
        if total >= 24 * 60:
            raise PlanParseError("That runs past midnight; overnight events aren't "
                                 "supported yet.")
        end = dt.time(total // 60, total % 60)
    if start is not None and day is None:
        day = today
    if end is not None and end <= start:
        raise PlanParseError(f"It ends ({end:%H:%M}) before it starts ({start:%H:%M}).")

    if end is not None or (start is not None and not reminder) or (appointment and day):
        kind = PlanKind.EVENT
    elif reminder:
        kind = PlanKind.REMINDER
    else:
        kind = PlanKind.TASK
    note = f"for {minutes} min" if minutes and start is None else ""

    title = _title(rest)
    if not title:
        raise PlanParseError(f"Couldn't find what this is about in '{text}'.")
    return PlanItem(kind=kind, title=title, date=day, start=start, end=end, source=source,
                    note=note)
