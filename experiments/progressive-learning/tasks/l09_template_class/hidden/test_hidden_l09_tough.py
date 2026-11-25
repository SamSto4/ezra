import types

import pytest
from minitext.template import Template, render


def test_escapes_next_to_fields():
    assert Template("{{{a}}}").render({"a": 1}) == "{1}"
    assert render("}}{{", {}) == "}{"


def test_escaped_names_are_not_fields():
    assert Template("{{x}} {y} {{z}} {y}").fields == ["y"]


def test_mixed_dict_and_object_lookup():
    obj = types.SimpleNamespace(c={"d": types.SimpleNamespace(e="deep")})
    assert Template("{a.b.c.d.e}").render({"a": {"b": obj}}) == "deep"


def test_missing_middle_name_reports_the_whole_field():
    with pytest.raises(KeyError) as err:
        Template("{user.address.city}").render({"user": {"name": "x"}})
    assert "user.address.city" in str(err.value)


@pytest.mark.parametrize("text", ["{a", "a}", "x } y", "{{a}"])
def test_unmatched_braces_fail_when_created(text):
    with pytest.raises(ValueError):
        Template(text)


def test_template_is_reusable_with_values_that_contain_braces():
    t = Template("<{v}>")
    assert t.render({"v": "{x}"}) == "<{x}>"
    assert t.render({"v": 2}) == "<2>"
