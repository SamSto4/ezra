"""Learner's memory: the one place Ezra remembers things about you (Stage B).

Three kinds of data, all local (ezra.db plus .ezra/memory/, both gitignored):
- **observations**: what Learner may learn from. Your messages to Ezra (any channel except
  the screen) and short excerpts of what Ezra's agents read (files, Docs, Calendar).
  Secrets are redacted before anything is saved.
- **facts**: what Learner concluded, one short sentence each, with a category, whether you
  said it or Ezra inferred it, the evidence behind it, and a version history. Facts change by
  small deltas (add / update / retire), never by rewriting the whole memory (ACE).
- **memory.md**: a readable copy of the active facts, rewritten after every change. Change
  facts with `ezra memory ...` (the file is a view, so hand edits would be overwritten).

`context_for(message)` returns a short block of relevant facts for a prompt, with no model
call, so it's fast enough for Clicker's voice turns.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field

from ezra.config import CONFIG_DIR, DATA_DIR
from ezra.contracts import new_id, utcnow
from ezra.learner.privacy import NEVER_LEARN_CHANNELS, has_secret, redact
from ezra.store import Store

MEMORY_DIR = DATA_DIR / "memory"

SCHEMA = """
CREATE TABLE IF NOT EXISTS observations (
    obs_id      TEXT PRIMARY KEY,
    kind        TEXT NOT NULL,      -- message | read | import
    channel     TEXT NOT NULL,      -- cli | clicker | artifact | clicker_import ...
    source      TEXT NOT NULL,      -- e.g. a task id, a file path, a doc id
    text        TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    learned_at  TEXT
);
CREATE INDEX IF NOT EXISTS idx_obs_pending ON observations(learned_at, created_at);
CREATE TABLE IF NOT EXISTS memory_facts (
    fact_id     TEXT PRIMARY KEY,
    status      TEXT NOT NULL,
    updated_at  TEXT NOT NULL,
    record      TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS memory_fact_history (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    fact_id     TEXT NOT NULL,
    version     INTEGER NOT NULL,
    action      TEXT NOT NULL,
    reason      TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    record      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_memory_history ON memory_fact_history(fact_id);
"""


class MemoryConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: str = "memory-v1"
    context_token_cap: int = Field(default=400, ge=0)
    learn_batch_min: int = Field(default=10, ge=1)
    learn_batch_max: int = Field(default=40, ge=1)
    read_excerpt_chars: int = Field(default=2000, ge=100)
    max_facts: int = Field(default=300, ge=10)
    inferred_min_evidence: int = Field(default=1, ge=1)


def load_memory_config(config_dir: Path = CONFIG_DIR) -> MemoryConfig:
    path = config_dir / "memory.yaml"
    raw = yaml.safe_load(path.read_text()) if path.exists() else {}
    return MemoryConfig.model_validate(raw or {})


class Category(StrEnum):
    PREFERENCE = "preference"   # how you like things done
    PROJECT = "project"         # what you're working on
    TOOL = "tool"               # apps, models, languages you use
    ROUTINE = "routine"         # habits and schedules
    PERSON = "person"           # people you mention (only what you said)
    GOAL = "goal"               # what you're aiming for
    FACT = "fact"               # anything else about you


class Origin(StrEnum):
    SAID = "said"           # you stated it
    INFERRED = "inferred"   # Learner concluded it from evidence
    IMPORTED = "imported"   # brought over from another memory (e.g. Clicker)


class FactStatus(StrEnum):
    ACTIVE = "active"
    RETIRED = "retired"


class Fact(BaseModel):
    model_config = ConfigDict(extra="forbid")
    fact_id: str = Field(default_factory=lambda: new_id("mem"))
    category: Category
    text: str
    origin: Origin
    evidence: list[str] = Field(default_factory=list)  # observation ids
    status: FactStatus = FactStatus.ACTIVE
    pinned: bool = False   # you marked it as always relevant
    uses: int = 0          # times it was put into a prompt
    version: int = 1
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)


class Observation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    obs_id: str
    kind: str
    channel: str
    source: str
    text: str
    created_at: str


class MemoryError(Exception):
    pass


def _ts() -> str:
    return datetime.now(UTC).isoformat(timespec="microseconds")


_WORD = re.compile(r"[a-z0-9][a-z0-9+#.\-]*")
_STOP = frozenset("""a an the and or but if of to in on at for with from by is are was were be
been it its this that these those i me my you your we our they them he she his her as do does
did have has had not no so than then there here what which who whom how when where why can
could should would will just about into over also very more most some any all each""".split())


def _words(text: str) -> set[str]:
    return {w.strip(".-") for w in _WORD.findall(text.lower())} - _STOP - {""}


class Memory:
    def __init__(self, store: Store, config: MemoryConfig | None = None,
                 folder: Path | str | None = None):
        self.store = store
        self.config = config or load_memory_config()
        # Next to the database (.ezra/memory/ for the real one), so tests stay in tmp folders.
        if folder is None:
            folder = (store.path.parent / "memory" if str(store.path) != ":memory:"
                      else MEMORY_DIR)
        self.folder = Path(folder)
        with store._lock:  # one shared connection; same lock as every Store method
            store.conn.executescript(SCHEMA)

    def _q(self, sql: str, args: tuple = ()) -> list[Any]:
        with self.store._lock:
            return self.store.conn.execute(sql, args).fetchall()

    def _w(self, sql: str, args: tuple = ()) -> None:
        with self.store._lock, self.store.conn:
            self.store.conn.execute(sql, args)

    # ---- observations ------------------------------------------------------------------
    def observe(self, text: str, *, kind: str = "message", channel: str = "cli",
                source: str = "") -> str | None:
        """Log something Learner may learn from. Returns its id, or None if it was refused
        (screen text, or empty after redacting secrets)."""
        if channel in NEVER_LEARN_CHANNELS:
            return None
        limit = self.config.read_excerpt_chars if kind == "read" else 8000
        clean = redact(text.strip())[:limit]
        if not clean.strip() or clean.strip() == "[redacted]":
            return None
        obs_id = new_id("obs")
        self._w("INSERT INTO observations VALUES (?, ?, ?, ?, ?, ?, NULL)",
                (obs_id, kind, channel, source[:500], clean, _ts()))
        return obs_id

    def pending(self, limit: int | None = None) -> list[Observation]:
        rows = self._q("SELECT obs_id, kind, channel, source, text, created_at FROM "
                       "observations WHERE learned_at IS NULL ORDER BY created_at LIMIT ?",
                       (limit or self.config.learn_batch_max,))
        return [Observation(**dict(r)) for r in rows]

    def pending_count(self) -> int:
        return self._q("SELECT COUNT(*) AS n FROM observations WHERE learned_at IS NULL")[0]["n"]

    def mark_learned(self, obs_ids: list[str]) -> None:
        now = _ts()
        for oid in obs_ids:
            self._w("UPDATE observations SET learned_at=? WHERE obs_id=?", (now, oid))

    # ---- facts -------------------------------------------------------------------------
    def save(self, fact: Fact, action: str, reason: str = "") -> Fact:
        if has_secret(fact.text):
            raise MemoryError("That looks like a secret; Ezra never stores secrets")
        with self.store._lock, self.store.conn:
            self.store.conn.execute(
                """INSERT INTO memory_facts VALUES (?, ?, ?, ?)
                   ON CONFLICT(fact_id) DO UPDATE SET status=excluded.status,
                     updated_at=excluded.updated_at, record=excluded.record""",
                (fact.fact_id, fact.status, fact.updated_at.isoformat(), fact.model_dump_json()))
            self.store.conn.execute(
                "INSERT INTO memory_fact_history (fact_id, version, action, reason, created_at, "
                "record) VALUES (?, ?, ?, ?, ?, ?)",
                (fact.fact_id, fact.version, action, reason[:500], _ts(),
                 fact.model_dump_json()))
        return fact

    def get(self, fact_id: str) -> Fact | None:
        rows = self._q("SELECT record FROM memory_facts WHERE fact_id=?", (fact_id,))
        return Fact.model_validate_json(rows[0]["record"]) if rows else None

    def facts(self, include_retired: bool = False) -> list[Fact]:
        sql = "SELECT record FROM memory_facts"
        if not include_retired:
            sql += " WHERE status='active'"
        out = [Fact.model_validate_json(r["record"]) for r in self._q(sql)]
        return sorted(out, key=lambda f: (f.category, f.created_at))

    def history(self, fact_id: str) -> list[dict[str, Any]]:
        rows = self._q("SELECT version, action, reason, created_at, record "
                       "FROM memory_fact_history WHERE fact_id=? ORDER BY id", (fact_id,))
        return [{**dict(r), "text": json.loads(r["record"])["text"]} for r in rows]

    def add(self, text: str, category: Category = Category.FACT, origin: Origin = Origin.SAID,
            evidence: list[str] | None = None, reason: str = "you added it",
            pinned: bool = False) -> Fact:
        fact = self.save(Fact(category=category, text=text.strip()[:400], origin=origin,
                              evidence=evidence or [], pinned=pinned), "add", reason)
        self._enforce_cap()
        self.render()
        return fact

    def update(self, fact_id: str, text: str | None = None, *, reason: str,
               evidence: list[str] | None = None, origin: Origin | None = None,
               pinned: bool | None = None, category: Category | None = None) -> Fact:
        fact = self._active(fact_id)
        changes: dict[str, Any] = {"version": fact.version + 1, "updated_at": utcnow()}
        if text is not None:
            changes["text"] = text.strip()[:400]
        if evidence:
            changes["evidence"] = list(dict.fromkeys(fact.evidence + evidence))[-20:]
        if origin is not None:
            changes["origin"] = origin
        if pinned is not None:
            changes["pinned"] = pinned
        if category is not None:
            changes["category"] = category
        new = self.save(fact.model_copy(update=changes), "update", reason)
        self.render()
        return new

    def retire(self, fact_id: str, reason: str) -> Fact:
        fact = self._active(fact_id)
        new = self.save(fact.model_copy(update={"status": FactStatus.RETIRED,
                                                "version": fact.version + 1,
                                                "updated_at": utcnow()}), "retire", reason)
        self.render()
        return new

    def _active(self, fact_id: str) -> Fact:
        fact = self.get(fact_id)
        if fact is None or fact.status is not FactStatus.ACTIVE:
            raise MemoryError(f"No active memory '{fact_id}'")
        return fact

    def _enforce_cap(self) -> None:
        active = self.facts()
        over = len(active) - self.config.max_facts
        if over <= 0:
            return
        candidates = sorted((f for f in active if f.origin is Origin.INFERRED and not f.pinned),
                            key=lambda f: (f.uses, f.updated_at))
        for f in candidates[:over]:
            self.save(f.model_copy(update={"status": FactStatus.RETIRED,
                                           "version": f.version + 1, "updated_at": utcnow()}),
                      "retire", "memory is full; least-used inferred fact")

    # ---- the readable copy -------------------------------------------------------------
    def render(self) -> Path:
        self.folder.mkdir(parents=True, exist_ok=True)
        lines = ["# What Ezra remembers about you", "",
                 "A view of Learner's memory, rewritten after every change. Change it with",
                 "`ezra memory add | edit | forget | pin`. Said = you told Ezra; inferred = Ezra",
                 "concluded it; imported = brought over from another memory.", ""]
        by_cat: dict[str, list[Fact]] = {}
        for f in self.facts():
            by_cat.setdefault(f.category.value, []).append(f)
        for cat in Category:
            items = by_cat.get(cat.value)
            if not items:
                continue
            lines += [f"## {cat.value.capitalize()}", ""]
            for f in items:
                pin = " 📌" if f.pinned else ""
                lines.append(f"- {f.text} _({f.origin}, v{f.version}, "
                             f"{f.updated_at:%Y-%m-%d}, `{f.fact_id}`)_{pin}")
            lines.append("")
        path = self.folder / "memory.md"
        tmp = path.with_suffix(".tmp")
        tmp.write_text("\n".join(lines))
        tmp.replace(path)
        return path

    # ---- context for prompts -----------------------------------------------------------
    def usable(self) -> list[Fact]:
        need = self.config.inferred_min_evidence
        return [f for f in self.facts()
                if f.origin is not Origin.INFERRED or len(f.evidence) >= need]

    def context_for(self, message: str, token_cap: int | None = None,
                    record_use: bool = True) -> tuple[str, list[str]]:
        """A short prompt block of what's relevant about the user, and the fact ids used.
        Deterministic, no model call. A fact is included when it shares words with the
        message, is pinned, or is a preference (how you like things done applies broadly);
        then the best ones fit the token cap."""
        cap_chars = (self.config.context_token_cap if token_cap is None else token_cap) * 4
        if cap_chars <= 0:
            return "", []
        words = _words(message)
        scored = []
        for f in self.usable():
            overlap = len(words & _words(f.text))
            if not (overlap or f.pinned or f.category is Category.PREFERENCE):
                continue
            score = overlap * 3 + (5 if f.pinned else 0) + \
                (1 if f.category is Category.PREFERENCE else 0) + \
                (1 if f.origin is Origin.SAID else 0)
            scored.append((score, f.updated_at, f))
        scored.sort(key=lambda s: (s[0], s[1]), reverse=True)
        header = "## What Ezra knows about the user (from Learner's memory)\n"
        lines, used, size = [], [], len(header)
        for _, _, f in scored:
            line = f"- {f.text}" + (" (inferred)" if f.origin is Origin.INFERRED else "") + "\n"
            if size + len(line) > cap_chars:
                break
            lines.append(line)
            used.append(f.fact_id)
            size += len(line)
        if not lines:
            return "", []
        if record_use:
            for fid in used:
                f = self.get(fid)
                if f:
                    with self.store._lock, self.store.conn:
                        self.store.conn.execute(
                            "UPDATE memory_facts SET record=? WHERE fact_id=?",
                            (f.model_copy(update={"uses": f.uses + 1}).model_dump_json(), fid))
        return header + "".join(lines), used
