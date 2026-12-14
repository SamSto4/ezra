"""The "ezra-google" MCP server: Drive, Docs, Sheets and Calendar for ANY Google account.

Google's own MCP servers need its Developer Preview program (a Workspace account). This server
uses Google's normal public APIs instead, so a personal @gmail.com account works too. It's a
local MCP server like ezra-files: Artifact Creator calls it in-process, and any other MCP
client can run it with `ezra mcp google`.

Write tools return a receipt with the id of what they changed, so Guardian Tier 1 can check
afterwards that it really exists (config/mcp.yaml `verify`). There is one delete tool,
`delete_event`, and the policy always makes it ask you first.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any
from urllib.parse import quote

import httpx2
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from ezra.artifact_creator.google_auth import GoogleAuth, GoogleAuthError

DRIVE = "https://www.googleapis.com/drive/v3"
DOCS = "https://docs.googleapis.com/v1"
SHEETS = "https://sheets.googleapis.com/v4"
CAL = "https://www.googleapis.com/calendar/v3/calendars/primary"
MAX_TEXT = 60_000
FILE_FIELDS = "id,name,mimeType,modifiedTime,webViewLink,parents"
EXPORTS = {  # Google-native files are exported to text
    "application/vnd.google-apps.document": "text/plain",
    "application/vnd.google-apps.spreadsheet": "text/csv",
    "application/vnd.google-apps.presentation": "text/plain",
}

INSTRUCTIONS = (
    "The user's Google Drive, Docs, Sheets and primary Google Calendar. Find files with "
    "search_files, read before you change. Times are RFC 3339 with an offset, e.g. "
    "2026-12-01T07:00:00+02:00. Only add attendees the user named."
)


class GoogleApiError(Exception):
    pass


def _part(value: str, safe: str = "") -> str:
    """One piece of a URL path, encoded, so an id or range like `./x` or `../../x` can't make
    the request reach a different file than the one named (the send guard checks names)."""
    if value in ("", ".", ".."):
        raise GoogleApiError(f"{value!r} isn't a valid id or range")
    return quote(value, safe=safe)


def _values(sheet_id: str, range_: str) -> str:
    return f"{SHEETS}/spreadsheets/{_part(sheet_id)}/values/{_part(range_, safe='!:$')}"


class GoogleApi:
    """Thin REST client. `http` is injectable so tests never touch the network."""

    def __init__(self, token: Callable[[], str], http: httpx2.Client | None = None):
        self._token = token
        self._http = http or httpx2.Client(timeout=60)

    def _req(self, method: str, url: str, *, params: dict | None = None,
             body: Any = None, raw: bool = False) -> Any:
        try:
            headers = {"Authorization": f"Bearer {self._token()}"}
        except GoogleAuthError as e:
            raise GoogleApiError(str(e)) from None
        resp = self._http.request(method, url, params=params, json=body, headers=headers)
        if resp.status_code >= 400:
            try:
                msg = resp.json().get("error", {}).get("message", "")
            except ValueError:
                msg = resp.text[:200]
            raise GoogleApiError(f"Google said {resp.status_code}: {msg}")
        if raw:
            return resp.text
        return resp.json() if resp.content else {}

    # ---- Drive -------------------------------------------------------------------------
    def search_files(self, query: str, max_results: int = 20) -> list[dict]:
        q = query.replace("\\", "\\\\").replace("'", "\\'")
        params = {"q": f"(name contains '{q}' or fullText contains '{q}') and trashed = false",
                  "pageSize": max(1, min(max_results, 50)), "fields": f"files({FILE_FIELDS})",
                  "orderBy": "modifiedTime desc"}
        return self._req("GET", f"{DRIVE}/files", params=params).get("files", [])

    def get_file(self, file_id: str) -> dict:
        return self._req("GET", f"{DRIVE}/files/{_part(file_id)}", params={"fields": FILE_FIELDS})

    def read_file(self, file_id: str) -> dict:
        meta = self.get_file(file_id)
        mime = meta.get("mimeType", "")
        if mime in EXPORTS:
            text = self._req("GET", f"{DRIVE}/files/{_part(file_id)}/export",
                             params={"mimeType": EXPORTS[mime]}, raw=True)
        elif mime.startswith("text/") or mime in {"application/json", "text/csv"}:
            text = self._req("GET", f"{DRIVE}/files/{_part(file_id)}",
                             params={"alt": "media"}, raw=True)
        else:
            raise GoogleApiError(f"this file is {mime}; only text-like files are read")
        cut = len(text) > MAX_TEXT
        return {**meta, "text": text[:MAX_TEXT] + ("\n…(cut)" if cut else "")}

    # ---- Docs --------------------------------------------------------------------------
    def create_doc(self, title: str, text: str) -> dict:
        doc = self._req("POST", f"{DOCS}/documents", body={"title": title})
        if text:
            self._req("POST", f"{DOCS}/documents/{_part(doc['documentId'])}:batchUpdate", body={
                "requests": [{"insertText": {"location": {"index": 1}, "text": text}}]})
        return {"id": doc["documentId"], "title": title, "action": "create_doc"}

    def _doc_end(self, doc_id: str) -> int:
        doc = self._req("GET", f"{DOCS}/documents/{_part(doc_id)}", params={"fields": "body"})
        content = doc.get("body", {}).get("content", [])
        return max((c.get("endIndex", 1) for c in content), default=1)

    def append_to_doc(self, doc_id: str, text: str) -> dict:
        end = self._doc_end(doc_id)
        self._req("POST", f"{DOCS}/documents/{_part(doc_id)}:batchUpdate", body={
            "requests": [{"insertText": {"location": {"index": max(1, end - 1)},
                                         "text": text}}]})
        return {"id": doc_id, "action": "append_to_doc", "chars": len(text)}

    def replace_in_doc(self, doc_id: str, old_text: str, new_text: str) -> dict:
        current = self.read_file(doc_id)["text"]
        count = current.count(old_text) if old_text else 0
        if count != 1:
            raise GoogleApiError(f"The text to replace was found {count} times; it must "
                                 "appear exactly once")
        res = self._req("POST", f"{DOCS}/documents/{_part(doc_id)}:batchUpdate", body={
            "requests": [{"replaceAllText": {"containsText": {"text": old_text,
                                                              "matchCase": True},
                                             "replaceText": new_text}}]})
        changed = (res.get("replies") or [{}])[0].get("replaceAllText", {}).get(
            "occurrencesChanged", 0)
        return {"id": doc_id, "action": "replace_in_doc", "occurrences": changed}

    # ---- Sheets ------------------------------------------------------------------------
    def read_range(self, sheet_id: str, range_: str) -> dict:
        # The file's name and folders come along, so the send guard can see what was read.
        meta = self.get_file(sheet_id)
        res = self._req("GET", _values(sheet_id, range_))
        return {"id": sheet_id, "name": meta.get("name", ""), "parents": meta.get("parents", []),
                "range": res.get("range", range_), "values": res.get("values", [])}

    def update_range(self, sheet_id: str, range_: str, values: list[list[Any]]) -> dict:
        res = self._req("PUT", _values(sheet_id, range_),
                        params={"valueInputOption": "USER_ENTERED"}, body={"values": values})
        return {"id": sheet_id, "action": "update_range", "range": res.get("updatedRange"),
                "cells": res.get("updatedCells", 0)}

    def append_rows(self, sheet_id: str, range_: str, values: list[list[Any]]) -> dict:
        res = self._req("POST", f"{_values(sheet_id, range_)}:append",
                        params={"valueInputOption": "USER_ENTERED",
                                "insertDataOption": "INSERT_ROWS"}, body={"values": values})
        upd = res.get("updates", {})
        return {"id": sheet_id, "action": "append_rows", "range": upd.get("updatedRange"),
                "rows": upd.get("updatedRows", 0)}

    # ---- Calendar ----------------------------------------------------------------------
    def list_events(self, time_min: str, time_max: str, query: str = "") -> list[dict]:
        params = {"timeMin": time_min, "timeMax": time_max, "singleEvents": "true",
                  "orderBy": "startTime", "maxResults": 100}
        if query:
            params["q"] = query
        return [_event(e) for e in self._req("GET", f"{CAL}/events", params=params)
                .get("items", [])]

    def get_event(self, event_id: str) -> dict:
        return _event(self._req("GET", f"{CAL}/events/{_part(event_id)}"))

    def create_event(self, body: dict, notify: bool) -> dict:
        res = self._req("POST", f"{CAL}/events", body=body,
                        params={"sendUpdates": "all" if notify else "none"})
        return {**_event(res), "action": "create_event"}

    def update_event(self, event_id: str, patch: dict, notify: bool) -> dict:
        res = self._req("PATCH", f"{CAL}/events/{_part(event_id)}", body=patch,
                        params={"sendUpdates": "all" if notify else "none"})
        # Only what was changed: the event's other details may be on the no-send list, and
        # Guardian's check reads the event back by id.
        return {"id": res.get("id", event_id), "action": "update_event",
                "changed": sorted(patch)}

    def delete_event(self, event_id: str) -> dict:
        self._req("DELETE", f"{CAL}/events/{_part(event_id)}", params={"sendUpdates": "all"})
        return {"id": event_id, "action": "delete_event"}


def _event(e: dict) -> dict:
    return {"id": e.get("id"), "status": e.get("status", ""),
            "summary": e.get("summary", ""), "start": e.get("start"),
            "end": e.get("end"), "location": e.get("location", ""),
            "attendees": [a.get("email") for a in e.get("attendees", [])],
            "link": e.get("htmlLink", "")}


def _when(value: str, tz: str) -> dict:
    if len(value) == 10:  # YYYY-MM-DD: an all-day event
        return {"date": value}
    return {"dateTime": value, **({"timeZone": tz} if tz else {})}


def build_server(api: GoogleApi) -> MCPServer:
    s = MCPServer("ezra-google", instructions=INSTRUCTIONS)

    def run(fn, *a):
        try:
            return json.dumps(fn(*a), ensure_ascii=False)
        except GoogleApiError as e:
            raise ToolError(str(e)) from None

    @s.tool()
    def search_files(query: str, max_results: int = 20) -> str:
        """Search Google Drive by name or content. Returns id, name, type, modified time."""
        return run(api.search_files, query, max_results)

    @s.tool()
    def get_file(file_id: str) -> str:
        """Metadata of one Drive file."""
        return run(api.get_file, file_id)

    @s.tool()
    def read_file(file_id: str) -> str:
        """Read a Doc, Sheet (as CSV), Slides (as text) or text file from Drive."""
        return run(api.read_file, file_id)

    @s.tool()
    def create_doc(title: str, text: str = "") -> str:
        """Create a new Google Doc in My Drive with this text."""
        return run(api.create_doc, title, text)

    @s.tool()
    def append_to_doc(doc_id: str, text: str) -> str:
        """Add text at the end of a Google Doc."""
        return run(api.append_to_doc, doc_id, text)

    @s.tool()
    def replace_in_doc(doc_id: str, old_text: str, new_text: str) -> str:
        """Replace one exact piece of text that appears exactly once in a Google Doc."""
        return run(api.replace_in_doc, doc_id, old_text, new_text)

    @s.tool()
    def read_range(spreadsheet_id: str, range: str) -> str:  # noqa: A002 - Sheets' term
        """Read cells from a Google Sheet, e.g. range 'Sheet1!A1:D20'."""
        return run(api.read_range, spreadsheet_id, range)

    @s.tool()
    def update_range(spreadsheet_id: str, range: str, values: list[list[str]]) -> str:  # noqa: A002
        """Overwrite cells in a Google Sheet with rows of values."""
        return run(api.update_range, spreadsheet_id, range, values)

    @s.tool()
    def append_rows(spreadsheet_id: str, range: str, values: list[list[str]]) -> str:  # noqa: A002
        """Add rows after the last row of a table in a Google Sheet."""
        return run(api.append_rows, spreadsheet_id, range, values)

    @s.tool()
    def list_events(time_min: str, time_max: str, query: str = "") -> str:
        """Events on your primary calendar between two RFC 3339 times."""
        return run(api.list_events, time_min, time_max, query)

    @s.tool()
    def get_event(event_id: str) -> str:
        """One calendar event."""
        return run(api.get_event, event_id)

    @s.tool()
    def create_event(summary: str, start: str, end: str, time_zone: str = "",
                     description: str = "", location: str = "",
                     attendees: list[str] | None = None) -> str:
        """Create an event on your primary calendar. start/end: RFC 3339, or YYYY-MM-DD for
        all-day. attendees: emails the user named (they get an invite)."""
        body: dict[str, Any] = {"summary": summary, "start": _when(start, time_zone),
                                "end": _when(end, time_zone)}
        if description:
            body["description"] = description
        if location:
            body["location"] = location
        if attendees:
            body["attendees"] = [{"email": a} for a in attendees]
        return run(api.create_event, body, bool(attendees))

    @s.tool()
    def update_event(event_id: str, summary: str = "", start: str = "", end: str = "",
                     time_zone: str = "", description: str = "", location: str = "",
                     attendees: list[str] | None = None) -> str:
        """Change fields of an event; empty fields stay as they are."""
        patch: dict[str, Any] = {}
        for key, val in (("summary", summary), ("description", description),
                         ("location", location)):
            if val:
                patch[key] = val
        if start:
            patch["start"] = _when(start, time_zone)
        if end:
            patch["end"] = _when(end, time_zone)
        if attendees:
            patch["attendees"] = [{"email": a} for a in attendees]
        if not patch:
            raise ToolError("Nothing to change")
        return run(api.update_event, event_id, patch, bool(attendees))

    @s.tool()
    def delete_event(event_id: str) -> str:
        """Delete an event (always needs the user's yes)."""
        return run(api.delete_event, event_id)

    return s


def serve_stdio() -> None:  # pragma: no cover - run by MCP clients
    auth = GoogleAuth()
    build_server(GoogleApi(auth.access_token)).run("stdio")
