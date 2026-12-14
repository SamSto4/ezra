"""ezra-google: Ezra's own Google MCP server over the normal REST APIs (no network in tests)."""

import json

import anyio
import httpx2
import pytest
from mcp.client.client import Client

from ezra.artifact_creator.google_server import GoogleApi, GoogleApiError, build_server

SHEET_MIME = "application/vnd.google-apps.spreadsheet"

DOC = "application/vnd.google-apps.document"


class FakeGoogle:
    """Just enough of Drive, Docs, Sheets and Calendar, recording every request."""

    def __init__(self):
        self.requests = []
        self.events = {}
        self.doc_text = "Spec\nShip v1 on Friday\n"

    def __call__(self, req: httpx2.Request) -> httpx2.Response:
        body = json.loads(req.content) if req.content else None
        self.requests.append((req.method, req.url.path, dict(req.url.params), body,
                              req.headers.get("authorization")))
        p, m = req.url.path, req.method
        if p.endswith("/files") and m == "GET":
            return httpx2.Response(200, json={"files": [{"id": "d1", "name": "Spec",
                                                         "mimeType": DOC}]})
        if p.endswith("/files/d1/export"):
            return httpx2.Response(200, text=self.doc_text)
        if p.endswith("/files/d1") or p.endswith("/files/new1"):
            return httpx2.Response(200, json={"id": p.rsplit("/", 1)[1], "name": "Spec",
                                              "mimeType": DOC})
        if p.endswith("/files/s1"):
            return httpx2.Response(200, json={"id": "s1", "name": "Budget", "parents": ["f1"],
                                              "mimeType": SHEET_MIME})
        if p.endswith("/files/img"):
            return httpx2.Response(200, json={"id": "img", "name": "a.png",
                                              "mimeType": "image/png"})
        if p.endswith("/documents") and m == "POST":
            return httpx2.Response(200, json={"documentId": "new1"})
        if ":batchUpdate" in p:
            reqs = body["requests"][0]
            if "replaceAllText" in reqs:
                return httpx2.Response(200, json={"replies": [{"replaceAllText":
                                                               {"occurrencesChanged": 1}}]})
            return httpx2.Response(200, json={})
        if p.endswith("/documents/d1"):
            return httpx2.Response(200, json={"body": {"content": [{"endIndex": 1},
                                                                   {"endIndex": 25}]}})
        if "/values/" in p and m == "GET":
            return httpx2.Response(200, json={"range": "Sheet1!A1:B2", "values": [["a", "1"]]})
        if "/values/" in p and m == "PUT":
            return httpx2.Response(200, json={"updatedRange": "Sheet1!A1:B1", "updatedCells": 2})
        if p.endswith(":append"):
            return httpx2.Response(200, json={"updates": {"updatedRange": "Sheet1!A3:B3",
                                                          "updatedRows": 1}})
        if p.endswith("/events") and m == "POST":
            eid = f"e{len(self.events) + 1}"
            self.events[eid] = {"id": eid, "status": "confirmed", **body}
            return httpx2.Response(200, json=self.events[eid])
        if "/events/" in p:
            eid = p.rsplit("/", 1)[1]
            if m == "DELETE":
                self.events[eid]["status"] = "cancelled"
                return httpx2.Response(204)
            if eid not in self.events:
                return httpx2.Response(404, json={"error": {"message": "Not Found"}})
            if m == "PATCH":
                self.events[eid].update(body)
            return httpx2.Response(200, json=self.events[eid])
        if p.endswith("/events"):
            return httpx2.Response(200, json={"items": list(self.events.values())})
        return httpx2.Response(404, json={"error": {"message": f"no route {m} {p}"}})


@pytest.fixture
def google():
    fake = FakeGoogle()
    api = GoogleApi(lambda: "tok", http=httpx2.Client(transport=httpx2.MockTransport(fake)))
    return fake, api


def call(api, name, args):
    async def go():
        async with Client(build_server(api)) as c:
            return await c.call_tool(name, args)
    res = anyio.run(go)
    return res.is_error, (json.loads(res.content[0].text) if not res.is_error
                          else res.content[0].text)


def test_every_request_carries_the_token(google):
    fake, api = google
    api.search_files("Spec")
    assert fake.requests[0][4] == "Bearer tok"


def test_search_escapes_quotes(google):
    fake, api = google
    api.search_files("Kim's notes")
    assert "Kim\\'s notes" in fake.requests[0][2]["q"] and "trashed = false" in \
        fake.requests[0][2]["q"]


def test_read_exports_google_docs_to_text(google):
    _, api = google
    err, data = call(api, "read_file", {"file_id": "d1"})
    assert not err and data["text"].startswith("Spec") and data["name"] == "Spec"


