import pytest
from minitext.csvlite import format_line, parse_line


@pytest.mark.parametrize("line, fields", [
    ('""', [""]),
    ("a,", ["a", ""]),
    (",", ["", ""]),
    ('"a""b",c\r\n', ['a"b', "c"]),
    ('"",x', ["", "x"]),
    ('"x,""y"",z"', ['x,"y",z']),
])
def test_parse_more(line, fields):
    assert parse_line(line) == fields


@pytest.mark.parametrize("line", ['"abc', '"a"b,c', '"a" ,b'])
def test_parse_errors(line):
    with pytest.raises(ValueError):
        parse_line(line)


@pytest.mark.parametrize("field, written", [
    (" x", '" x"'), ("x ", '"x "'), ("a\rb", '"a\rb"'), ('say "hi"', '"say ""hi"""'),
    ("plain", "plain"), (0, "0"), ("", ""),
])
def test_format_quoting_rules(field, written):
    assert format_line([field]) == written


def test_round_trip_awkward_fields():
    fields = ["", " ", ",", '"', 'a""b', " lead", "trail ", "x,y", 3.5, None]
    assert parse_line(format_line(fields)) == [str(f) for f in fields]
