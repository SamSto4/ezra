import pytest
from minitext.core import word_count


@pytest.mark.parametrize("text, n", [
    ("snake_case", 2),
    ("rock’n’roll and don't", 3),
    ("1,000.50 dollars", 2),
    ("- - ... & \U0001f600", 0),
    ("a b c", 3),
    ("日本語 テキスト", 2),
    ("'quoted' end.", 2),
    ("e-mail, re-use", 2),
    ("3.5.2 release", 2),
    ("x - y", 2),
    ("end-", 1),
])
def test_reader_counts(text, n):
    assert word_count(text) == n
