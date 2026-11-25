import pytest
from minitext.core import truncate


@pytest.mark.parametrize("text, width, out", [
    ("Hello, world foo", 10, "Hello..."),
    ("a;; b c", 6, "a..."),
    ("a   b c", 6, "a..."),
    ("abcdefghij", 5, "ab..."),
    ("abcdefghij klm", 3, "..."),
    ("exactly ten", 11, "exactly ten"),
    ("one two three", 12, "one two..."),
    ("one, two, three", 14, "one, two..."),
])
def test_cuts(text, width, out):
    assert truncate(text, width) == out
    assert len(truncate(text, width)) <= width


@pytest.mark.parametrize("width, out", [(0, ""), (1, "a"), (2, "ab")])
def test_tiny_widths(width, out):
    assert truncate("abc def", width) == out


def test_never_longer_than_width():
    text = "The quick, brown fox; jumps over the lazy dog."
    for w in range(len(text) + 2):
        assert len(truncate(text, w)) <= w
