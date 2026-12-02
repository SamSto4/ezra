"""What a note means for the plan. Plain code, no model call.

Each line of a note that names a day ("Physio Thursday 5pm") is read with the Planner's own
parser. For every such line Ezra can tell:
- found: the plan item it describes, and whether it is already in the planner (linked);
- moves: the planner has the same thing on a different day or time (the note was edited, or
  the plan is out of date), so the note offers "Update planner";
- clashes: adding it would overlap something already planned.
It also lists related notes (shared words) and gives a short preview of the note.

Suggestions are offered, never applied on their own: adding or moving needs a click, and a
suggestion the user dismisses is remembered on the note so it isn't offered again.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import re
from dataclasses import dataclass, field
from typing import Any

from ezra.contracts import Note, PlanItem, PlanKind, PlanSource
from ezra.planner.clashes import Clash, clashes_with
from ezra.planner.parser import PlanParseError, has_date, parse_plan
from ezra.store import Store

MAX_DISMISSED = 200
PREVIEW_CHARS = 140
RELATED_LIMIT = 4

_BULLET = re.compile(r"^\s*(?:[-*•]|\d{1,2}[.)]|\[[ xX]?\])\s+")
_WORD = re.compile(r"[^\W_]+(?:'[^\W_]+)?")
_STOP = frozenset("""
about after again also back been before being both could does doing done down each even
every from have here into just like make many more most much must need next only other over
same should some such than that their them then there these they this those through today
tomorrow very want were what when where which while will with would your yours
note notes thing things really maybe still week weeks month year
monday tuesday wednesday thursday friday saturday sunday
january february march april june july august september october november december
""".split())


def words(text: str) -> set[str]:
    """The words that carry meaning: four letters or more, not a stop word."""
    return {w for w in (m.group(0).lower() for m in _WORD.finditer(text))
            if len(w) >= 4 and w not in _STOP}


def _norm(title: str) -> str:
    return " ".join(m.group(0).lower() for m in _WORD.finditer(title))


def fingerprint(note: Note) -> str:
    """Changes whenever the title or text changes; a summary made from older text is stale."""
    return hashlib.sha256(f"{note.title}\n{note.text}".encode()).hexdigest()[:16]


def preview(note: Note) -> str:
    lines = [ln.strip() for ln in note.text.splitlines() if ln.strip()]
    if note.title.strip() and lines and lines[0] == note.title.strip():
        lines = lines[1:]
    text = " ".join(lines)
    return text if len(text) <= PREVIEW_CHARS else text[:PREVIEW_CHARS - 1].rstrip() + "…"


def key_of(item: PlanItem) -> str:
    start = item.start.strftime("%H:%M") if item.start else ""
    return f"{_norm(item.title)}|{item.date or ''}|{start}"


@dataclass(frozen=True)
class Found:
    key: str
    line: str
    item: PlanItem              # what the line describes; not saved
    linked: PlanItem | None     # the planner item it matches, if any


@dataclass(frozen=True)
class Move:
    key: str
    line: str
    wanted: PlanItem            # the day and time the note gives
    item: PlanItem              # the planner item that says otherwise


@dataclass
class Insights:
    note: Note
    found: list[Found] = field(default_factory=list)
    moves: list[Move] = field(default_factory=list)
    clashes: list[tuple[Found, Clash]] = field(default_factory=list)
    related: list[tuple[Note, list[str]]] = field(default_factory=list)
    in_plan: int = 0  # planner items that point at this note

    @property
    def to_add(self) -> list[Found]:
        return [f for f in self.found if f.linked is None]

    @property
    def summary_fresh(self) -> bool:
        return bool(self.note.summary) and self.note.summary_of == fingerprint(self.note)

    def brief(self) -> dict[str, Any]:
        """What the notes list shows for one note."""
        return {"id": self.note.id, "preview": preview(self.note),
                "summary": self.note.summary if self.summary_fresh else "",
                "in_plan": self.in_plan, "to_add": len(self.to_add),
                "conflicts": len(self.moves) + len(self.clashes)}

    def as_json(self) -> dict[str, Any]:
        dump = _dump
        return {
            **self.brief(),
            "summary_stale": bool(self.note.summary) and not self.summary_fresh,
            "found": [{"key": f.key, "line": f.line, "item": dump(f.item),
                       "linked": dump(f.linked) if f.linked else None} for f in self.found],
            "moves": [{"key": m.key, "line": m.line, "wanted": dump(m.wanted),
                       "item": dump(m.item)} for m in self.moves],
            "clashes": [{"key": f.key, **c.as_json()} for f, c in self.clashes],
            "related": [{"id": n.id, "title": n.title, "preview": preview(n), "shared": shared}
                        for n, shared in self.related],
        }


def _dump(item: PlanItem) -> dict[str, Any]:
    return item.model_dump(mode="json")


def _candidates(note: Note, today: dt.date) -> list[tuple[str, PlanItem]]:
    out: list[tuple[str, PlanItem]] = []
    seen: set[str] = set()
    for raw in note.text.splitlines():
        line = _BULLET.sub("", raw).strip()
        if not line or not has_date(line, today):
            continue
        try:
            item = parse_plan(line, today, PlanSource.YOU)
        except (PlanParseError, ValueError):
            continue
        if item.date is None or item.date < today:
            continue
        item = item.model_copy(update={"note_id": note.id})
        k = key_of(item)
        if k in seen or k in note.dismissed:
            continue
        seen.add(k)
        out.append((line, item))
    return out


def _same_thing(a: PlanItem, b: PlanItem) -> bool:
    return _norm(a.title) == _norm(b.title) or bool(words(a.title) & words(b.title))


def _mins(t: dt.time) -> int:
    return t.hour * 60 + t.minute


def _differs(wanted: PlanItem, have: PlanItem) -> bool:
    return have.date != wanted.date or (wanted.start is not None and have.start != wanted.start)


def insights(note: Note, items: list[PlanItem], notes: list[Note], today: dt.date) -> Insights:
    """Everything the note means for the plan, given the planner's items and the other notes."""
    out = Insights(note, in_plan=sum(1 for i in items if i.note_id == note.id))
    mine = [i for i in items if i.note_id == note.id]
    others = [i for i in items if i.note_id != note.id and not i.done and i.date is not None]
    used: set[str] = set()  # each planner item matches one line at most
    for line, c in _candidates(note, today):
        linked = next((i for i in mine if i.id not in used and _same_thing(i, c)), None)
        if linked is None:
            # The planner may have it already, added by hand or from Clicker.
            linked = next((i for i in others if i.id not in used and _same_thing(i, c)), None)
        if linked is not None:
            used.add(linked.id)
        k = key_of(c)
        if linked is not None and _differs(c, linked):
            if not linked.done:
                out.moves.append(Move(k, line, c, linked))
            continue
        f = Found(k, line, c, linked)
        out.found.append(f)
        subject = linked or c  # once it's in the plan, check the saved item itself
        if subject.start is not None and not subject.done:
            day = [i for i in items if i.date == subject.date]
            out.clashes += [(f, cl) for cl in clashes_with(subject, day)]
    mine_words = words(f"{note.title} {note.text}")
    scored = []
    for other in notes:
        if other.id == note.id:
            continue
        shared = sorted(mine_words & words(f"{other.title} {other.text}"))
        if shared:
            scored.append((len(shared), other.updated_at, other, shared))
    scored.sort(key=lambda s: (s[0], s[1]), reverse=True)
    out.related = [(o, sh[:5]) for _, _, o, sh in scored[:RELATED_LIMIT]]
    return out


