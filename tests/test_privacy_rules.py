"""No-send rules mean what a person would expect them to mean (findings from the guard review):
settings typos stop Ezra instead of quietly protecting less, folder names and accented names
match, and rules written for a project also cover Code Joe's copy of it."""

import subprocess
import unicodedata

import pytest
import test_artifact_creator as tac
import yaml

from ezra.privacy import PrivacyConfig, PrivacyConfigError, SendGuard, load_privacy_config

world = tac.world
STRIPE_LIKE = "sk_" + "live_" + "abcdefghijkl"  # built in pieces: not a real key


def guard(**kw):
    return SendGuard(PrivacyConfig(**kw))


def _load(tmp_path, mine: str):
    (tmp_path / "mine.yaml").write_text(mine)
    return load_privacy_config(private=tmp_path / "mine.yaml")


def test_one_entry_without_a_dash_counts_as_a_list_of_one(tmp_path):
    c = _load(tmp_path, "no_send_names: taxes.pdf\nno_send_google_ids: 1AbCdEfGhIjKlMnOpQ\n")
    assert "taxes.pdf" in c.no_send_names and c.no_send_google_ids == ["1AbCdEfGhIjKlMnOpQ"]
    assert SendGuard(c).path_reason("/tmp/x/taxes.pdf")
    assert SendGuard(c).path_reason("/tmp/x/t.pdf") is None  # not split into letters


@pytest.mark.parametrize("mine, says", [
    ("no_send_name: [taxes.pdf]\n", "unknown setting 'no_send_name'"),
    ("no_send_names: {a: b}\n", "list of text"),
    ("enabled: maybe\n", "true or false"),
    ("no_send_names: [docs/taxes.pdf]\n", "no_send_paths"),
    ("no_send_paths: [Documents/Taxes]\n", "isn't a full path"),
    ("- just\n- a list\n", "setting: value"),
    ("no_send_names: [a\n", "can't be read"),
])
def test_a_settings_mistake_stops_ezra_with_a_plain_reason(tmp_path, mine, says):
    with pytest.raises(PrivacyConfigError, match=says):
        _load(tmp_path, mine)


