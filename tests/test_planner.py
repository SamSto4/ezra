"""Planner (D-017): parser, clash check, store round-trip, CLI and API. No model, no network."""

import datetime as dt

import pytest
from fastapi.testclient import TestClient

from ezra import cli, core, planner
from ezra.api import create_app
from ezra.contracts import PlanItem, PlanKind, PlanSource
from ezra.planner import PlanParseError, find_clashes, parse_plan
from ezra.store import Store

SUNDAY = dt.date(2026, 11, 29)  # a Sunday
TUESDAY = dt.date(2026, 12, 1)
H = {"X-Ezra-Client": "test"}


def t(s: str) -> dt.time:
    return dt.time.fromisoformat(s)


# -- parser ----------------------------------------------------------------------------


def test_dentist_example_is_an_event_with_no_invented_end():
    item = parse_plan("remind me I have the dentist on Tuesday at 4 pm", SUNDAY)
    assert (item.kind, item.title, item.date, item.start, item.end) == (
        PlanKind.EVENT, "the dentist", TUESDAY, t("16:00"), None)


def test_gym_tomorrow_with_duration():
    item = parse_plan("gym tomorrow 6:30pm for 90 min", SUNDAY)
    assert (item.kind, item.title, item.date, item.start, item.end) == (
        PlanKind.EVENT, "gym", dt.date(2026, 11, 30), t("18:30"), t("20:00"))


def test_no_time_means_task():
    item = parse_plan("buy protein powder", SUNDAY)
    assert (item.kind, item.title, item.date, item.start) == (
        PlanKind.TASK, "buy protein powder", None, None)


@pytest.mark.parametrize("text, kind, title, date, start, end", [
    ("karate tuesday 4:30-6pm", "event", "karate", TUESDAY, "16:30", "18:00"),
    ("team call from 4 to 5 pm on Dec 3", "event", "team call", dt.date(2026, 12, 3),
     "16:00", "17:00"),
    ("between 4 and 5pm review", "event", "review", SUNDAY, "16:00", "17:00"),
    ("yoga 11-1pm", "event", "yoga", SUNDAY, "11:00", "13:00"),
    ("meeting 2026-12-02 16:00 for 1.5 hours", "event", "meeting", dt.date(2026, 12, 2),
     "16:00", "17:30"),
    ("lunch at noon on the 3rd of December", "event", "lunch", dt.date(2026, 12, 3),
     "12:00", None),
    ("dinner tonight at 7", "event", "dinner", SUNDAY, "19:00", None),
    ("run at 7", "event", "run", SUNDAY, "07:00", None),
    ("remind me to call mom tomorrow", "reminder", "call mom", dt.date(2026, 11, 30),
     None, None),
    ("remind me to take pills at 9pm", "reminder", "take pills", SUNDAY, "21:00", None),
    ("pay rent on friday", "task", "pay rent", dt.date(2026, 12, 4), None, None),
    ("buy 2 to 3 apples", "task", "buy 2 to 3 apples", None, None, None),
    ("call the bank in 3 days", "task", "call the bank", dt.date(2026, 12, 2), None, None),
    # Words that look like dates or connectors stay in the title.
    ("on call tomorrow 9am", "event", "on call", dt.date(2026, 11, 30), "09:00", None),
    ("at home workout friday", "task", "at home workout", dt.date(2026, 12, 4), None, None),
    ("buy sun cream", "task", "buy sun cream", None, None, None),
    ("sat nav update", "task", "sat nav update", None, None, None),
    ("dentist on wed at 4pm", "event", "dentist", dt.date(2026, 12, 2), "16:00", None),
    ("sat 10am football", "event", "football", dt.date(2026, 12, 5), "10:00", None),
])
def test_parser_cases(text, kind, title, date, start, end):
    item = parse_plan(text, SUNDAY)
    assert (item.kind, item.title, item.date) == (kind, title, date)
    assert item.start == (t(start) if start else None)
    assert item.end == (t(end) if end else None)


@pytest.mark.parametrize("text, title", [
    ("Buy <b>protein</b> powder & oats  🥣", "Buy <b>protein</b> powder & oats  🥣"),
    ("Call  Dr. Ng   tomorrow at 9am", "Call  Dr. Ng"),
    ("dinner tonight at 7.", "dinner."),
    ("Buy milk.", "Buy milk."),
])
def test_title_is_exactly_what_was_typed(text, title):
    assert parse_plan(text, SUNDAY).title == title


