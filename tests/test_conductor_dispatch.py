"""Task 3: a job step can only use the tools its plan lists (checked in code, not by the model)."""

from __future__ import annotations

import pytest
import test_artifact_creator as tac
from fakes import ScriptedClient, message, tool_turn
from test_artifact_creator import CONFIG, calendar_server, guardian, t2

from ezra.artifact_creator import agent as ac
from ezra.artifact_creator.files_server import build_server
from ezra.artifact_creator.hub import McpHub
from ezra.conductor.plan import JobPlan, PlanError, Step, validate_plan
from ezra.config import load_limits, load_routing
from ezra.contracts import Budget, Department, TaskEnvelope
from ezra.gateway import Gateway
from ezra.guardian import actions, artifact_review
from ezra.pricing import load_pricing

world = tac.world  # the fixture, reused as-is


def _plan(dept=Department.ARTIFACT_CREATOR, tools=()):
    step = Step(step_id="s1", brief="b", department=dept, tools=list(tools),
                finish_test="t", budget_usd=1)
    return JobPlan(job_id="job_x", goal="g", budget_usd=2, steps=[step])


def test_code_step_cannot_carry_a_tool_list():
    with pytest.raises(PlanError, match="only artifact_creator"):
        validate_plan(_plan(Department.CODE_JOE, ["files__read_file"]))


def test_tool_outside_known_tools_is_refused_in_the_plan():
    with pytest.raises(PlanError, match="not allowed"):
        validate_plan(_plan(tools=["files__nuke"]), {"files__read_file"})


def _run(world, turns, allowed):
    client = ScriptedClient({ac.SYSTEM: turns, actions.SYSTEM: [guardian()],
                             artifact_review.SYSTEM: [t2()]})
    gw = Gateway(store=world["store"], routing=load_routing(), limits=load_limits(),
                 pricing=load_pricing(), client=client)
    hub = McpHub(CONFIG, {"files": build_server(world["files"]), "cal": calendar_server()})
    env = TaskEnvelope(target_department=Department.ARTIFACT_CREATOR, description="read it",
                       budget=Budget(task_limit_usd=2, daily_limit_usd=10))
    world["store"].save_task(env)
    with hub:
        out = ac.run_artifact_task(world["store"], gw.call, hub, CONFIG, env,
                                   ac.Verifier(CONFIG, hub, world["files"]),
                                   allowed_tools=allowed)
    return out, client, env


def test_model_is_only_shown_the_allowed_tools(world):
    _out, client, _ = _run(world, [message("done")], frozenset({"files__read_file"}))
    shown = [t["name"] for t in client.messages.calls[0]["tools"]]
    assert shown == ["files__read_file"]


def test_tool_outside_allowlist_is_refused_and_logged(world):
    path = str(world["notes"] / "todo.md")
    out, _client, env = _run(world, [
        tool_turn(("files__create_file", {"path": path + ".x", "text": "hi"})),
        message("could not"),
    ], frozenset({"files__read_file"}))
    assert not (world["notes"] / "todo.md.x").exists()           # nothing ran
    assert any("not in this step's tool list" in b for b in out.blocked)
    refused = [e for e in world["store"].events_for_task(env.task_id)
               if e["kind"] == "tool_refused"]
    assert len(refused) == 1


def test_plans_may_name_google_tools_once_you_are_signed_in(monkeypatch):
    from ezra import core
    monkeypatch.setattr(core.GoogleAuth, "connected", lambda self: False)
    assert "google__get_file" not in core._known_tool_names()
    monkeypatch.setattr(core.GoogleAuth, "connected", lambda self: True)
    names = core._known_tool_names()
    assert "google__get_file" in names and "files__read_file" in names