def _all(store: Store) -> tuple[list[PlanItem], list[Note]]:
    return store.plan_items(), store.notes(1000)


def note_insights(store: Store, note_id: str, today: dt.date) -> Insights:
    items, notes = _all(store)
    note = next((n for n in notes if n.id == note_id), None) or store.get_note(note_id)
    if note is None:
        raise KeyError(f"No note '{note_id}'")
    return insights(note, items, notes, today)


def briefs(store: Store, today: dt.date) -> list[dict[str, Any]]:
    items, notes = _all(store)
    return [insights(n, items, notes, today).brief() for n in notes]


def suggestions(store: Store, today: dt.date) -> list[dict[str, Any]]:
    """For the Planner's "Found in your notes": dated lines not yet planned, and plan items a
    note disagrees with. Soonest first."""
    items, notes = _all(store)
    out: list[dict[str, Any]] = []
    for n in notes:
        r = insights(n, items, notes, today)
        out += [{"kind": "add", "note_id": n.id, "note_title": n.title, "key": f.key,
                 "line": f.line, "item": _dump(f.item)} for f in r.to_add]
        out += [{"kind": "move", "note_id": n.id, "note_title": n.title, "key": m.key,
                 "line": m.line, "wanted": _dump(m.wanted), "item": _dump(m.item)}
                for m in r.moves]
    return sorted(out, key=lambda s: (s.get("wanted", s["item"])["date"],
                                      s.get("wanted", s["item"])["start"] or ""))


def add_from_note(store: Store, note_id: str, key: str,
                  today: dt.date) -> tuple[PlanItem, list[Clash]]:
    """Put a line of the note in the planner, linked back to the note."""
    r = note_insights(store, note_id, today)
    f = next((f for f in r.to_add if f.key == key), None)
    if f is None:
        raise LookupError("That suggestion isn't there any more. The note or plan changed.")
    saved = store.add_plan_item(f.item, text=f.line)
    from ezra.planner import clashes_for  # local import: ezra.planner imports this module
    return saved, clashes_for(store, saved)


def move_to_note(store: Store, note_id: str, key: str,
                 today: dt.date) -> tuple[PlanItem, list[Clash]]:
    """Change the planner item to the day and time the note gives. An event keeps its length."""
    r = note_insights(store, note_id, today)
    m = next((m for m in r.moves if m.key == key), None)
    if m is None:
        raise LookupError("That suggestion isn't there any more. The note or plan changed.")
    have, want = m.item, m.wanted
    changes: dict[str, Any] = {"date": want.date, "note_id": note_id}
    if want.start is not None:
        end = want.end
        if end is None and have.start is not None and have.end is not None:
            length = _mins(have.end) - _mins(have.start)
            later = _mins(want.start) + length
            end = dt.time(later // 60, later % 60) if later < 24 * 60 else None
        changes |= {"start": want.start, "end": end if have.kind is PlanKind.EVENT else None}
    updated = store.update_plan_item(have.id, **changes)
    from ezra.planner import clashes_for
    return updated, clashes_for(store, updated)


def dismiss(store: Store, note_id: str, key: str) -> Note:
    note = store.get_note(note_id)
    if note is None:
        raise KeyError(f"No note '{note_id}'")
    if key in note.dismissed:
        return note
    return store.update_note(note_id, dismissed=[*note.dismissed, key][-MAX_DISMISSED:])
