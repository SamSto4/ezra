"""Serve the real Ezra API + built UI on a throwaway database, for browser tests.

    .venv/bin/python ui/e2e/serve_test_app.py --port 8799            # fresh temp database
    .venv/bin/python ui/e2e/serve_test_app.py --db /tmp/x/ezra.db    # a database you choose

`npm run test:e2e` (in ui/) starts it for you. The model gateway is replaced with one
that refuses to open, so nothing here can call a model or touch the network.
Never point --db at your real .ezra/ezra.db.
"""

from __future__ import annotations

import argparse
import tempfile
from pathlib import Path

import uvicorn

from ezra.api import create_app
from ezra.planner.calendar import Calendar
from ezra.store import Store


def _no_gateway(_store):
    raise RuntimeError("Browser tests never call a model.")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=None, help="default: a new empty database in a temp folder")
    ap.add_argument("--port", type=int, default=8799)
    a = ap.parse_args()
    db = Path(a.db) if a.db else Path(tempfile.mkdtemp(prefix="ezra-e2e-")) / "ezra.db"
    if db.resolve().parent.name == ".ezra":
        raise SystemExit("Refusing to use a real Ezra database.")
    # Never the real Google Calendar.
    app = create_app(open_store=lambda: Store(db), open_gateway=_no_gateway,
                     calendar=Calendar(lambda: False, lambda lo, hi: []))
    uvicorn.run(app, host="127.0.0.1", port=a.port, log_level="warning")


if __name__ == "__main__":
    main()
