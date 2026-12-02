"""Stage D: scheduled workflows and Ezra's local API for Clicker."""

import json
import threading
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

import pytest
from fakes import ScriptedClient
from test_intake import decision

from ezra import cli, core
from ezra.autonomy import api as api_mod
from ezra.autonomy.schedules import ScheduleError, Scheduler, launchd_plist, next_after
from ezra.intake import SYSTEM_PROMPT
from ezra.learner.memory import Category, Memory
from ezra.store import Store

TZ = timezone(timedelta(hours=2))
MON_9 = datetime(2026, 11, 23, 9, 0, tzinfo=TZ)  # a Monday


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "ezra.db")
    yield s
    s.close()


# ---- schedule specs -------------------------------------------------------------------

@pytest.mark.parametrize("spec,expected", [
    ("daily 08:00", datetime(2026, 11, 24, 8, 0, tzinfo=TZ)),
    ("daily 10:30", datetime(2026, 11, 23, 10, 30, tzinfo=TZ)),
    ("weekdays 18:30", datetime(2026, 11, 23, 18, 30, tzinfo=TZ)),
    ("weekly mon 09:00", datetime(2026, 11, 30, 9, 0, tzinfo=TZ)),
    ("every 2 hours", MON_9 + timedelta(hours=2)),
    ("every 30 minutes", MON_9 + timedelta(minutes=30)),
])
def test_next_run_times(spec, expected):
    assert next_after(spec, MON_9) == expected


def test_weekdays_skip_the_weekend():
    fri_evening = datetime(2026, 11, 27, 19, 0, tzinfo=TZ)
    assert next_after("weekdays 08:00", fri_evening).weekday() == 0


@pytest.mark.parametrize("spec", ["every 5 minutes", "daily 25:00", "sometimes", "weekly x 1:00"])
def test_bad_specs_are_refused(spec):
    with pytest.raises(ScheduleError):
        next_after(spec, MON_9)


# ---- the scheduler --------------------------------------------------------------------

def test_tick_runs_due_jobs_once_and_moves_them_on(store):
    clock = [MON_9]
    sch = Scheduler(store, now=lambda: clock[0])
    s = sch.add("daily 10:00", "summary")
    assert sch.tick(lambda job: "x") == []        # not due yet
    clock[0] = MON_9 + timedelta(days=3)          # the Mac slept through 3 runs
    ran = []
    sch.tick(lambda job: ran.append(job) or "done")
    assert ran == ["summary"]                     # runs once, not three times
    assert sch.get(s.schedule_id).next_run.startswith("2026-11-26T10:00")
    assert sch.runs(s.schedule_id)[0]["ok"] == 1


def test_three_failures_pause_a_schedule(store):
    clock = [MON_9]
    sch = Scheduler(store, now=lambda: clock[0])
    s = sch.add("every 1 hours", "do something")

    def boom(job):
        raise RuntimeError("no network")
    for _ in range(3):
        clock[0] += timedelta(hours=1, minutes=1)
        sch.tick(boom)
    paused = sch.get(s.schedule_id)
    assert not paused.enabled and paused.failures == 3
    assert "no network" in sch.runs(s.schedule_id)[0]["result"]
    assert sch.set_enabled(s.schedule_id, True).enabled


def test_scheduled_request_goes_through_ezra_but_isnt_logged_as_a_new_message(
        store, git_repo, monkeypatch):
    client = ScriptedClient({SYSTEM_PROMPT: [decision("direct")]})
    gw = core.open_gateway(store, client)
    real_ask = core.ask
    monkeypatch.setattr(core, "ask", lambda g, r, **kw: real_ask(g, r, project=git_repo))
    assert core.run_scheduled_job(store, gw, "what's 2+2") == "4"
    assert Memory(store).pending_count() == 0


def test_launchd_plist_is_escaped():
    xml = launchd_plist("/Users/x/Ezra A.I./.venv/bin/ezra", "/Users/x/Ezra A.I.", "/tmp/l")
    assert "&amp;&amp;" in xml and "'/Users/x/Ezra A.I.'" in xml and "<integer>300" in xml


def test_cli_schedule(tmp_path, monkeypatch, capsys):
    db = tmp_path / "cli.db"
    monkeypatch.setattr(core, "open_store", lambda: Store(db))
    assert cli.main(["schedule", "add", "daily 08:00", "summary"]) == 0
    sid = capsys.readouterr().out.split()[1].rstrip(":")
    assert cli.main(["schedule"]) == 0 and sid in capsys.readouterr().out
    assert cli.main(["schedule", "pause", sid]) == 0
    assert cli.main(["schedule", "add", "hourly", "x"]) == cli.EXIT_ERROR
    assert cli.main(["schedule", "remove", sid]) == 0


# ---- the local API --------------------------------------------------------------------

@pytest.fixture
def server(tmp_path):
    db = tmp_path / "api.db"
    Memory(Store(db)).add("Uses Opus for planning.", Category.TOOL)
    token = api_mod.load_or_create_token(tmp_path / "api_token")
    routes = api_mod.build_routes(lambda: Store(db), lambda store: None)
    srv = api_mod.make_server(0, token, routes)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{srv.server_port}", token, db
    srv.shutdown()
    srv.server_close()


def req(url, path, token, body=None, method=None):
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(url + path, data=data, method=method or ("POST" if data else "GET"),
                               headers={"Authorization": f"Bearer {token}",
                                        "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(r, timeout=5) as resp:
            return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def test_api_needs_the_token(server):
    url, token, _ = server
    assert req(url, "/health", "wrong")[0] == 401
    assert req(url, "/health", token) == (200, {"ok": True})


def test_api_context_learn_and_memory(server):
    url, token, db = server
    status, body = req(url, "/context", token, {"message": "which model for planning?"})
    assert status == 200 and "Opus" in body["context"]
    assert req(url, "/learn", token, {"text": "I switched to Haiku for chat"})[0] == 200
    assert req(url, "/learn", token, {"text": "screen stuff", "channel": "screen"})[0] == 200
    assert [o.text for o in Memory(Store(db)).pending()] == ["I switched to Haiku for chat"]
    facts = req(url, "/memory", token)[1]["facts"]
    assert facts[0]["text"] == "Uses Opus for planning."


def test_api_rejects_bad_input(server):
    url, token, _ = server
    assert req(url, "/context", token, {"message": ""})[0] == 400
    assert req(url, "/nope", token)[0] == 404
    assert req(url, "/approve", token, {"approval_id": "apr_x", "yes": True})[0] == 404
    assert req(url, "/approvals", token) == (200, {"approvals": []})
    assert req(url, "/usage", token) == (200, {"models": []})


def test_token_file_is_private(tmp_path):
    t = api_mod.load_or_create_token(tmp_path / "tok")
    assert api_mod.load_or_create_token(tmp_path / "tok") == t
    assert ((tmp_path / "tok").stat().st_mode & 0o777) == 0o600
