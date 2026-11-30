"""Two free, deterministic quality checks on what Builder and Tester wrote. No model is involved.

They come from lessons the learner kept relearning in the progressive-learning pilots:
- **Lint before finishing.** Builder and Tester have file tools only, so they never see ruff.
  Lint findings in the files a task changed are now treated like a failing check and sent back
  to whoever wrote the file, instead of being left for Guardian to report.
- **Assertions that can fail.** An acceptance test like ``assert f(x) == 4 or f(x)`` passes for
  almost any answer. Such asserts, constant asserts and tests with no assert at all are sent
  back to Tester.

Both only ever look at files the task changed, so a project's old lint debt never blocks a task.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

from ezra.code_joe.workspace import ACCEPTANCE_TEST_DIR
from ezra.contracts import CommandRun

# ruff --output-format concise: "path/to/file.py:12:5: F401 [*] `os` imported but unused"
_RUFF_LINE = re.compile(r"^(?P<path>[^:\n]+\.pyi?):\d+:\d+: (?P<code>[A-Z]+)(?P<num>\d+)")

# Only rule families that point at likely bugs are sent back. Style rules (UP, SIM, PIE, TRY ...)
# are left for Guardian to weigh against the task: in pilot 4, ruff's UP035 ("import from
# collections.abc") was sent back as a must-fix while the task's own criterion said to import from
# typing, and the two rules fought until the task escalated.
_BLOCKING = {"F", "B"}
_BLOCKING_E = "E9"  # syntax/IO errors only, not layout


def _blocking(code: str, num: str) -> bool:
    return code in _BLOCKING or (code == "E" and (code + num).startswith(_BLOCKING_E))


def lint_issues(ruff_run: CommandRun, changed: list[str]) -> list[str]:
    """Bug-like ruff findings (see _BLOCKING) in files this task changed, one line each."""
    if ruff_run.exit_code in (0, None):
        return []
    wanted = {Path(p).as_posix() for p in changed}
    out = []
    for line in ruff_run.output_excerpt.splitlines():
        m = _RUFF_LINE.match(line.strip())
        if (m and _blocking(m["code"], m["num"])
                and Path(m["path"]).as_posix().removeprefix("./") in wanted):
            out.append(line.strip())
    return out


def is_test_path(path: str) -> bool:
    return Path(path).as_posix().startswith("tests/")


def _raises(node: ast.AST) -> bool:
    """A pytest.raises / assertRaises call anywhere in the node counts as a check."""
    for n in ast.walk(node):
        if isinstance(n, ast.Call):
            f = n.func
            name = f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", "")
            if name in ("raises", "assertRaises", "warns"):
                return True
    return False


def weak_assertions(root: Path, changed: list[str]) -> list[str]:
    """Acceptance-test problems that let a wrong implementation pass."""
    out = []
    for rel in changed:
        p = Path(rel).as_posix()
        if not (p.startswith(ACCEPTANCE_TEST_DIR + "/") and p.endswith(".py")):
            continue
        path = Path(root) / rel
        if not path.is_file():
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except (SyntaxError, UnicodeDecodeError):
            continue  # pytest reports these already
        for fn in ast.walk(tree):
            if not (isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef))
                    and fn.name.startswith("test")):
                continue
            asserts = [n for n in ast.walk(fn) if isinstance(n, ast.Assert)]
            if not asserts and not _raises(fn):
                out.append(f"{p}:{fn.lineno}: {fn.name} has no assert, so it can never fail")
            for a in asserts:
                if isinstance(a.test, ast.BoolOp) and isinstance(a.test.op, ast.Or):
                    out.append(f"{p}:{a.lineno}: `assert ... or ...` in {fn.name} passes if "
                               "any part is true; assert the exact expected value")
                elif isinstance(a.test, ast.Constant) and a.test.value:
                    out.append(f"{p}:{a.lineno}: `assert {a.test.value!r}` in {fn.name} "
                               "checks nothing")
    return out
