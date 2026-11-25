import pytest
from minitext.core import title_case


@pytest.mark.parametrize("text, out", [
    ("  the lord of the rings  ", "  The Lord of the Rings  "),
    ("what are you looking at", "What Are You Looking At"),
    ("a tale\tof two\ncities", "A Tale\tof Two\nCities"),
    ("o'neil and the usb", "O'neil and the Usb"),
    ("USB and NASA for all", "USB and NASA for All"),
    ("state-of-the-art design", "State-Of-The-Art Design"),
    ("iPhone in the eU", "IPhone in the EU"),
    ("a", "A"),
    ("of", "Of"),
])
def test_headlines(text, out):
    assert title_case(text) == out
