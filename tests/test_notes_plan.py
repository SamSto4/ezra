"""Notes and the Planner as one system: dates in notes become plan suggestions, plan items
link back to their note, and a note that disagrees with the plan offers "Update planner".
No network; the one model call (Summarize) uses a fake client."""

import datetime as dt

import pytest
from fakes import FakeClient, message
from fastapi.testclient import TestClient

from ezra import planner
from ezra.api import create_app
from ezra.contracts import Note, PlanItem, PlanKind
from ezra.core import load_limits, load_pricing, load_routing
from ezra.gateway import Gateway
from ezra.planner import notes as pn
from ezra.store import Store

H = {"X-Ezra-Client": "test"}
MONDAY = dt.date(2026, 11, 30)
THURSDAY = dt.date(2026, 12, 3)


def item(title, day, start=None, end=None, kind=PlanKind.EVENT, **kw):
    return PlanItem(kind=kind, title=title, date=day, start=start, end=end, **kw)


def t(h, m=0):
    return dt.time(h, m)


# -- reading a note ---------------------------------------------------------------------

def test_only_lines_naming_a_day_become_plans():
    note = Note(title="Karate", text="Grading soon, practise kata every evening at 7pm.\n"
                                     "- Physio Thursday 5pm\n"
                                     "Ask sensei about the syllabus\n"
                                     "Old thing 2026-11-01")  # in the past: ignored
    r = pn.insights(note, [], [], MONDAY)
    assert [(f.item.title, f.item.date, f.item.start) for f in r.found] == [
        ("Physio", THURSDAY, t(17))]
    f = r.found[0]
    assert f.linked is None and f.item.note_id == note.id and f.line == "Physio Thursday 5pm"
    assert r.brief()["to_add"] == 1 and r.brief()["in_plan"] == 0


def test_a_plan_already_there_is_linked_not_suggested_again():
    note = Note(text="Physio Thursday 5pm")
    by_hand = item("physio appointment", THURSDAY, t(17))
    r = pn.insights(note, [by_hand], [], MONDAY)
    assert r.found[0].linked == by_hand and r.to_add == [] and not r.moves


def test_a_note_that_disagrees_with_the_plan_offers_a_move():
    note = Note(text="Dentist Friday 3pm")
    planned = item("Dentist", THURSDAY, t(16), t(16, 30))
    r = pn.insights(note, [planned], [], MONDAY)
    assert not r.found and len(r.moves) == 1
    m = r.moves[0]
    assert m.item == planned and m.wanted.date == dt.date(2026, 12, 4) and m.wanted.start == t(15)


def test_a_new_line_that_overlaps_the_plan_is_a_clash():
    note = Note(text="Coffee with Alex Thursday 5pm")
    gym = item("Gym", THURSDAY, t(16, 30), t(18))
    r = pn.insights(note, [gym], [], MONDAY)
    assert len(r.clashes) == 1 and r.clashes[0][1].start == t(17)
    assert r.brief()["conflicts"] == 1
    added = item("Coffee with Alex", THURSDAY, t(17), note_id=note.id)
    r = pn.insights(note, [gym, added], [], MONDAY)  # still a clash once it's in the plan
    assert r.found[0].linked == added and len(r.clashes) == 1


def test_related_notes_share_meaningful_words_only():
    a = Note(title="Karate grading", text="Practise kata for the grading")
    b = Note(title="Gym", text="Stretch before karate")
    c = Note(title="Shopping", text="This week: milk and bread, maybe more")
    r = pn.insights(a, [], [a, b, c], MONDAY)
    assert [(n.id, shared) for n, shared in r.related] == [(b.id, ["karate"])]


def test_summary_goes_stale_when_the_note_changes():
    note = Note(title="T", text="one")
    note = note.model_copy(update={"summary": "About one.", "summary_of": pn.fingerprint(note)})
    assert pn.insights(note, [], [], MONDAY).brief()["summary"] == "About one."
    edited = note.model_copy(update={"text": "two"})
    r = pn.insights(edited, [], [], MONDAY)
    assert r.brief()["summary"] == "" and r.as_json()["summary_stale"] is True


# -- acting on suggestions --------------------------------------------------------------

@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "ezra.db")
    yield s
    s.close()


