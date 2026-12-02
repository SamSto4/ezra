"""Notes (Ezra Studio): contract, store, API. No model, no network."""

import pytest
from fastapi.testclient import TestClient

from ezra.api import create_app
from ezra.contracts import Note, PlanSource
from ezra.store import Store

H = {"X-Ezra-Client": "test"}


def test_note_round_trip_and_events(tmp_path):
    text = "Ideas:\n- ask Dr. Ng about the éclair diet \U0001f969\n  (indented line)  "
    note = Note(title="Dentist questions", text=text, source=PlanSource.CLICKER)
    s = Store(tmp_path / "ezra.db")
    s.add_note(note)
    s.close()
    s = Store(tmp_path / "ezra.db")
    assert s.get_note(note.id) == note and s.get_note(note.id).text == text
    second = s.add_note(Note(text="later"))
    assert [n.id for n in s.notes()] == [second.id, note.id]  # newest first
    s.delete_note(note.id)
    assert s.get_note(note.id) is None
    with pytest.raises(KeyError):
        s.delete_note(note.id)
    assert [e["kind"] for e in s.events_after(0)] == ["note_added", "note_added", "note_removed"]


def test_note_contract_rejects_blank_and_extra_fields():
    with pytest.raises(ValueError):
        Note(text="   ")
    with pytest.raises(ValueError):
        Note(text="x", colour="red")


@pytest.fixture
def api(tmp_path):
    def no_gateway(_store):
        raise AssertionError("notes must never open the model gateway")

    return TestClient(create_app(open_store=lambda: Store(tmp_path / "ezra.db"),
                                 open_gateway=no_gateway))


def test_api_notes(api):
    assert api.post("/api/notes", json={"text": "hi"}).status_code == 403  # no header
    r = api.post("/api/notes", headers=H, json={"text": "  Buy  <b>milk</b>  ", "title": "Shop"})
    assert r.status_code == 201
    note = r.json()
    assert note["text"] == "  Buy  <b>milk</b>  " and note["title"] == "Shop"
    assert [n["id"] for n in api.get("/api/notes").json()] == [note["id"]]
    assert api.post("/api/notes", headers=H, json={"text": " "}).status_code == 400
    assert api.post("/api/notes", headers=H, json={"text": "x", "x": 1}).status_code == 422
    assert api.delete(f"/api/notes/{note['id']}", headers=H).status_code == 200
    assert api.delete(f"/api/notes/{note['id']}", headers=H).status_code == 404
    assert api.get("/api/notes").json() == []


def test_every_response_carries_a_strict_csp(api):
    r = api.get("/api/notes")
    csp = r.headers["content-security-policy"]
    assert "default-src 'self'" in csp and "script-src 'self'" in csp
    assert "unsafe-inline" not in csp and "http" not in csp
    assert r.headers["x-content-type-options"] == "nosniff"


# -- importing the notch app's old daily note files -----------------------------------------

from datetime import UTC, datetime, timedelta, timezone  # noqa: E402

from ezra.notes_import import parse_day_file, read_folder  # noqa: E402

TZ = timezone(timedelta(hours=2))
DAY = "# Ezra notes 2026-11-10\n\n- 09:41 — call the dentist about Tuesday\n" \
      "- 9:05 - hand-edited line \U0001f969\nnot a note\n- 25:00 — bad hour\n- 10:00 —   \n"


def test_parse_day_file_reads_note_lines_only():
    notes = parse_day_file("2026-11-10.md", DAY, TZ)
    assert [n.text for n in notes] == ["call the dentist about Tuesday",
                                       "hand-edited line \U0001f969"]
    assert notes[0].saved_at == datetime(2026, 11, 10, 9, 41, tzinfo=TZ)
    assert parse_day_file("notes.md", DAY, TZ) == []
    assert parse_day_file("2026-13-40.md", DAY, TZ) == []


def test_read_folder_skips_other_files(tmp_path):
    (tmp_path / "2026-11-10.md").write_text(DAY, encoding="utf-8")
    (tmp_path / "2026-11-09.md").write_text("- 08:00 — earlier\n", encoding="utf-8")
    (tmp_path / "readme.txt").write_text("- 08:00 — not read\n")
    (tmp_path / "2026-11-11.md").write_bytes(b"\xff\xfe broken")
    assert [n.text for n in read_folder(tmp_path, TZ)][0] == "earlier"
    assert len(read_folder(tmp_path, TZ)) == 3


def test_import_is_repeatable_and_keeps_times(tmp_path):
    s = Store(tmp_path / "ezra.db")
    at = datetime(2026, 11, 10, 9, 41, 30, tzinfo=TZ)
    items = [("call the dentist", at), ("Call the dentist ", at + timedelta(seconds=10)),
             ("other", at), ("  ", at)]
    assert s.import_notes(items) == (2, 2)  # same words same minute, and blank, are skipped
    assert s.import_notes(items) == (0, 4)  # second run adds nothing
    n = s.notes()[-1]
    assert n.source == PlanSource.CLICKER and n.created_at == at.astimezone(UTC)
    s.add_note(Note(text="call the dentist"))  # same words, different minute: kept
    assert s.import_notes([("call the dentist", at)]) == (0, 1)
    kinds = [e["kind"] for e in s.events_after(0)]
    assert kinds.count("notes_imported") == 1


def test_api_notes_import(api):
    body = {"notes": [{"text": "a", "saved_at": "2026-11-10T09:41:00+02:00"},
                      {"text": "b", "saved_at": "2026-11-10T09:42:00+02:00"}]}
    assert api.post("/api/notes/import", json=body).status_code == 403  # no header
    assert api.post("/api/notes/import", headers=H, json=body).json() == {"added": 2,
                                                                          "skipped": 0}
    assert api.post("/api/notes/import", headers=H, json=body).json() == {"added": 0,
                                                                          "skipped": 2}
    assert {n["text"] for n in api.get("/api/notes").json()} == {"a", "b"}
    naive = {"notes": [{"text": "c", "saved_at": "2026-11-10T09:41:00"}]}
    assert api.post("/api/notes/import", headers=H, json=naive).status_code == 400
    long = {"notes": [{"text": "x" * 4001, "saved_at": "2026-11-10T09:41:00Z"}]}
    assert api.post("/api/notes/import", headers=H, json=long).status_code == 400
    extra = {"notes": [{"text": "c", "saved_at": "2026-11-10T09:41:00Z", "id": "x"}]}
    assert api.post("/api/notes/import", headers=H, json=extra).status_code == 422


def test_cli_notes_import(tmp_path, monkeypatch, capsys):
    from ezra import cli, core

    (tmp_path / "notes").mkdir()
    (tmp_path / "notes" / "2026-11-10.md").write_text(DAY, encoding="utf-8")
    monkeypatch.setattr(core, "open_store", lambda: Store(tmp_path / "ezra.db"))
    assert cli.main(["notes", "import", str(tmp_path / "notes")]) == 0
    assert "added 2" in capsys.readouterr().out
    assert cli.main(["notes", "import", str(tmp_path / "notes")]) == 0
    assert "added 0, skipped 2" in capsys.readouterr().out
    assert cli.main(["notes"]) == 0
    assert "call the dentist" in capsys.readouterr().out
    assert (tmp_path / "notes" / "2026-11-10.md").read_text(encoding="utf-8") == DAY
