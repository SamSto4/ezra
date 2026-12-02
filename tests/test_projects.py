"""Ezra's own projects (~/Ezra/projects, roadmap Stage 2). No model, no network."""

import subprocess

import pytest
from fakes import ScriptedClient
from test_api import H, client  # noqa: F401
from test_code_joe import env, project  # noqa: F401
from test_intake import decision, store  # noqa: F401

from ezra import cli, core, projects
from ezra.artifact_creator.access import AccessError, AccessList, Mode
from ezra.code_joe.workspace import create_worktree
from ezra.intake import SYSTEM_PROMPT


def test_new_project_is_a_repo_code_joe_can_start_from(_projects_dir):
    p = projects.new_project("Habit Tracker", "Tracks habits.")
    assert p.name == "habit-tracker" and p.path == _projects_dir / "habit-tracker"
    log = subprocess.run(["git", "log", "--oneline"], cwd=p.path, capture_output=True,
                         text=True, check=True).stdout
    assert "Start the project" in log
    assert (p.path / "tests" / "acceptance").is_dir()
    assert [x.name for x in projects.list_projects()] == ["habit-tracker"]
    assert projects.list_projects()[0].description == "Tracks habits."
    with pytest.raises(projects.ProjectError):
        projects.new_project("habit tracker")  # same slug: already exists


def test_worktrees_work_in_a_new_project(_projects_dir, tmp_path):
    p = projects.new_project("demo")
    wt = create_worktree(str(p.path), "task_abc123", tmp_path / "wts")
    assert (wt.path / "README.md").exists()


@pytest.mark.parametrize("name", ["..", "../x", "a/b", "", "Has Space", "-x"])
def test_resolve_refuses_names_that_could_escape(name, _projects_dir):
    with pytest.raises(projects.ProjectError):
        projects.resolve(name)


def test_resolve_needs_a_git_repo(_projects_dir):
    (_projects_dir / "plain").mkdir(parents=True)
    with pytest.raises(projects.ProjectError, match="No project"):
        projects.resolve("plain")
    p = projects.new_project("real")
    assert projects.resolve("real") == p.path.resolve()


def test_projects_folder_is_granted_once_and_stays_removed(tmp_path):
    folder = tmp_path / "home" / "Ezra" / "projects"
    access = AccessList(tmp_path / "data" / "access.yaml", ezra_roots=(tmp_path / "ezra",))
    g = access.apply_default(folder)
    assert g is not None and g.mode is Mode.WRITE and folder.is_dir()
    assert access.check(folder / "x" / "a.py", write=True)
    access.remove(folder)
    again = AccessList(access.path, ezra_roots=access.ezra_roots)
    assert again.apply_default(folder) is None  # you removed it: it stays removed
    with pytest.raises(AccessError):
        again.check(folder / "a.py")


def test_ask_with_project_gives_code_joe_that_repo(store, _projects_dir, monkeypatch):  # noqa: F811
    p = projects.new_project("notes-app")
    fake = ScriptedClient({SYSTEM_PROMPT: [decision("code")]})
    out = core.handle(store, core.open_gateway(store, fake), "add a word counter",
                      project=projects.resolve("notes-app"), learn=False)
    assert out.intake.envelope.project_ref == str(p.path.resolve())


def test_cli_project_new_and_list(_projects_dir, capsys):
    assert cli.main(["project", "new", "Budget", "--about", "Money in, money out."]) == 0
    assert cli.main(["project"]) == 0
    assert "budget" in capsys.readouterr().out
    assert cli.main(["project", "new", "budget"]) != 0
    assert cli.main(["ask", "--project", "nope", "hi"]) != 0


def test_api_projects(client, _projects_dir):  # noqa: F811
    c, _, _ = client
    assert c.get("/api/projects").json() == []
    assert c.post("/api/projects", json={"name": "x"}).status_code == 403  # header needed
    made = c.post("/api/projects", headers=H, json={"name": "Garden Log"}).json()
    assert made["name"] == "garden-log"
    assert [p["name"] for p in c.get("/api/projects").json()] == ["garden-log"]
    assert c.post("/api/projects", headers=H, json={"name": "!!"}).status_code == 400
