"""The free quality checks on what Builder and Tester wrote (code_joe/quality.py)."""

from ezra.code_joe.quality import is_test_path, lint_issues, weak_assertions
from ezra.contracts import CommandRun

RUFF_OUT = ("calc.py:1:8: F401 [*] `os` imported but unused\n"
            "old/legacy.py:3:1: E501 Line too long (120 > 100)\n"
            "tests/acceptance/test_calc.py:2:5: F841 Local variable `x` is unused\n"
            "Found 3 errors.\n")


def test_lint_only_counts_files_the_task_changed():
    run = CommandRun(command="ruff", exit_code=1, output_excerpt=RUFF_OUT)
    found = lint_issues(run, ["calc.py", "tests/acceptance/test_calc.py"])
    assert [f.split(":")[0] for f in found] == ["calc.py", "tests/acceptance/test_calc.py"]
    assert lint_issues(CommandRun(command="ruff", exit_code=0, output_excerpt=""), ["a.py"]) == []
    assert is_test_path("tests/acceptance/test_calc.py") and not is_test_path("calc.py")


def test_style_rules_are_not_sent_back_only_bug_like_ones():
    out = ("table.py:3:1: UP035 [*] Import from `collections.abc` instead: `Sequence`\n"
           "core.py:37:5: SIM102 Use a single `if` statement\n"
           "core.py:1:1: E501 Line too long (120 > 100)\n"
           "core.py:9:1: E999 SyntaxError: unexpected indent\n"
           "core.py:12:5: B006 Do not use mutable data structures for argument defaults\n")
    found = lint_issues(CommandRun(command="ruff", exit_code=1, output_excerpt=out),
                        ["table.py", "core.py"])
    assert [f.split(": ")[1].split()[0] for f in found] == ["E999", "B006"]


def test_weak_assertions_are_found_only_in_changed_acceptance_tests(tmp_path):
    acc = tmp_path / "tests" / "acceptance"
    acc.mkdir(parents=True)
    (acc / "test_a.py").write_text(
        "import pytest\n\n\n"
        "def test_ac1_or():\n    assert f(1) == 2 or f(1)\n\n\n"
        "def test_ac2_const():\n    assert True\n\n\n"
        "def test_ac3_nothing():\n    f(1)\n\n\n"
        "def test_ac4_raises():\n    with pytest.raises(ValueError):\n        f(-1)\n\n\n"
        "def test_ac5_good():\n    assert f(1) == 2\n\n\n"
        "def test_ac6_fail_on_purpose():\n    assert False, 'never reached'\n")
    (tmp_path / "tests" / "test_old.py").write_text("def test_x():\n    assert True\n")
    found = weak_assertions(tmp_path, ["tests/acceptance/test_a.py", "tests/test_old.py"])
    assert len(found) == 3
    assert any("test_ac1_or" in f and "or ..." in f for f in found)
    assert any("test_ac2_const" in f for f in found)
    assert any("test_ac3_nothing" in f and "no assert" in f for f in found)
    assert weak_assertions(tmp_path, []) == []