def test_weekday_rule_today_counts_but_next_does_not():
    assert parse_plan("brunch sunday at 11am", SUNDAY).date == SUNDAY
    assert parse_plan("brunch next sunday at 11am", SUNDAY).date == dt.date(2026, 12, 6)


def test_month_day_in_the_past_means_next_year():
    assert parse_plan("party on Jan 5", SUNDAY).date == dt.date(2027, 1, 5)


@pytest.mark.parametrize("text", ["", "   ", "tomorrow at 4pm", "gym at 11pm for 2 hours",
                                  "meeting 2026-02-30", "dentist 5-4am"])
def test_parser_refuses_what_it_cannot_make_sense_of(text):
    with pytest.raises(PlanParseError):
        parse_plan(text, SUNDAY)


# -- clashes ---------------------------------------------------------------------------


def ev(title, start, end=None, date=TUESDAY, **kw):
    return PlanItem(kind=PlanKind.EVENT, title=title, date=date, start=t(start),
                    end=t(end) if end else None, **kw)


def test_dentist_and_karate_clash_with_the_overlap_window():
    dentist, karate = ev("Dentist", "16:00", "17:00"), ev("Karate", "16:30", "18:00")
    [c] = find_clashes([karate, dentist])
    assert (c.first.title, c.second.title, c.date, c.start, c.end, c.assumed_end) == (
        "Dentist", "Karate", TUESDAY, t("16:30"), t("17:00"), ())


def test_back_to_back_is_not_a_clash():
    assert find_clashes([ev("Dentist", "16:00", "17:00"), ev("Karate", "17:00", "18:00")]) == []


def test_no_end_time_assumes_an_hour_for_the_check_only():
    dentist = ev("Dentist", "16:00")
    [c] = find_clashes([dentist, ev("Karate", "16:30", "18:00")])
    assert c.end == t("17:00") and c.assumed_end == (dentist.id,)
    assert dentist.end is None
    assert find_clashes([dentist, ev("Karate", "17:00", "18:00")]) == []


def test_other_days_tasks_untimed_and_done_items_never_clash():
    base = ev("Dentist", "16:00", "17:00")
    others = [ev("Other day", "16:00", "17:00", date=SUNDAY),
              PlanItem(kind=PlanKind.REMINDER, title="Pills", date=TUESDAY),  # no time
              PlanItem(kind=PlanKind.TASK, title="Shop", date=TUESDAY),
              PlanItem(kind=PlanKind.EVENT, title="All day", date=TUESDAY),
              ev("Done", "16:00", "17:00", done=True)]
    assert find_clashes([base, *others]) == []


def test_a_reminder_with_a_time_clashes_like_an_event():
    pills = PlanItem(kind=PlanKind.REMINDER, title="Pills", date=TUESDAY, start=t("16:15"))
    [c] = find_clashes([ev("Dentist", "16:00", "17:00"), pills])
    assert (c.start, c.end, c.assumed_end) == (t("16:15"), t("17:00"), (pills.id,))


def test_dentist_reminder_and_karate_clash():
    """The user's case: "remind me dentist Tuesday 4pm" is a reminder at 16:00 with no end, so it
    counts as 16:00-17:00 and overlaps karate from 16:30."""
    dentist = parse_plan("remind me dentist Tuesday 4pm", SUNDAY)
    karate = parse_plan("karate tuesday 4:30-6pm", SUNDAY)
    assert (dentist.kind, dentist.title, dentist.end) == (PlanKind.REMINDER, "dentist", None)
    [c] = find_clashes([dentist, karate])
    assert (c.first.title, c.second.title) == ("dentist", "karate")
    assert (c.start, c.end) == (t("16:30"), t("17:00"))


def test_three_way_overlap_gives_every_pair():
    items = [ev("A", "10:00", "12:00"), ev("B", "11:00", "13:00"), ev("C", "11:30", "11:45")]
    pairs = {(c.first.title, c.second.title) for c in find_clashes(items)}
    assert pairs == {("A", "B"), ("A", "C"), ("B", "C")}


# -- store -----------------------------------------------------------------------------


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "ezra.db")
    yield s
    s.close()


def test_round_trip_what_i_entered_is_exactly_what_comes_back(tmp_path):
    item = PlanItem(kind=PlanKind.EVENT, title="Dentist — Dr. Ng (bring card)", date=TUESDAY,
                    start=t("16:00"), end=t("16:45"), source=PlanSource.CLICKER,
                    note="2nd floor")
    s = Store(tmp_path / "ezra.db")
    s.add_plan_item(item)
    s.close()
    back = Store(tmp_path / "ezra.db").get_plan_item(item.id)  # a fresh connection
    assert back == item
    assert (back.title, back.date, back.start, back.end) == (
        "Dentist — Dr. Ng (bring card)", TUESDAY, t("16:00"), t("16:45"))


