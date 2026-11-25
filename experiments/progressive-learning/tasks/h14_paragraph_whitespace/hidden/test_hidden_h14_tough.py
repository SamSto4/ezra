import pytest
from minitext.core import normalize_whitespace


def _before(text):
    return " ".join(text.split())


@pytest.mark.parametrize("text", ["  a\t b\n\nc  ", " x　y", "", "\r\n\r\n", "a\x0bb\x0cc"])
def test_default_is_unchanged(text):
    assert normalize_whitespace(text) == _before(text)


@pytest.mark.parametrize("text, out", [
    ("a​ b", "a b"), ("﻿hello", "hello"), ("x‍y", "xy"), ("‌", ""),
])
def test_zero_width_removed(text, out):
    assert normalize_whitespace(text) == out


@pytest.mark.parametrize("text, out", [
    ("p1  line\r\n \t \r\np2", "p1 line\n\np2"),
    ("\n\n  one\ntwo\n\n\n\nthree  \n\n", "one two\n\nthree"),
    ("\n \n\t\n", ""),
    ("solo​", "solo"),
    ("a\r\nb\r\n\r\nc", "a b\n\nc"),
])
def test_paragraphs(text, out):
    assert normalize_whitespace(text, keep_paragraphs=True) == out
