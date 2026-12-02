"""Ezra's own projects: ~/Ezra/projects/<name>, one git repo each (roadmap Stage 2).

Code Joe works on a project through its usual per-task git worktrees, exactly as on the
playground; nothing changes about the path guard or Guardian. What's new:
- `new_project` makes the folder and an empty repo Code Joe can start from: a README,
  a .gitignore, tests/acceptance/ (where the Tester's acceptance tests go) and a first
  commit, because worktrees need one.
- `resolve` turns a name into the project's path, refusing names that could escape the
  folder ("..", slashes) and folders that aren't git repos.
- The projects folder is on the file access list by default with write access (see
  artifact_creator.access.AccessList.apply_defaults); you can remove it like any grant.
"""

from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

from ezra.config import PROJECTS_DIR

_NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
_GITIGNORE = """__pycache__/
*.pyc
.venv/
.pytest_cache/
.ruff_cache/
.DS_Store
.env
"""
_PYPROJECT = """[project]
name = "{name}"
version = "0.1.0"
requires-python = ">=3.12"

[tool.pytest.ini_options]
testpaths = ["tests"]
"""


class ProjectError(ValueError):
    """A project name or folder that can't be used, with a readable reason."""


@dataclass(frozen=True)
class Project:
    name: str
    path: Path
    description: str


def slug(name: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", name.strip().lower()).strip("-")[:63]
    if not s or not _NAME.match(s):
        raise ProjectError(f"Can't make a project name from {name!r}; use letters and digits.")
    return s


def _git(path: Path, *args: str) -> None:
    ident = ["-c", "user.name=Ezra", "-c", "user.email=ezra@localhost"]
    subprocess.run(["git", *ident, *args], cwd=path, check=True, capture_output=True,
                   timeout=30)


def new_project(name: str, description: str = "", root: Path | None = None) -> Project:
    root = Path(root or PROJECTS_DIR)
    name = slug(name)
    path = root / name
    if path.exists():
        raise ProjectError(f"A project called {name} already exists at {path}")
    (path / "tests" / "acceptance").mkdir(parents=True)
    (path / "tests" / "acceptance" / ".gitkeep").write_text("")
    (path / "README.md").write_text(f"# {name}\n\n{description.strip() or 'Made by Ezra.'}\n")
    (path / ".gitignore").write_text(_GITIGNORE)
    (path / "pyproject.toml").write_text(_PYPROJECT.format(name=name))
    _git(path, "init", "-q", "-b", "main")
    _git(path, "add", "-A")
    _git(path, "commit", "-q", "-m", "Start the project")
    return Project(name, path, description.strip())


def resolve(name: str, root: Path | None = None) -> Path:
    root = Path(root or PROJECTS_DIR).resolve()
    if not _NAME.match(name):
        raise ProjectError(f"{name!r} isn't a project name (lowercase letters, digits, -)")
    path = (root / name).resolve()
    if path.parent != root:
        raise ProjectError(f"{name!r} is outside the projects folder")
    if not (path / ".git").is_dir():
        raise ProjectError(f"No project called {name}. Make one with: ezra project new {name}")
    return path


def list_projects(root: Path | None = None) -> list[Project]:
    root = Path(root or PROJECTS_DIR)
    if not root.is_dir():
        return []
    out = []
    for p in sorted(root.iterdir()):
        if p.is_dir() and (p / ".git").is_dir() and _NAME.match(p.name):
            readme = p / "README.md"
            lines = readme.read_text(errors="ignore").splitlines()[2:3] if readme.exists() \
                else []
            out.append(Project(p.name, p, lines[0] if lines else ""))
    return out
