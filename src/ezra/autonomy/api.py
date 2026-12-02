"""Ezra's local API: how Clicker (the Mac notch app) talks to Ezra (Stage D).

Runs on 127.0.0.1 only, and every request needs the token in .ezra/api_token (made on first
start, readable only by you), sent as `Authorization: Bearer <token>`. JSON in, JSON out.

    POST /context    {"message": "..."}              -> {"context": "..."}   fast, no model call
    POST /learn      {"text": "...", "channel": ".."} -> {"ok": true}         screen text refused
    POST /ask        {"request": "..."}              -> {"route", "answer", "steps"}
    GET  /approvals                                  -> {"approvals": [...]}
    POST /approve    {"approval_id": "...", "yes": true} -> {"status", "summary"}
    GET  /memory                                     -> {"facts": [...]}
    GET  /usage?days=7                               -> {"models": [...]}
    GET  /health                                     -> {"ok": true}

Clicker keeps no memory of its own: it sends your words to /learn and asks
/context at the start of each voice turn (with a ~3 s timeout, failing softly).
"""

from __future__ import annotations

import hmac
import json
import os
import secrets
import threading
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from ezra.config import DATA_DIR

TOKEN_PATH = DATA_DIR / "api_token"
DEFAULT_PORT = 8766  # Clicker's old K.I.T memory server used 8765
MAX_BODY = 200_000


def load_or_create_token(path: Path = TOKEN_PATH) -> str:
    if path.exists():
        return path.read_text().strip()
    path.parent.mkdir(parents=True, exist_ok=True)
    token = secrets.token_urlsafe(32)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(token)
    return token


class ApiError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def make_handler(token: str, routes: dict[tuple[str, str], Callable[[dict], Any]]):
    lock = threading.Lock()  # one request at a time against the store and the Gateway

    class Handler(BaseHTTPRequestHandler):
        server_version = "Ezra"

        def _send(self, status: int, data: Any) -> None:
            body = json.dumps(data, ensure_ascii=False, default=str).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _handle(self, method: str) -> None:
            auth = self.headers.get("Authorization", "")
            if not hmac.compare_digest(auth, f"Bearer {token}"):
                return self._send(401, {"error": "missing or wrong token"})
            url = urlparse(self.path)
            fn = routes.get((method, url.path))
            if fn is None:
                return self._send(404, {"error": f"no {method} {url.path}"})
            try:
                length = int(self.headers.get("Content-Length") or 0)
                if length > MAX_BODY:
                    raise ApiError(413, "request too large")
                body = json.loads(self.rfile.read(length) or b"{}") if length else {}
                if not isinstance(body, dict):
                    raise ApiError(400, "send a JSON object")
                body["_query"] = {k: v[0] for k, v in parse_qs(url.query).items()}
                with lock:
                    return self._send(200, fn(body))
            except ApiError as e:
                return self._send(e.status, {"error": str(e)})
            except json.JSONDecodeError:
                return self._send(400, {"error": "body isn't JSON"})
            except Exception as e:  # noqa: BLE001 - report, don't crash the server
                return self._send(500, {"error": f"{type(e).__name__}: {e}"[:500]})

        def do_GET(self):  # noqa: N802
            self._handle("GET")

        def do_POST(self):  # noqa: N802
            self._handle("POST")

        def log_message(self, *args):  # requests may hold personal text: don't log them
            pass

    return Handler


def _text(body: dict, key: str) -> str:
    val = body.get(key)
    if not isinstance(val, str) or not val.strip():
        raise ApiError(400, f'"{key}" must be a non-empty string')
    return val


def build_routes(open_store: Callable[[], Any], open_gateway: Callable[[Any], Any]
                 ) -> dict[tuple[str, str], Callable[[dict], Any]]:
    from ezra import core

    def with_store(fn):
        def run(body):
            store = open_store()
            try:
                return fn(store, body)
            finally:
                store.close()
        return run

    def context(store, body):
        cap = body.get("token_cap")
        return {"context": core.memory_context(store, _text(body, "message"),
                                               int(cap) if cap else None)}

    def learn(store, body):
        channel = str(body.get("channel") or "clicker")
        core.learn_message(store, open_gateway(store), _text(body, "text"), channel=channel)
        return {"ok": True}

    def ask(store, body):
        out = core.handle(store, open_gateway(store), _text(body, "request"), channel="clicker")
        return {"route": str(out.intake.route), "answer": core.describe(out),
                "steps": [s.__dict__ for s in out.steps]}

    def approvals(store, body):
        return {"approvals": [{"approval_id": a.approval_id, "level": a.level, "kind": a.kind,
                               "summary": a.summary} for a in core.pending_approvals(store)]}

    def approve(store, body):
        rec = store.get_approval(_text(body, "approval_id"))
        if rec is None:
            raise ApiError(404, "no such approval")
        yes = body.get("yes")
        if not isinstance(yes, bool):
            raise ApiError(400, '"yes" must be true or false')
        if rec.kind == "action_approval":
            out = core.answer_action_approval(store, rec, yes, note="answered in Clicker")
            return {"status": str(out.status), "summary": out.summary}
        out = core.answer_hold(store, open_gateway(store), rec.approval_id, yes)
        return {"status": str(out.status), "summary": out.outcome}

    def memory(store, body):
        return {"facts": [{"id": f.fact_id, "category": str(f.category), "text": f.text,
                           "origin": str(f.origin), "pinned": f.pinned}
                          for f in core.open_memory(store).facts()]}

    def usage(store, body):
        rep = core.usage(store, int(body["_query"].get("days", 7)))
        return {"models": [{"model": r.name, "tokens": r.total_tokens, "calls": r.calls,
                            "cost_usd": round(r.cost_usd, 6), "share": round(rep.share(r), 4)}
                           for r in rep.by_family]}

    return {
        ("GET", "/health"): lambda body: {"ok": True},
        ("POST", "/context"): with_store(context),
        ("POST", "/learn"): with_store(learn),
        ("POST", "/ask"): with_store(ask),
        ("GET", "/approvals"): with_store(approvals),
        ("POST", "/approve"): with_store(approve),
        ("GET", "/memory"): with_store(memory),
        ("GET", "/usage"): with_store(usage),
    }


def make_server(port: int, token: str, routes) -> ThreadingHTTPServer:
    return ThreadingHTTPServer(("127.0.0.1", port), make_handler(token, routes))
