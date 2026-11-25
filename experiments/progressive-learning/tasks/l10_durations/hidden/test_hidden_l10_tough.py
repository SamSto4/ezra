import pytest
from minitext.duration import format_duration, parse_duration


@pytest.mark.parametrize("text, secs", [
    ("1H 30M", 5400), ("1d 0h", 86400), ("0.5m", 30), ("0.4s", 0), ("1.6s", 2),
    ("2d3h4m5s", 2 * 86400 + 3 * 3600 + 4 * 60 + 5), ("  10m  ", 600), ("100s", 100),
])
def test_more_valid_durations(text, secs):
    assert parse_duration(text) == secs


@pytest.mark.parametrize("text", [
    "1", "h", "1h1h", "30m1h", "1s1m", "-1h", "1x", "1h-30m", "1h,30m", "   ", "1.2.3h", "h1",
])
def test_more_invalid_durations(text):
    with pytest.raises(ValueError):
        parse_duration(text)


@pytest.mark.parametrize("secs, text", [
    (2 * 86400 + 1, "2d1s"), (3600, "1h"), (59, "59s"), (86399, "23h59m59s"),
    (90061, "1d1h1m1s"),
])
def test_more_canonical_forms(secs, text):
    assert format_duration(secs) == text


def test_round_trip_on_large_values():
    for n in (10**7, 10**7 + 61, 999_999_999):
        assert parse_duration(format_duration(n)) == n