def test_binary_files_are_refused(google):
    _, api = google
    with pytest.raises(GoogleApiError, match="only text-like"):
        api.read_file("img")


def test_create_doc_inserts_text(google):
    fake, api = google
    err, data = call(api, "create_doc", {"title": "Notes", "text": "hello"})
    assert data == {"id": "new1", "title": "Notes", "action": "create_doc"}
    assert fake.requests[-1][3]["requests"][0]["insertText"]["text"] == "hello"


def test_append_goes_before_the_final_newline(google):
    fake, api = google
    api.append_to_doc("d1", "more")
    assert fake.requests[-1][3]["requests"][0]["insertText"]["location"]["index"] == 24


def test_replace_needs_exactly_one_match(google):
    fake, api = google
    assert api.replace_in_doc("d1", "Friday", "Monday")["occurrences"] == 1
    with pytest.raises(GoogleApiError, match="found 0 times"):
        api.replace_in_doc("d1", "Sunday", "Monday")


def test_sheets_read_update_append(google):
    _, api = google
    got = api.read_range("s1", "Sheet1!A1:B2")
    assert got["values"] == [["a", "1"]] and got["name"] == "Budget"  # the guard sees the title
    assert api.update_range("s1", "Sheet1!A1:B1", [["x", "2"]])["cells"] == 2
    assert api.append_rows("s1", "Sheet1!A:B", [["y", "3"]])["rows"] == 1


def test_own_event_sends_no_invites_guests_get_them(google):
    fake, api = google
    err, own = call(api, "create_event", {"summary": "Gym", "start": "2026-12-01T07:00:00+02:00",
                                          "end": "2026-12-01T08:00:00+02:00"})
    assert not err and own["id"] == "e1" and fake.requests[-1][2]["sendUpdates"] == "none"
    call(api, "create_event", {"summary": "Lunch", "start": "2026-12-01", "end": "2026-12-02",
                               "attendees": ["friend@example.com"]})
    method, path, params, body, _ = fake.requests[-1]
    assert params["sendUpdates"] == "all" and body["start"] == {"date": "2026-12-01"}
    assert body["attendees"] == [{"email": "friend@example.com"}]


def test_update_and_delete_event(google):
    fake, api = google
    call(api, "create_event", {"summary": "Gym", "start": "2026-12-01T07:00:00Z",
                               "end": "2026-12-01T08:00:00Z"})
    err, upd = call(api, "update_event", {"event_id": "e1", "summary": "Gym (legs)"})
    # the receipt names only what changed; the event's other details stay out of it
    assert upd == {"id": "e1", "action": "update_event", "changed": ["summary"]}
    assert api.get_event("e1")["summary"] == "Gym (legs)"
    err, _ = call(api, "update_event", {"event_id": "e1"})
    assert err  # nothing to change
    call(api, "delete_event", {"event_id": "e1"})
    assert api.get_event("e1")["status"] == "cancelled"


def test_an_id_or_range_cannot_point_the_request_at_another_file(google):
    from ezra.artifact_creator.google_server import _part, _values
    for sheet, rng in (("./s9", "Sheet1!A1"), ("s1", "../../s9/values/Sheet1!A1")):
        raw = httpx2.Request("GET", _values(sheet, rng)).url.raw_path  # as sent on the wire
        # /v4/spreadsheets/<id>/values/<range>: still five parts, none of them a ./ or ../
        assert raw.count(b"/") == 5 and b"/../" not in raw and b"/./" not in raw, raw
    assert _part("./s9") == ".%2Fs9"
    _, api = google
    for bad in (".", ".."):
        with pytest.raises(GoogleApiError, match="valid"):
            api.get_file(bad)


def test_google_errors_come_back_plainly(google):
    _, api = google
    err, text = call(api, "get_event", {"event_id": "nope"})
    assert err and "Google said 404: Not Found" in text


def test_verify_specs_cover_every_google_write_tool():
    from ezra.artifact_creator.policy import ActionClass, load_mcp_config
    g = load_mcp_config().servers["google"]
    writes = {t for t, r in g.tools.items() if r.cls is not ActionClass.READ}
    assert writes == set(g.verify)
    tools = anyio.run(_tool_names)
    assert set(g.tools) == tools  # the policy lists exactly the server's tools


async def _tool_names():
    api = GoogleApi(lambda: "t", http=httpx2.Client(transport=httpx2.MockTransport(FakeGoogle())))
    async with Client(build_server(api)) as c:
        return {t.name for t in (await c.list_tools()).tools}
