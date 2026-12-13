"""Put the user's Standards into the worker prompts, within a token cap.

Standards (D-001, D-013) are one Markdown file each in standards/private/, with YAML
frontmatter. This module reads them, picks the ones that apply to one operation, and renders
a short block that rides the prompt as its own cached system block (like lessons, but kept
apart so the learning experiment's arms still differ by config/learning.yaml only).

- filter: status allowed by config/standards.yaml, and scope: global, or the task's project;
  `applies_to` names the agent (code_joe, builder, tester) or `all`;
- rank: critical, then major, then minor, then id; cut at the token cap, so the least
  important Standards are the first left out (and that is logged);
- render in a fixed order, so the same set gives byte-identical text and caches well.

Guardian never receives this block: the judge stays independent of what the workers were told.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from ezra.config import StandardsConfig, standards_dir
from ezra.store import Store

AGENT_FOR_OPERATION = {"code_joe.plan": "code_joe", "builder.implement": "builder",
                       "tester.write_tests": "tester"}
SEVERITY_ORDER = {"critical": 0, "major": 1, "minor": 2}

HEADER = (
    "## The user's standing rules (Standards)\n"
    "These are the user's own rules for how work should be done. Follow them. If one clearly "
    "conflicts with the task's Acceptance Criteria, the criteria win; say so in your result. "
    "Some are drafts the user confirmed but Guardian has not validated yet.\n")

_FRONT = re.compile(r"\A---\s*\n(?P<yaml>.*?)\n---\s*\n(?P<body>.*)\Z", re.S)
_REQ = re.compile(r"^## Requirement\s*\n(?P<text>.*?)(?=^## |\Z)", re.S | re.M)


@dataclass(frozen=True)
class Standard:
    standard_id: str
    title: str
    severity: str
    status: str
    scope: str
    applies_to: tuple[str, ...]
    project: str | None
    requirement: str

    def line(self) -> str:
        return f"- [{self.standard_id}] ({self.severity}) {self.title}: {self.requirement}"


def estimate_tokens(text: str) -> int:
    return math.ceil(len(text) / 4)


def parse_standard(text: str) -> Standard | None:
    """One Standard file, or None when it isn't one (no frontmatter, missing fields)."""
    m = _FRONT.match(text)
    if not m:
        return None
    try:
        meta = yaml.safe_load(m["yaml"]) or {}
    except yaml.YAMLError:
        return None
    req = _REQ.search(m["body"])
    if not isinstance(meta, dict) or not req or not meta.get("id") or not meta.get("title"):
        return None
    applies = meta.get("applies_to") or ["all"]
    return Standard(
        standard_id=str(meta["id"]), title=str(meta["title"]),
        severity=str(meta.get("severity", "major")), status=str(meta.get("status", "draft")),
        scope=str(meta.get("scope", "global")),
        applies_to=tuple(str(a) for a in applies), project=meta.get("project"),
        requirement=" ".join(req["text"].split()))


def load_standards(directory: Path | None = None) -> list[Standard]:
    directory = directory or standards_dir()
    out = []
    for path in sorted(directory.rglob("*.md")) if directory.is_dir() else []:
        if path.name.upper() == "CHANGELOG.MD":
            continue
        std = parse_standard(path.read_text(encoding="utf-8"))
        if std is not None:
            out.append(std)
    return out


def select_standards(all_standards: list[Standard], operation: str, project: str | None,
                     config: StandardsConfig) -> tuple[list[Standard], list[str]]:
    """The Standards to send for one operation, and the ids left out by the token cap."""
    agent = AGENT_FOR_OPERATION.get(operation)
    if not config.enabled or operation not in config.inject_into or agent is None:
        return [], []
    wanted = [s for s in all_standards
              if s.status in config.include_status
              and (s.scope != "project" or (project and s.project == project))
              and ("all" in s.applies_to or agent in s.applies_to)]
    wanted.sort(key=lambda s: (SEVERITY_ORDER.get(s.severity, 3), s.standard_id))
    chosen, left_out, used = [], [], estimate_tokens(HEADER)
    for std in wanted:
        cost = estimate_tokens(std.line()) + 1
        if used + cost > config.token_cap:
            left_out.append(std.standard_id)
            continue  # a shorter, lower-ranked one may still fit
        chosen.append(std)
        used += cost
    return sorted(chosen, key=lambda s: s.standard_id), left_out


def render(chosen: list[Standard]) -> str:
    return HEADER + "\n".join(s.line() for s in chosen) if chosen else ""


@dataclass
class StandardsProvider:
    """Gives each worker call its Standards block, chosen once per task and operation so every
    turn of an agent loop sends identical text (cache hits) and attribution is exact."""

    store: Store
    config: StandardsConfig
    directory: Path | None = None  # None: the user's standards/private (or the env override)
    _chosen: dict[tuple[str, str], tuple[str, list[str]]] = field(default_factory=dict)

    def for_call(self, task_id: str | None, operation: str) -> tuple[str, list[str]]:
        if task_id is None or not self.config.enabled \
                or operation not in self.config.inject_into:
            return "", []
        key = (task_id, operation)
        if key not in self._chosen:
            found = self.store.get_task(task_id)
            project = Path(found[0].project_ref).name if found and found[0].project_ref else None
            chosen, left_out = select_standards(load_standards(self.directory), operation,
                                                project, self.config)
            text, ids = render(chosen), [s.standard_id for s in chosen]
            if ids or left_out:
                self.store.log_event(task_id, "standards_injected", operation=operation,
                                     standards=ids, left_out=left_out,
                                     est_tokens=estimate_tokens(text))
            self._chosen[key] = (text, ids)
        return self._chosen[key]
