"""Ezra's short version of a note, made only when the user presses Summarize.

One small model call (learner.note_summary, about $0.002). Like a chat answer it is Tier 0
(D-021): it restates the user's own words and changes nothing. The summary is saved on the
note with a fingerprint of the text, so the UI can tell when an edit has made it stale.
"""

from __future__ import annotations

from ezra.contracts import Department, ModelInvocation, Note
from ezra.gateway import Gateway
from ezra.planner.notes import fingerprint
from ezra.store import Store

OPERATION = "learner.note_summary"
MAX_CHARS = 240
MAX_INPUT_CHARS = 12_000

SYSTEM = """\
You summarise one of the user's own notes for a list of notes. Write one or two short, plain
sentences (under 200 characters) that say what the note is about and anything it says must
happen, with its day or time. Use only what the note says. No advice, no greeting, no
Markdown, no quotation marks around the whole answer.
"""


class SummaryError(Exception):
    pass


def summarize_note(store: Store, gateway: Gateway, note_id: str) -> tuple[Note, ModelInvocation]:
    note = store.get_note(note_id)
    if note is None:
        raise KeyError(f"No note '{note_id}'")
    body = note.text[:MAX_INPUT_CHARS]
    content = (f"## Title\n{note.title}\n\n" if note.title.strip() else "") + f"## Note\n{body}"
    resp = gateway.call(operation=OPERATION, department=Department.LEARNER, system=SYSTEM,
                        messages=[{"role": "user", "content": content}], max_tokens=400,
                        context=[("note", content)])
    text = " ".join(resp.text.split()).strip().strip('"“”')
    if not text or resp.truncated:
        raise SummaryError("Ezra couldn't write a summary this time. Try again.")
    if len(text) > MAX_CHARS:
        text = text[:MAX_CHARS - 1].rstrip() + "…"
    saved = store.update_note(note_id, summary=text, summary_of=fingerprint(note))
    return saved, resp.invocation