def test_parsed_item_round_trips_unchanged(store):
    item = parse_plan("remind me I have the dentist on Tuesday at 4 pm", SUNDAY)
    store.add_plan_item(item)
    assert store.get_plan_item(item.id) == item
    assert store.get_plan_item(item.id).end is None


def test_list_by_date_range_sorted_with_undated_last(store):
    late = store.add_plan_item(ev("Late", "18:00"))
    early = store.add_plan_item(ev("Early", "09:00"))
    allday = store.add_plan_item(PlanItem(kind=PlanKind.TASK, title="All day", date=TUESDAY))
    sunday = store.add_plan_item(ev("Sunday", "10:00", date=SUNDAY))
    store.add_plan_item(ev("Far", "10:00", date=dt.date(2027, 1, 1)))
    undated = store.add_plan_item(PlanItem(kind=PlanKind.TASK, title="Whenever"))
    got = store.plan_items(SUNDAY, TUESDAY)
    assert [x.id for x in got] == [sunday.id, allday.id, early.id, late.id, undated.id]
    assert [x.id for x in store.plan_items(TUESDAY, TUESDAY, include_undated=False)] == [
        allday.id, early.id, late.id]


def test_update_validates_and_delete_removes_and_every_change_is_an_event(store):
    item = store.add_plan_item(ev("Gym", "18:00"), text="gym tuesday 6pm")
    done = store.update_plan_item(item.id, done=True, end=t("19:00"))
    assert done.done and done.end == t("19:00") and done.updated_at > item.updated_at
    assert done.created_at == item.created_at
    with pytest.raises(ValueError):
        store.update_plan_item(item.id, end=t("17:00"))  # before the start
    with pytest.raises(ValueError):
        store.update_plan_item(item.id, id="plan_other")
    assert store.get_plan_item(item.id) == done  # the bad changes wrote nothing
    store.delete_plan_item(item.id)
    assert store.get_plan_item(item.id) is None
    with pytest.raises(KeyError):
        store.delete_plan_item(item.id)
    kinds = [(e["kind"], e["data"]["id"]) for e in store.events_after(0)]
    assert kinds == [("plan_added", item.id), ("plan_updated", item.id),
                     ("plan_removed", item.id)]
    assert store.events_after(0)[0]["data"]["text"] == "gym tuesday 6pm"


def test_contract_rejects_nonsense():
    with pytest.raises(ValueError):
        PlanItem(kind=PlanKind.EVENT, title="x", start=t("10:00"))  # time without a date
    with pytest.raises(ValueError):
        PlanItem(kind=PlanKind.TASK, title="x", date=TUESDAY, start=t("10:00"),
                 end=t("11:00"))  # only events end
    with pytest.raises(ValueError):
        PlanItem(kind=PlanKind.TASK, title="  ")
    with pytest.raises(ValueError):
        PlanItem(kind=PlanKind.TASK, title="x", colour="red")  # extra=forbid


def test_add_reports_clashes_but_still_saves(store):
    planner.add_from_text(store, "remind me I have the dentist on Tuesday at 4 pm",
                          today=SUNDAY)
    item, clashes = planner.add_from_text(store, "karate tuesday 4:30-6pm", today=SUNDAY)
    assert store.get_plan_item(item.id) is not None
    [c] = clashes
    assert (c.first.title, c.second.title, c.start, c.end) == (
        "the dentist", "karate", t("16:30"), t("17:00"))
    assert len(planner.upcoming_clashes(store, today=SUNDAY)) == 1
    assert planner.upcoming_clashes(store, today=dt.date(2026, 12, 2)) == []


# -- CLI -------------------------------------------------------------------------------


@pytest.fixture
def cli_db(tmp_path, monkeypatch):
    db = tmp_path / "ezra.db"
    monkeypatch.setattr(core, "open_store", lambda: Store(db))
    monkeypatch.setattr(planner, "local_today", lambda: SUNDAY)
    return db


