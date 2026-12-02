"""Google Calendar in the Planner: read-only, local times, counted in clashes. No network."""

import datetime as dt

import pytest
from fastapi.testclient import TestClient

from ezra import planner
from ezra.api import create_app
from ezra.contracts import PlanSource
from ezra.planner.calendar import Calendar, to_items
from ezra.store import Store

H = {"X-Ezra-Client": "test"}
MON = dt.date(2026, 11, 30)
PLUS2 = dt.timezone(dt.timedelta(hours=2))

EVENTS = [
    {"id": "a", "summary": "Team call", "start": {"dateTime": "2026-12-01T14:00:00Z"},
     "end": {"dateTime": "2026-12-01T15:00:00Z"}},                     # 16:00-17:00 local
    {"id": "b", "summary": "Trip", "start": {"date": "2026-12-02"},
     "end": {"date": "2026-12-04"}},                                     # all day, 2 days
    {"id": "c", "summary": "Late show", "start": {"dateTime": "2026-12-03T22:30:00+02:00"},
     "end": {"dateTime": "2026-12-04T01:00:00+02:00"}},                 # past midnight
    {"id": "d", "status": "cancelled", "summary": "Gone",
     "start": {"dateTime": "2026-12-01T09:00:00Z"}, "end": {"dateTime": "2026-12-01T10:00:00Z"}},
    {"id": "e", "start": {"dateTime": "2026-12-20T09:00:00Z"},
     "end": {"dateTime": "2026-12-20T10:00:00Z"}},                      # outside the range
]


def test_events_become_local_read_only_items():
    items = to_items(EVENTS, MON, MON + dt.timedelta(days=6), PLUS2)
    got = [(i.id, i.title, i.date.isoformat(), i.start and i.start.isoformat(),
            i.end and i.end.isoformat()) for i in items]
    assert got == [
        ("gcal_a", "Team call", "2026-12-01", "16:00:00", "17:00:00"),
        ("gcal_b_2026-12-02", "Trip", "2026-12-02", None, None),
        ("gcal_b_2026-12-03", "Trip", "2026-12-03", None, None),
        ("gcal_c", "Late show", "2026-12-03", "22:30:00", "23:59:00"),
    ]
    assert {i.source for i in items} == {PlanSource.GOOGLE}


def test_signed_out_reads_nothing_and_answers_are_cached():
    calls = []

    def list_events(lo, hi):
        calls.append((lo, hi))
        return EVENTS

    assert Calendar(lambda: False, list_events).view(MON, MON).connected is False
    assert calls == []
    clock = [0.0]
    cal = Calendar(lambda: True, list_events, tz=PLUS2, now=lambda: clock[0])
    assert [i.title for i in cal.view(MON, MON + dt.timedelta(days=1)).items] == ["Team call"]
    cal.view(MON, MON + dt.timedelta(days=1))
    assert len(calls) == 1 and calls[0][0] == "2026-11-30T00:00:00+02:00"
    clock[0] = 61
    cal.view(MON, MON + dt.timedelta(days=1))
    assert len(calls) == 2


def test_a_google_failure_still_shows_the_plan():
    def broken(lo, hi):
        raise RuntimeError("Google said 401")

    v = Calendar(lambda: True, broken).view(MON, MON)
    assert v.connected and v.items == [] and "401" in v.error


@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.setattr(planner, "local_today", lambda: MON)
    cal = Calendar(lambda: True, lambda lo, hi: EVENTS, tz=PLUS2)
    return TestClient(create_app(open_store=lambda: Store(tmp_path / "ezra.db"),
                                 open_gateway=lambda s: None, calendar=cal))


def test_api_shows_calendar_events_and_counts_their_clashes(api):
    r = api.post("/api/plan", headers=H, json={"text": "dentist Tuesday 4:30pm"})
    assert r.status_code == 201
    assert [(c["first"]["title"], c["second"]["title"]) for c in r.json()["clashes"]] == [
        ("Team call", "dentist")]
    plan = api.get("/api/plan?days=7").json()
    assert plan["calendar"] == {"connected": True, "error": "", "count": 4}
    assert [i["title"] for i in plan["items"]][:2] == ["Team call", "dentist"]
    assert len(plan["clashes"]) == 1
    assert len(api.get("/api/plan/clashes").json()) == 1
    # Calendar events can't be added, edited or deleted from the Planner.
    assert api.post("/api/plan", headers=H, json={"kind": "event", "title": "x",
                                                  "source": "google"}).status_code == 400
    assert api.delete("/api/plan/gcal_a", headers=H).status_code == 404
