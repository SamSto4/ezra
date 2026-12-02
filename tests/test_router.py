"""Ezra router v2 (Stage A4): act and chain routes, run through core.handle."""


import pytest
from fakes import ScriptedClient, message, tool_turn
from test_artifact_creator import CONFIG, calendar_server, guardian, t2
from test_intake import decision

from ezra import cli, core
from ezra.artifact_creator import agent as ac
from ezra.artifact_creator.access import AccessList
from ezra.artifact_creator.files import FileService
from ezra.artifact_creator.files_server import build_server
from ezra.artifact_creator.hub import McpHub
from ezra.contracts import Department, TaskStatus
from ezra.guardian import actions, artifact_review
from ezra.intake import SYSTEM_PROMPT, IntakeDecision, Route, problems_with
from ezra.store import Store

GYM = {"summary": "Gym", "start": "2026-12-01T07:00", "end": "2026-12-01T08:00"}
LUNCH = {**GYM, "summary": "Lunch", "attendees": ["friend@example.com"]}


def act_decision(text="Book gym on Tue 1 Dec 07:00-08:00."):
    return decision("act", task_description=text)


def chain_decision(*steps):
    return decision("chain", steps=[{"route": r, "description": d} for r, d in steps])


@pytest.fixture
def env(tmp_path, monkeypatch, git_repo):
    access = AccessList(tmp_path / "data" / "access.yaml", ezra_roots=(tmp_path / "ezra",))
    files = FileService(access, backup_dir=tmp_path / "data" / "backups")
    cal = calendar_server()
    monkeypatch.setattr(core, "open_files", lambda: files)
    monkeypatch.setattr(core, "open_hub", lambda files, **k: McpHub(
        CONFIG, {"files": build_server(files), "cal": cal}))
    store = Store(tmp_path / "ezra.db")

    def handle(intake_replies, agent_replies=(), guardian_replies=()):
        client = ScriptedClient({SYSTEM_PROMPT: list(intake_replies),
                                 ac.SYSTEM: list(agent_replies),
                                 actions.SYSTEM: list(guardian_replies),
                                 artifact_review.SYSTEM: [t2()] * 4})
        gw = core.open_gateway(store, client)
        return core.handle(store, gw, "the request", project=git_repo)
    return {"handle": handle, "cal": cal, "store": store, "repo": git_repo,
            "tmp": tmp_path}


def test_act_route_runs_artifact_creator_now(env):
    out = env["handle"]([act_decision()],
                        [tool_turn(("cal__create_event", GYM)), message("Booked gym.")],
                        [guardian()])
    assert out.intake.route is Route.ACT
    (step,) = out.steps
    assert step.route == "act" and step.status == "done" and list(env["cal"].events) == ["ev1"]
    saved, status = env["store"].get_task(step.task_id)
    assert saved.target_department is Department.ARTIFACT_CREATOR and status is TaskStatus.DONE


def test_chain_passes_results_forward(env):
    out = env["handle"](
        [chain_decision(("act", "Book gym Tue 07:00."), ("act", "Book lunch Tue 12:00 alone."))],
        [tool_turn(("cal__create_event", GYM)), message("Booked gym, event ev1."),
         tool_turn(("cal__create_event", {**GYM, "summary": "Lunch"})), message("Booked lunch.")],
        [guardian(), guardian()])
    assert [s.status for s in out.steps] == ["done", "done"] and not out.stopped_reason
    second, _ = env["store"].get_task(out.steps[1].task_id)
    assert "Booked gym, event ev1." in second.description
    assert second.parent_task_id == out.intake.request_id


def test_chain_stops_when_a_step_waits_for_you(env):
    out = env["handle"](
        [chain_decision(("act", "Invite my friend to lunch."), ("act", "Add lunch to my notes."))],
        [tool_turn(("cal__create_event", LUNCH)), message("Waiting for your yes.")],
        [guardian()])
    assert len(out.steps) == 1 and out.steps[0].status == "held"
    assert "step 1 ended held" in out.stopped_reason and "Waiting for your yes" in \
        out.steps[0].summary


def test_chain_code_step_that_wont_become_a_task_stops(env):
    out = env["handle"]([chain_decision(("code", "Build it."), ("act", "Note it.")),
                         decision("direct", answer="Which project?")])
    assert out.steps[0].status == "not_started" and "Which project?" in out.steps[0].summary
    assert "step 1" in out.stopped_reason


def test_direct_and_code_routes_unchanged(env):
    assert env["handle"]([decision("direct")]).steps == []
    out = env["handle"]([decision()])
    assert out.intake.route is Route.CODE and out.steps == []


@pytest.mark.parametrize("payload,problem", [
    ({"route": "act"}, "needs a \"task_description\""),
    ({"route": "chain", "steps": [{"route": "act", "description": "x"}]}, "between 2 and 4"),
    ({"route": "direct", "answer": "4", "steps": [{"route": "act", "description": "x"}] * 2},
     "only for route \"chain\""),
])
def test_intake_rules_for_new_routes(payload, problem):
    base = {"answer": "", "task_title": "", "task_description": "", "acceptance_criteria": [],
            "constraints": [], "unsupported_reason": "", "steps": []}
    found = problems_with(IntakeDecision.model_validate({**base, **payload}))
    assert any(problem in f for f in found)


def test_intake_prompt_no_longer_calls_calendars_unsupported():
    unsupported = SYSTEM_PROMPT.split('- "unsupported"')[1]
    assert "calendar" not in unsupported.split("\n\n")[0].lower()
    assert '"act"' in SYSTEM_PROMPT and '"chain"' in SYSTEM_PROMPT


def test_cli_ask_runs_an_act_request(env, monkeypatch, capsys):
    client = ScriptedClient({SYSTEM_PROMPT: [act_decision()],
                             ac.SYSTEM: [tool_turn(("cal__create_event", GYM)),
                                         message("Booked gym.")],
                             actions.SYSTEM: [guardian()],
                             artifact_review.SYSTEM: [t2()]})
    db = env["tmp"] / "cli.db"
    monkeypatch.setattr(core, "open_store", lambda: Store(db))
    real_gw, real_ask = core.open_gateway, core.ask
    monkeypatch.setattr(core, "open_gateway", lambda store: real_gw(store, client))
    monkeypatch.setattr(core, "ask", lambda gw, req: real_ask(gw, req, project=env["repo"]))
    assert cli.main(["ask", "book", "gym"]) == cli.EXIT_OK
    out = capsys.readouterr().out
    assert "Artifact Creator: done" in out and "Booked gym." in out
