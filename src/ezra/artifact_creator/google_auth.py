"""Google sign-in for ezra-google (Drive, Docs, Sheets, Calendar), any Google account.

One-time setup on your Mac, in the Google Cloud console (free):
1. Create a project, and turn on the Drive, Docs, Sheets and Calendar APIs.
2. OAuth consent screen: External, add yourself as a test user.
3. Create an OAuth client of type "Desktop app" and download its JSON.
Then: ezra google connect --client-file ~/Downloads/client_secret_....json
That opens your browser once. Ezra keeps the client and the refresh token in
.ezra/google/ (gitignored, readable only by you) and refreshes access tokens itself.

The flow is OAuth 2.0 for installed apps: a loopback redirect to 127.0.0.1 plus PKCE, so no
server of ours ever sees the code. Nothing here is ever printed or logged.
"""

from __future__ import annotations

import base64
import hashlib
import http.server
import json
import os
import secrets
import time
import urllib.parse
import webbrowser
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx2

from ezra.config import DATA_DIR

GOOGLE_DIR = DATA_DIR / "google"
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
_G = "https://www.googleapis.com/auth/"
SCOPES = {  # per MCP server
    "google": [_G + "drive.readonly", _G + "drive.file", _G + "documents", _G + "spreadsheets",
               _G + "calendar.readonly", _G + "calendar.events"],
}


class GoogleAuthError(Exception):
    pass


def _write_private(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(data, f)
    tmp.replace(path)


def scopes_for(servers: list[str]) -> list[str]:
    out: list[str] = []
    for s in servers:
        for scope in SCOPES.get(s, []):
            if scope not in out:
                out.append(scope)
    return out


class GoogleAuth:
    def __init__(self, folder: Path | str = GOOGLE_DIR,
                 post: Callable[..., Any] | None = None, now: Callable[[], float] = time.time):
        self.folder = Path(folder)
        self.client_path = self.folder / "client.json"
        self.token_path = self.folder / "token.json"
        self._post = post or (lambda url, data: httpx2.post(url, data=data, timeout=30))
        self._now = now

    # ---- setup -------------------------------------------------------------------------
    def save_client(self, client_file: Path | str) -> None:
        raw = json.loads(Path(client_file).expanduser().read_text())
        body = raw.get("installed") or raw.get("web") or raw
        if not body.get("client_id"):
            raise GoogleAuthError("That file has no client_id; download the OAuth client JSON")
        _write_private(self.client_path, {"client_id": body["client_id"],
                                          "client_secret": body.get("client_secret", "")})

    def _client(self) -> dict[str, str]:
        if not self.client_path.exists():
            raise GoogleAuthError("Google isn't set up yet. Run: ezra google connect "
                                  "--client-file <downloaded client JSON>")
        return json.loads(self.client_path.read_text())

    def connected(self) -> bool:
        return self.token_path.exists()

    def status_lines(self) -> list[str]:
        """Where setup stands, step by step, without showing any secret."""
        has_client = self.client_path.exists()
        out = [f"1. OAuth client saved: {'yes' if has_client else 'no'}"]
        if not has_client:
            out.append("   Next: make a Desktop app OAuth client in Google Cloud, then run "
                       "ezra google connect --client-file <the downloaded JSON>")
            return out
        out.append(f"2. Signed in: {'yes' if self.connected() else 'no'}")
        if not self.connected():
            out.append("   Next: ezra google connect")
            return out
        tok = json.loads(self.token_path.read_text())
        granted = [s.rsplit("/", 1)[-1] for s in tok.get("scopes", [])]
        out.append(f"3. Access granted: {', '.join(granted) or 'unknown'}")
        out.append("Google is on for Ezra.")
        return out

    def authorize_url(self, scopes: list[str], redirect_uri: str, state: str,
                      challenge: str) -> str:
        q = {"client_id": self._client()["client_id"], "redirect_uri": redirect_uri,
             "response_type": "code", "scope": " ".join(scopes), "state": state,
             "code_challenge": challenge, "code_challenge_method": "S256",
             "access_type": "offline", "prompt": "consent"}
        return f"{AUTH_URL}?{urllib.parse.urlencode(q)}"

    def exchange(self, code: str, redirect_uri: str, verifier: str, scopes: list[str]) -> None:
        c = self._client()
        resp = self._post(TOKEN_URL, {
            "code": code, "client_id": c["client_id"], "client_secret": c["client_secret"],
            "redirect_uri": redirect_uri, "grant_type": "authorization_code",
            "code_verifier": verifier})
        data = resp.json()
        if resp.status_code != 200 or "refresh_token" not in data:
            raise GoogleAuthError(f"Google sign-in failed: {data.get('error', resp.status_code)}")
        self._store(data, scopes)

    def _store(self, data: dict[str, Any], scopes: list[str] | None = None,
               refresh_token: str | None = None) -> None:
        old = json.loads(self.token_path.read_text()) if self.token_path.exists() else {}
        _write_private(self.token_path, {
            "access_token": data["access_token"],
            "refresh_token": data.get("refresh_token") or refresh_token or old["refresh_token"],
            "expires_at": self._now() + int(data.get("expires_in", 3600)),
            "scopes": scopes or old.get("scopes", [])})

    def connect(self, scopes: list[str], open_browser: Callable[[str], Any] = webbrowser.open
                ) -> None:  # pragma: no cover - needs a browser and a person
        verifier = secrets.token_urlsafe(64)
        challenge = base64.urlsafe_b64encode(
            hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        state = secrets.token_urlsafe(24)
        got: dict[str, str] = {}

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                q = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(self.path).query))
                got.update(q)
                self.send_response(200)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.end_headers()
                self.wfile.write(b"Ezra is connected to Google. You can close this tab.")

            def log_message(self, *a):
                pass

        server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        redirect = f"http://127.0.0.1:{server.server_port}/"
        open_browser(self.authorize_url(scopes, redirect, state, challenge))
        server.timeout = 300
        server.handle_request()
        server.server_close()
        if got.get("state") != state or "code" not in got:
            raise GoogleAuthError(f"Google sign-in didn't finish ({got.get('error', 'no code')})")
        self.exchange(got["code"], redirect, verifier, scopes)

    # ---- use -----------------------------------------------------------------------------
    def access_token(self) -> str:
        if not self.token_path.exists():
            raise GoogleAuthError("Not signed in to Google. Run: ezra google connect")
        tok = json.loads(self.token_path.read_text())
        if tok["expires_at"] - 60 > self._now():
            return tok["access_token"]
        c = self._client()
        resp = self._post(TOKEN_URL, {"client_id": c["client_id"],
                                      "client_secret": c["client_secret"],
                                      "refresh_token": tok["refresh_token"],
                                      "grant_type": "refresh_token"})
        data = resp.json()
        if resp.status_code != 200 or "access_token" not in data:
            raise GoogleAuthError("Google sign-in expired; run: ezra google connect")
        self._store(data, refresh_token=tok["refresh_token"])
        return data["access_token"]

    def disconnect(self) -> None:
        self.token_path.unlink(missing_ok=True)


def http_transport(url: str, auth: GoogleAuth):
    """A factory for McpHub: a streamable-HTTP transport with a fresh bearer token."""
    from contextlib import asynccontextmanager

    from mcp.client.streamable_http import streamable_http_client

    @asynccontextmanager
    async def make():
        headers = {"Authorization": f"Bearer {auth.access_token()}"}
        async with httpx2.AsyncClient(headers=headers, timeout=httpx2.Timeout(60.0)) as client:
            async with streamable_http_client(url, http_client=client) as streams:
                yield streams
    return make