def test_add_move_and_dismiss(store):
    note = store.add_note(Note(title="Week", text="Physio Thursday 5pm\nDentist Friday 3pm"))
    dentist = store.add_plan_item(item("Dentist", THURSDAY, t(16), t(16, 30)))

    key = pn.note_insights(store, note.id, MONDAY).found[0].key
    added, clashes = pn.add_from_note(store, note.id, key, MONDAY)
    assert added.note_id == note.id and added.title == "Physio" and clashes == []
    with pytest.raises(LookupError):  # already done
        pn.add_from_note(store, note.id, key, MONDAY)

    mkey = pn.note_insights(store, note.id, MONDAY).moves[0].key
    moved, _ = pn.move_to_note(store, note.id, mkey, MONDAY)
    assert (moved.id, moved.date, moved.start, moved.end, moved.note_id) == (
        dentist.id, dt.date(2026, 12, 4), t(15), t(15, 30), note.id)  # keeps its 30 minutes
    r = pn.note_insights(store, note.id, MONDAY)
    assert r.in_plan == 2 and not r.moves and not r.to_add

    later = store.add_note(Note(text="Haircut Saturday"))
    hkey = pn.note_insights(store, later.id, MONDAY).found[0].key
    assert [s["key"] for s in pn.suggestions(store, MONDAY)] == [hkey]
    pn.dismiss(store, later.id, hkey)
    assert pn.suggestions(store, MONDAY) == []


def test_update_note_writes_only_real_changes(store):
    note = store.add_note(Note(text="a"))
    same = store.update_note(note.id, text="a")
    assert same == note
    changed = store.update_note(note.id, title="T", text="b")
    assert (changed.title, changed.text) == ("T", "b") and changed.updated_at > note.updated_at
    with pytest.raises(ValueError):
        store.update_note(note.id, text="  ")
    with pytest.raises(ValueError):
        store.update_note(note.id, source="ezra")
    with pytest.raises(KeyError):
        store.update_note("note_nope", text="x")
    kinds = [e["kind"] for e in store.events_after(0)]
    assert kinds == ["note_added", "note_updated"]


# -- API -------------------------------------------------------------------------------

@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.setattr(planner, "local_today", lambda: MONDAY)
    client = FakeClient([message("Physio on Thursday at 5pm; practise kata.")])

    def gateway(s):
        return Gateway(store=s, routing=load_routing(), limits=load_limits(),
                       pricing=load_pricing(), client=client)

    return TestClient(create_app(open_store=lambda: Store(tmp_path / "ezra.db"),
                                 open_gateway=gateway)), client


def test_api_note_to_plan_round_trip(api):
    c, _ = api
    note = c.post("/api/notes", headers=H, json={"text": "Physio Thursday 5pm"}).json()
    assert c.patch(f"/api/notes/{note['id']}", json={"title": "x"}).status_code == 403
    r = c.patch(f"/api/notes/{note['id']}", headers=H,
                json={"title": "Karate", "text": "Physio Thursday 5pm\nKata nightly"})
    assert r.status_code == 200 and r.json()["title"] == "Karate"
    assert c.patch(f"/api/notes/{note['id']}", headers=H, json={"text": " "}).status_code == 400
    assert c.patch("/api/notes/note_nope", headers=H, json={"text": "x"}).status_code == 404

    ins = c.get(f"/api/notes/{note['id']}/insights").json()
    assert ins["to_add"] == 1 and ins["found"][0]["item"]["title"] == "Physio"
    sug = c.get("/api/plan/from-notes").json()
    assert [s["kind"] for s in sug] == ["add"] and sug[0]["note_title"] == "Karate"

    key = sug[0]["key"]
    saved = c.post(f"/api/notes/{note['id']}/plan", headers=H, json={"key": key})
    assert saved.status_code == 201 and saved.json()["item"]["note_id"] == note["id"]
    again = c.post(f"/api/notes/{note['id']}/plan", headers=H, json={"key": key})
    assert again.status_code == 409
    assert c.get("/api/plan/from-notes").json() == []
    brief = c.get("/api/notes/brief").json()
    assert brief == [{"id": note["id"], "preview": "Physio Thursday 5pm Kata nightly",
                      "summary": "", "in_plan": 1, "to_add": 0, "conflicts": 0}]


def test_api_summarize_saves_a_summary_once_asked(api):
    c, client = api
    note = c.post("/api/notes", headers=H, json={"text": "Physio Thursday 5pm"}).json()
    assert client.messages.stream_calls == []  # nothing is summarised on its own
    r = c.post(f"/api/notes/{note['id']}/summarize", headers=H)
    assert r.status_code == 200
    assert r.json()["note"]["summary"] == "Physio on Thursday at 5pm; practise kata."
    assert c.get("/api/notes/brief").json()[0]["summary"].startswith("Physio on Thursday")
    sent = client.messages.stream_calls[0]
    assert "Physio Thursday 5pm" in sent["messages"][0]["content"]
