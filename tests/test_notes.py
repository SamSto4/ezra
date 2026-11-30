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
