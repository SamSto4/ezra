import pytest
from minitext.core import split_sentences


@pytest.mark.parametrize("text, sentences", [
    ("He said “Hi!” Then he left.", ["He said “Hi!”", "Then he left."]),
    ("Wait... what?! Really.", ["Wait...", "what?!", "Really."]),
    ("Use tools, e.g. hammers. Done.", ["Use tools, e.g. hammers.", "Done."]),
    ("Apples, pears ETC. are fruit.", ["Apples, pears ETC. are fruit."]),
    ("See Prof. X vs. Dr. Y today. Ok", ["See Prof. X vs. Dr. Y today.", "Ok"]),
    ("Version 2.5 is out. Get it!", ["Version 2.5 is out.", "Get it!"]),
    ("(It works.) Next one.", ["(It works.)", "Next one."]),
    ("One.\n\n  Two.\tThree?", ["One.", "Two.", "Three?"]),
    ("hello.World stays", ["hello.World stays"]),
    ("'Quoted.' After", ["'Quoted.'", "After"]),
])
def test_tricky_text(text, sentences):
    assert split_sentences(text) == sentences
