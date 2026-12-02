"""Bring the notch app's old notes into Ezra's notebook.

The notch app (ex-Clicker) saved notes as one markdown file per local day, named
``yyyy-MM-dd.md``, with one note per line::

    # Ezra notes 2026-11-10

    - 09:41 — call the dentist about Tuesday

This module only reads that format. Writing into the store goes through
``Store.import_notes``, which skips notes that are already there, so an import can run
any number of times (the notch app runs it every time it finds Ezra again).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, time, tzinfo
from pathlib import Path

MAX_IMPORT_TEXT_CHARS = 4000

_FILE_NAME = re.compile(r"^(\d{4})-(\d{2})-(\d{2})\.md$")
# "- 09:41 — text". The notch writes an em dash; accept "-" and "–" too for hand edits.
_LINE = re.compile(r"^\s*[-*]\s+(\d{1,2}):(\d{2})\s+[—–-]\s+(.+?)\s*$")


@dataclass(frozen=True)
class ImportedNote:
    text: str
    saved_at: datetime  # timezone-aware


def local_tz() -> tzinfo:
    tz = datetime.now().astimezone().tzinfo
    assert tz is not None
    return tz


def parse_day_file(file_name: str, contents: str, tz: tzinfo) -> list[ImportedNote]:
    """Every note line in one daily file. Lines that aren't notes (title, blanks) are skipped."""
    m = _FILE_NAME.match(file_name)
    if not m:
        return []
    try:
        day = date(int(m[1]), int(m[2]), int(m[3]))
    except ValueError:
        return []
    out: list[ImportedNote] = []
    for line in contents.splitlines():
        lm = _LINE.match(line)
        if not lm:
            continue
        hour, minute = int(lm[1]), int(lm[2])
        if hour > 23 or minute > 59:
            continue
        text = lm[3].strip()[:MAX_IMPORT_TEXT_CHARS]
        if text:
            out.append(ImportedNote(text, datetime.combine(day, time(hour, minute), tzinfo=tz)))
    return out


def read_folder(folder: Path, tz: tzinfo | None = None) -> list[ImportedNote]:
    """All notes in a notes folder, oldest first. Unreadable files are skipped, never fatal."""
    tz = tz or local_tz()
    notes: list[ImportedNote] = []
    for path in sorted(folder.glob("*.md")):
        if not path.is_file():
            continue
        try:
            contents = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        notes += parse_day_file(path.name, contents, tz)
    return notes