def test_home_and_anywhere_folder_entries_are_understood(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    c = _load(tmp_path, yaml.dump({"no_send_paths": ["$HOME/Health/**", "**/Private/**"]}))
    g = SendGuard(c)
    assert g.path_reason(tmp_path / "Health" / "scan.txt")
    assert g.path_reason("/any/where/Private/plan.txt")
    assert g.path_reason("/any/where/Public/plan.txt") is None


def test_a_listed_folder_name_covers_what_is_inside_it():
    g = guard(no_send_names=["Diary"])
    assert g.path_reason("/u/notes/Diary/today.md")
    assert g.path_reason("/u/notes/Diaries/today.md") is None


def test_a_name_with_brackets_matches_as_written():
    assert guard(no_send_names=["Budget [2025].txt"]).path_reason("/u/Budget [2025].txt")


def test_accented_names_match_whichever_way_the_disk_spells_them():
    nfc, nfd = "Médical", unicodedata.normalize("NFD", "Médical")
    assert nfc != nfd
    for rule, on_disk in ((nfc, nfd), (nfd, nfc)):
        assert guard(no_send_names=[rule]).path_reason(f"/u/notes/{on_disk}/bilan.txt")
        assert guard(no_send_paths=[f"/u/notes/{rule}/**"]).path_reason(
            f"/u/notes/{on_disk}/bilan.txt")


def test_templates_stay_visible_unless_you_name_them(tmp_path):
    defaults = SendGuard(load_privacy_config(private=tmp_path / "none.yaml"))
    assert defaults.path_reason("/p/.env.example") is None
    assert defaults.path_reason("/p/.env.local")
    assert guard(no_send_names=[".env.example"]).path_reason("/p/.env.example")


def test_shipped_defaults_cover_common_secret_files(tmp_path):
    g = SendGuard(load_privacy_config(private=tmp_path / "none.yaml"))
    for path in ("/p/.netrc", "/p/.npmrc", "/p/.git-credentials", "/p/id_ecdsa",
                 "/p/prod.tfvars", "/p/service-account-x.json", "~/.kube/config"):
        assert g.path_reason(path), path


def test_a_google_id_is_refused_however_it_is_dressed_up():
    g = guard(no_send_google_ids=["1AbCdEfGhIjKlMnOpQ"])
    for value in ("./1AbCdEfGhIjKlMnOpQ", "1AbCdEfGhIjKlMnOpQ?x=1",
                  "https://docs.google.com/document/d/1AbCdEfGhIjKlMnOpQ/edit"):
        assert g.check_call("google", "read_file", {"file_id": value}), value
    rows = [{"id": "other", "link": "https://docs.google.com/d/1AbCdEfGhIjKlMnOpQ/edit"},
            {"id": "fine", "link": "https://docs.google.com/d/fine/edit"}]
    _, note, data = g.clean_result("google", "search_files", "", rows)
    assert note and [r["id"] for r in data] == ["fine"]


def _repo(path):
    subprocess.run(["git", "init", "-q"], cwd=path, check=True)
    (path / "clients").mkdir()
    (path / "clients" / "contract.md").write_text("PLANTED-CONTRACT")
    (path / "app.py").write_text("x = 1\n")


def test_rules_for_the_project_cover_code_joes_copy_of_it(tmp_path):
    from ezra.code_joe.agents import project_context
    from ezra.code_joe.tools import FileTools
    from ezra.code_joe.workspace import Role
    repo, copy = tmp_path / "proj", tmp_path / "worktrees" / "task_1"
    repo.mkdir()
    copy.mkdir(parents=True)
    _repo(repo)
    _repo(copy)
    g = guard(no_send_paths=[str(repo / "clients") + "/**"]).for_copy(copy, repo)
    ctx = project_context(copy, send_guard=g)
    assert "PLANTED" not in ctx and "x = 1" in ctx
    tools = FileTools(copy, Role.BUILDER, send_guard=g)
    text, is_error = tools.run("read_file", {"path": "clients/contract.md"})
    assert is_error and "PLANTED" not in text
    assert tools.run("read_file", {"path": "app.py"}) == ("x = 1\n", False)


def test_project_context_shows_files_with_accented_names(tmp_path):
    from ezra.code_joe.agents import project_context
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    (tmp_path / "résumé.md").write_text("hello")
    assert "hello" in project_context(tmp_path, send_guard=guard())


# -- what cleaning blanks, and what it leaves alone --------------------------------------------

def test_whole_private_keys_and_labelled_secrets_are_blanked():
    from ezra.learner.privacy import redact
    key = "PRIVATE " + "KEY-----"  # built in pieces: no key-shaped string in the repo
    pem = f"-----BEGIN {key}\nMIIBODY1\nBODY2\n-----END {key}\nafter"
    assert redact(pem) == "[redacted]\nafter"
    for line in ("DB_PASSWORD=hunter2", '"api_key": "abc123"', "client_secret = s3cr3t",
                 "wifi password: correct horse battery", "aws_secret_access_key = AKx/abc"):
        out = redact(line)
        assert not any(v in out for v in ("hunter2", "abc123", "s3cr3t", "horse", "AKx")), out


def test_ordinary_numbers_names_and_words_are_left_alone():
    from ezra.learner.privacy import redact
    for line in ("ISBN 978-0-306-40615-7", "Dates: 2024-01-01 to 2024-02-02", "max_tokens: 100",
                 "shipping: free", "author: A. Writer", "export-20240101123456.csv"):
        assert redact(line) == line
    assert redact("card 4111 1111 1111 1111") == "card [redacted]"  # passes the check digit
    _, note, data = guard().clean_result("files", "list_folder", "",
                                         {"entries": [{"name": "export-4111111111111111.csv"}]})
    assert note is None and data["entries"][0]["name"] == "export-4111111111111111.csv"


def test_password_columns_are_blanked_in_csv_text_and_sheet_rows():
    g = guard()
    _, note, data = g.clean_result("files", "read_file", "",
                                   {"text": "Service,Username,Password\nBank,user1,FAKEpass1\n"})
    assert note and "FAKEpass1" not in data["text"] and "user1" in data["text"]
    rows = [["Service", "Password"], ["Bank", "FAKEpass2"], ["db_password", "FAKEpass3"]]
    _, note, data = g.clean_result("google", "read_range", "", {"values": rows})
    flat = str(data)
    assert note and "FAKEpass2" not in flat and "FAKEpass3" not in flat and "Bank" in flat


def test_a_blanked_spot_can_never_be_written_back():
    g = guard()
    assert "blanked" in g.check_call("files", "write_file", {
        "path": "/u/notes/a.md", "content": "line\npassword: [redacted]\n"})
    assert g.check_call("files", "write_file", {"path": "/u/notes/a.md", "content": "ok"}) is None


def test_a_cleaned_result_is_still_cut_to_the_usual_size():
    from ezra.artifact_creator.hub import MAX_RESULT_CHARS
    big = "password: x\n" + "private paragraph\n" * 20_000
    text, note, _ = guard().clean_result("files", "read_file", "", {"text": big})
    assert note and len(text) < MAX_RESULT_CHARS + 500 and "…(cut)" in text


def test_a_tool_error_is_cleaned_before_the_model_sees_it(world, monkeypatch):
    from fakes import message, tool_turn
    from test_privacy import _run

    from ezra.artifact_creator.hub import McpHub, ToolResult
    monkeypatch.setattr(McpHub, "call", lambda self, s, t, a: ToolResult(
        text="Salary letter 2026.pdf is application/pdf; token: FAKEtok123", is_error=True))
    _out, client, env = _run(world, [tool_turn(("files__read_file",
                                                {"path": str(world["notes"] / "x.md")})),
                                     message("Couldn't read it.")],
                             guard(no_send_title_words=["salary"]))
    sent = str(client.messages.calls)
    assert "Salary letter" not in sent and "FAKEtok123" not in sent


# -- Code Joe's check output and intake's project summary --------------------------------------

def test_check_output_loses_secrets_and_values_from_no_send_files(tmp_path):
    (tmp_path / "credentials.json").write_text('{"client_secret": "PLANTED-ENV-4242"}')
    (tmp_path / "app.py").write_text("x = 1\n")
    out = guard(no_send_names=["credentials*.json"]).scrub(
        "AssertionError: assert {'base_url': 'x', 'client_secret': 'PLANTED-ENV-4242'} == {}\n"
        "E   token = " + STRIPE_LIKE, tmp_path)
    assert "PLANTED-ENV-4242" not in out and STRIPE_LIKE not in out
    assert "AssertionError" in out and "base_url" in out


def test_intake_names_no_send_files_and_never_shows_default_values(tmp_path, monkeypatch):
    from ezra import intake
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    (tmp_path / "private").mkdir()
    (tmp_path / "private" / "bank.py").write_text("def connect(iban='NL00PLANT'):\n    pass\n")
    (tmp_path / "app.py").write_text("def run(n: int = 5, *, pw='PLANTEDPW'):\n    pass\n")
    subprocess.run(["git", "add", "."], cwd=tmp_path, check=True)
    monkeypatch.setattr(intake, "SendGuard",
                        lambda: guard(no_send_paths=[str(tmp_path / "private") + "/**"]))
    summary = intake.project_summary(tmp_path)
    assert "PLANT" not in summary and "def connect" not in summary
    assert "private/bank.py (not shown" in summary and "def run(n: int, *, pw)" in summary


def test_prose_with_commas_and_words_inside_words_are_not_mistaken():
    from ezra.privacy import _blank_csv
    note = "Secret Santa, 2026 plan\nbuy gifts, wrap them\nAnna, socks"
    assert _blank_csv(note) == note
    g = guard(no_send_title_words=["tax"])
    assert g._mentions("syntax guide") is None and g._mentions("Taxes 2025") == "tax"
