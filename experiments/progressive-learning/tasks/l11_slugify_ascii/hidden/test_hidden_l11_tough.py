import re

import pytest
from minitext.slug import slugify


@pytest.mark.parametrize("text, slug", [
    ("snake_case_name", "snake-case-name"),
    ("--Hello--World--", "hello-world"),
    ("Version 2.0", "version-2-0"),
    ("I ♥ NY", "i-ny"),
    ("tab\there\nnew", "tab-here-new"),
    ("Crème Brûlée", "creme-brulee"),
])
def test_tricky_inputs(text, slug):
    assert slugify(text) == slug


@pytest.mark.parametrize("text", ["Straße", "x١٢y", "日本 abc", "Ærø"])
def test_only_ascii_letters_digits_and_inner_hyphens(text):
    s = slugify(text)
    assert re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*|", s), s


@pytest.mark.parametrize("text, n, slug", [
    ("hello world foo", 11, "hello-world"),
    ("hello world foo", 8, "hello"),
    ("hello world", 3, "hel"),
    ("ab cd", 3, "ab"),
    ("ab", 10, "ab"),
])
def test_max_length_cuts(text, n, slug):
    assert slugify(text, max_length=n) == slug
