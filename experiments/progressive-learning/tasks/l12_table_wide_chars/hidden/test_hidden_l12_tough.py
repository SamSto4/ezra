from minitext.table import format_table


def test_wide_header_and_fullwidth_cells():
    out = format_table([["Ａ", 1]], ["名前", "n"])
    assert out == "名前  n\n----  -\nＡ    1"


def test_combining_marks_in_both_columns():
    cafe = "café"
    out = format_table([[cafe, cafe], ["x", "y"]], ["a", "b"])
    lines = out.split("\n")
    assert lines[1] == "----  ----"
    assert lines[2] == cafe + "  " + cafe
    assert lines[3] == "x     y"


def test_mixed_wide_and_combining_in_one_cell():
    cell = "日é"  # 2 + 1 display columns
    out = format_table([[cell, "z"]], ["h", "k"])
    assert out.split("\n")[1] == "---  -"
    assert out.split("\n")[2] == cell + "  z"