def test_cli_add_list_clashes_done_rm(cli_db, capsys):
    assert cli.main(["plan", "add", "remind me I have the dentist on Tuesday at 4 pm"]) == 0
    out = capsys.readouterr().out
    assert "Saved event plan_" in out and "the dentist · Tue 1 Dec · 16:00" in out
    dentist_id = out.split("Saved event ")[1].split(":")[0]

    assert cli.main(["plan", "add", "karate", "tuesday", "4:30-6pm"]) == 0
    out = capsys.readouterr().out
    assert "Clash: overlaps the dentist" in out and "16:30–17:00" in out and "assumed 60 min" in out

    assert cli.main(["plan", "add", "buy protein powder"]) == 0
    capsys.readouterr()
    assert cli.main(["plan"]) == 0
    listed = capsys.readouterr().out.splitlines()
    assert len(listed) == 3 and "the dentist" in listed[0] and "⚠ clash" in listed[0]
    assert "buy protein powder · anytime" in listed[2]
    assert cli.main(["plan", "list", "--days", "1"]) == 0
    assert "dentist" not in capsys.readouterr().out  # Tuesday is outside today only

    assert cli.main(["plan", "clashes"]) == 0
    assert "Clash on Tue 1 Dec: the dentist (16:00) and karate (16:30–18:00)" in (
        capsys.readouterr().out)

    assert cli.main(["plan", "done", dentist_id]) == 0
    assert "Done: the dentist" in capsys.readouterr().out
    assert cli.main(["plan", "clashes"]) == 0
    assert "No clashes." in capsys.readouterr().out
    assert cli.main(["plan", "rm", dentist_id]) == 0
    assert cli.main(["plan", "rm", dentist_id]) == cli.EXIT_ERROR
    assert cli.main(["plan", "add", "tomorrow at 4pm"]) == cli.EXIT_ERROR
    assert "Couldn't add that" in capsys.readouterr().err


# -- API -------------------------------------------------------------------------------


@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.setattr(planner, "local_today", lambda: SUNDAY)

    def no_gateway(_store):
        raise AssertionError("the Planner must never open the model gateway")

    app = create_app(open_store=lambda: Store(tmp_path / "ezra.db"), open_gateway=no_gateway)
    return TestClient(app)


def test_api_plan_crud_and_clashes(api):
    assert api.post("/api/plan", json={"text": "dentist tuesday at 4pm"}).status_code == 403
    r = api.post("/api/plan", headers=H,
                 json={"text": "remind me I have the dentist on Tuesday at 4 pm"})
    assert r.status_code == 201 and r.json()["clashes"] == []
    dentist = r.json()["item"]
    assert (dentist["kind"], dentist["title"], dentist["date"], dentist["start"],
            dentist["end"]) == ("event", "the dentist", "2026-12-01", "16:00:00", None)

    r = api.post("/api/plan", headers=H, json={
        "kind": "event", "title": "Karate", "date": "2026-12-01", "start": "16:30",
        "end": "18:00", "source": "clicker"})
    assert r.status_code == 201
    karate = r.json()["item"]
    assert karate["source"] == "clicker"
    [c] = r.json()["clashes"]
    # Same time format as the items' start/end.
    assert (c["start"], c["end"], c["assumed_end"]) == ("16:30:00", "17:00:00",
                                                         [dentist["id"]])

    got = api.get("/api/plan").json()
    assert [x["title"] for x in got["items"]] == ["the dentist", "Karate"]
    assert len(got["clashes"]) == 1
    assert len(api.get("/api/plan/clashes").json()) == 1
    assert api.get("/api/plan", params={"start": "2026-12-02"}).json()["items"] == []

    r = api.patch(f"/api/plan/{dentist['id']}", headers=H, json={"end": "16:30"})
    assert r.status_code == 200 and r.json()["clashes"] == []  # now back to back
    assert api.patch(f"/api/plan/{dentist['id']}", headers=H,
                     json={"end": "15:00"}).status_code == 400
    assert api.patch(f"/api/plan/{dentist['id']}", headers=H,
                     json={"colour": "red"}).status_code == 422
    assert api.patch("/api/plan/plan_nope", headers=H, json={"done": True}).status_code == 404

    assert api.delete(f"/api/plan/{karate['id']}").status_code == 403  # no header
    assert api.delete(f"/api/plan/{karate['id']}", headers=H).status_code == 200
    assert api.delete(f"/api/plan/{karate['id']}", headers=H).status_code == 404
    assert [x["title"] for x in api.get("/api/plan").json()["items"]] == ["the dentist"]


def test_api_plan_rejects_bad_input(api):
    assert api.post("/api/plan", headers=H, json={"text": "at 4pm"}).status_code == 400
    assert api.post("/api/plan", headers=H,
                    json={"text": "gym", "title": "Gym"}).status_code == 400
    assert api.post("/api/plan", headers=H, json={"kind": "task"}).status_code == 400
    assert api.get("/api/plan", params={"days": 0}).status_code == 400
