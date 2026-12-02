"""Scheduled workflows you set up (Stage D): Ezra runs them on its own, on your Mac.

    ezra schedule add "daily 08:00" summary
    ezra schedule add "weekdays 18:30" "add today's finished tasks to my Work log doc"
    ezra schedule install      # one launchd job that checks every 5 minutes

A schedule runs either a built-in job (`summary`, `learn`) or a request, which goes through
Ezra exactly like one you typed: router, agents, Guardian, and D-009. Anything that needs
your yes becomes a pending approval; nothing is skipped because no one is watching. Each run
is logged, and a schedule that fails 3 times in a row pauses itself and tells you.

When: "daily HH:MM", "weekdays HH:MM", "weekly mon HH:MM", or "every N minutes|hours"
(at least 15 minutes). Times are your Mac's local time.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from ezra.contracts import new_id
from ezra.store import Store

BUILTINS = frozenset({"summary", "learn"})
DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
MAX_FAILURES = 3
MIN_EVERY = timedelta(minutes=15)

SCHEMA = """
CREATE TABLE IF NOT EXISTS schedules (
    schedule_id TEXT PRIMARY KEY,
    spec        TEXT NOT NULL,
    job         TEXT NOT NULL,
    enabled     INTEGER NOT NULL,
    failures    INTEGER NOT NULL,
    last_run    TEXT,
    next_run    TEXT NOT NULL,
    created_at  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS schedule_runs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    schedule_id TEXT NOT NULL,
    started_at  TEXT NOT NULL,
    ok          INTEGER NOT NULL,
    result      TEXT NOT NULL
);
"""

_DAILY = re.compile(r"^(daily|weekdays)\s+(\d{1,2}):(\d{2})$")
_WEEKLY = re.compile(r"^weekly\s+(mon|tue|wed|thu|fri|sat|sun)\s+(\d{1,2}):(\d{2})$")
_EVERY = re.compile(r"^every\s+(\d+)\s+(minute|minutes|hour|hours)$")


class ScheduleError(Exception):
    pass


@dataclass
class Schedule:
    schedule_id: str
    spec: str
    job: str
    enabled: bool
    failures: int
    last_run: str | None
    next_run: str


def _hm(h: str, m: str) -> tuple[int, int]:
    hh, mm = int(h), int(m)
    if not (0 <= hh < 24 and 0 <= mm < 60):
        raise ScheduleError("Use a 24-hour time like 08:00 or 18:30")
    return hh, mm


def next_after(spec: str, after: datetime) -> datetime:
    """The first run time strictly after `after` (local, timezone-aware)."""
    s = spec.strip().lower()
    if m := _EVERY.match(s):
        n = int(m.group(1))
        step = timedelta(hours=n) if m.group(2).startswith("hour") else timedelta(minutes=n)
        if step < MIN_EVERY:
            raise ScheduleError("Schedules run at most every 15 minutes")
        return after + step
    if m := _DAILY.match(s):
        hh, mm = _hm(m.group(2), m.group(3))
        allowed = range(7) if m.group(1) == "daily" else range(5)
    elif m := _WEEKLY.match(s):
        hh, mm = _hm(m.group(2), m.group(3))
        allowed = [DAYS.index(m.group(1))]
    else:
        raise ScheduleError(f"Don't understand {spec!r}. Try \"daily 08:00\", \"weekdays 18:30\","
                            " \"weekly mon 09:00\" or \"every 2 hours\".")
    cand = after.replace(hour=hh, minute=mm, second=0, microsecond=0)
    for _ in range(8):
        if cand > after and cand.weekday() in allowed:
            return cand
        cand = (cand + timedelta(days=1)).replace(hour=hh, minute=mm)
    raise ScheduleError("No run time found")  # pragma: no cover


def _now() -> datetime:
    return datetime.now().astimezone()


class Scheduler:
    def __init__(self, store: Store, now: Callable[[], datetime] = _now):
        self.store, self.now = store, now
        with store._lock:
            store.conn.executescript(SCHEMA)

    def _q(self, sql: str, args: tuple = ()) -> list[Any]:
        with self.store._lock:
            return self.store.conn.execute(sql, args).fetchall()

    def _w(self, sql: str, args: tuple = ()) -> None:
        with self.store._lock, self.store.conn:
            self.store.conn.execute(sql, args)

    def add(self, spec: str, job: str) -> Schedule:
        job = job.strip()
        if not job:
            raise ScheduleError("Say what to run: summary, learn, or a request in quotes")
        first = next_after(spec, self.now())
        sid = new_id("sch")
        self._w("INSERT INTO schedules VALUES (?, ?, ?, 1, 0, NULL, ?, ?)",
                (sid, spec.strip(), job, first.isoformat(), self.now().isoformat()))
        return self.get(sid)

    def get(self, sid: str) -> Schedule:
        rows = self._q("SELECT * FROM schedules WHERE schedule_id=?", (sid,))
        if not rows:
            raise ScheduleError(f"No schedule {sid}")
        r = rows[0]
        return Schedule(r["schedule_id"], r["spec"], r["job"], bool(r["enabled"]),
                        r["failures"], r["last_run"], r["next_run"])

    def all(self) -> list[Schedule]:
        return [self.get(r["schedule_id"]) for r in
                self._q("SELECT schedule_id FROM schedules ORDER BY next_run")]

    def remove(self, sid: str) -> None:
        self.get(sid)
        self._w("DELETE FROM schedules WHERE schedule_id=?", (sid,))

    def set_enabled(self, sid: str, enabled: bool) -> Schedule:
        s = self.get(sid)
        nxt = next_after(s.spec, self.now()).isoformat() if enabled else s.next_run
        self._w("UPDATE schedules SET enabled=?, failures=0, next_run=? WHERE schedule_id=?",
                (int(enabled), nxt, sid))
        return self.get(sid)

    def runs(self, sid: str, limit: int = 10) -> list[dict[str, Any]]:
        return [dict(r) for r in self._q(
            "SELECT started_at, ok, result FROM schedule_runs WHERE schedule_id=? "
            "ORDER BY id DESC LIMIT ?", (sid, limit))]

    def due(self) -> list[Schedule]:
        now = self.now().isoformat()
        return [s for s in self.all() if s.enabled and s.next_run <= now]

    def tick(self, run_job: Callable[[str], str]) -> list[tuple[Schedule, bool, str]]:
        """Run every due schedule once (a missed run while the Mac slept runs once, not
        many times), then move it to its next time."""
        done = []
        for s in self.due():
            started = self.now()
            try:
                result, ok = run_job(s.job), True
            except Exception as e:  # noqa: BLE001 - one bad job must not stop the others
                result, ok = f"failed: {e}", False
            failures = 0 if ok else s.failures + 1
            enabled = failures < MAX_FAILURES
            self._w("UPDATE schedules SET last_run=?, next_run=?, failures=?, enabled=? "
                    "WHERE schedule_id=?",
                    (started.isoformat(), next_after(s.spec, self.now()).isoformat(), failures,
                     int(enabled), s.schedule_id))
            self._w("INSERT INTO schedule_runs (schedule_id, started_at, ok, result) "
                    "VALUES (?, ?, ?, ?)", (s.schedule_id, started.isoformat(), int(ok),
                                            result[:2000]))
            self.store.log_event(None, "schedule_run", schedule_id=s.schedule_id, ok=ok,
                                 paused=not enabled)
            if not enabled:
                self.store.log_event(None, "schedule_paused", schedule_id=s.schedule_id,
                                     reason=f"{MAX_FAILURES} failures in a row")
            done.append((self.get(s.schedule_id), ok, result))
        return done


LAUNCHD_LABEL = "com.ezra.scheduler"


def launchd_plist(ezra_bin: str, workdir: str, log_dir: str, every_seconds: int = 300) -> str:
    """A LaunchAgent that runs `ezra schedule tick` every 5 minutes while you're logged in.
    The API key comes from your login shell (zsh -lc), the same place `ezra` reads it."""
    cmd = f"cd {_q(workdir)} && {_q(ezra_bin)} schedule tick"
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>{LAUNCHD_LABEL}</string>
  <key>ProgramArguments</key>
  <array><string>/bin/zsh</string><string>-lic</string><string>{_x(cmd)}</string></array>
  <key>StartInterval</key><integer>{every_seconds}</integer>
  <key>RunAtLoad</key><true/>
  <key>StandardOutPath</key><string>{_x(str(Path(log_dir) / "scheduler.log"))}</string>
  <key>StandardErrorPath</key><string>{_x(str(Path(log_dir) / "scheduler.log"))}</string>
</dict>
</plist>
"""


def _q(s: str) -> str:
    return "'" + s.replace("'", "'\\''") + "'"


def _x(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
