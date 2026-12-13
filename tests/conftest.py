import subprocess
from pathlib import Path

import pytest

from ezra.contracts import (
    AcceptanceCriterion,
    Budget,
    Department,
    DeterministicCheck,
    Severity,
    TaskEnvelope,
    Verification,
)


def crit(cid: str, severity: Severity = Severity.MAJOR,
         verification: Verification = Verification.TEST,
         check: DeterministicCheck | None = None) -> AcceptanceCriterion:
    return AcceptanceCriterion(id=cid, text=f"criterion {cid}", severity=severity,
                               verification=verification, check=check)


def envelope(criteria: list[AcceptanceCriterion], task_id: str = "task_test01") -> TaskEnvelope:
    return TaskEnvelope(task_id=task_id, target_department=Department.CODE_JOE,
                        description="test task", acceptance_criteria=criteria,
                        budget=Budget(task_limit_usd=2.0, daily_limit_usd=10.0))


@pytest.fixture(autouse=True)
def _no_private_standards(tmp_path_factory, monkeypatch):
    """Tests never read the user's real Standards: they point at an empty folder."""
    monkeypatch.setenv("EZRA_STANDARDS_DIR", str(tmp_path_factory.mktemp("no_standards")))


@pytest.fixture(autouse=True)
def _no_private_privacy_list(tmp_path_factory, monkeypatch):
    """Tests never read the user's real no-send list (.ezra/privacy.yaml)."""
    monkeypatch.setenv("EZRA_PRIVACY_FILE",
                       str(tmp_path_factory.mktemp("no_privacy") / "privacy.yaml"))


@pytest.fixture(autouse=True)
def _tests_start_with_memory_off(monkeypatch):
    """config/learning.yaml ships "lessons" (the user switched it on). Tests that don't ask
    for lessons must not trigger the learning calls, so core and experiment see "off"."""
    import ezra.core
    import ezra.experiment
    from ezra.config import load_learning

    def off(*a, **k):
        return load_learning(*a, **k).model_copy(update={"memory": "off"})

    monkeypatch.setattr(ezra.core, "load_learning", off)
    monkeypatch.setattr(ezra.experiment, "load_learning", off)


@pytest.fixture
def git_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "app.py").write_text("x = 1\n")
    (repo / "tests" / "acceptance").mkdir(parents=True)
    (repo / "tests" / "acceptance" / ".gitkeep").write_text("")
    ident = ["-c", "user.name=t", "-c", "user.email=t@t"]
    for cmd in (["init", "-q"], ["add", "-A"], [*ident, "commit", "-q", "-m", "init"]):
        subprocess.run(["git", *cmd], cwd=repo, check=True, capture_output=True)
    return repo


@pytest.fixture(autouse=True)
def _projects_dir(tmp_path, monkeypatch):
    """Ezra's projects folder (~/Ezra/projects on the Mac) goes to a temp folder in tests."""
    from ezra import core, projects
    root = tmp_path / "ezra-projects"
    monkeypatch.setattr(projects, "PROJECTS_DIR", root)
    monkeypatch.setattr(core, "PROJECTS_DIR", root)
    return root


@pytest.fixture(autouse=True)
def _no_google_calendar(monkeypatch):
    """Tests never read the real Google Calendar, even on a Mac that's signed in."""
    from ezra.planner import calendar
    monkeypatch.setattr(calendar, "google_calendar",
                        lambda: calendar.Calendar(lambda: False, lambda lo, hi: []))
