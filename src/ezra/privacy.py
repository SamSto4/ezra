"""The send guard: what an agent may not show the model (D-009 spirit: when unsure, don't).

Two checks, both in code and not up to the model:
- `check_call` / `path_reason`: refuse a tool call that names a no-send file, path or Google
  file *before* it runs, so the content is never fetched.
- `clean_result`: drop or withhold results that mention a no-send title word or Google file,
  and blank secrets in everything else before the model sees it.

Results are cleaned as parsed data, not as text: tool results arrive JSON-encoded, where a
line break is the two characters backslash-n, and patterns that look for whole words miss
across it.

Config: config/privacy.yaml (public defaults) merged with .ezra/privacy.yaml (yours, gitignored).
"""

from __future__ import annotations

import fnmatch
import json
import os
import re
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field

from ezra.config import CONFIG_DIR, DATA_DIR
from ezra.learner.privacy import REDACTED, redact

# Values under these keys are identifiers the agent needs for its next call (file ids, hashes).
# They are never rewritten, so a long number in an id can't be mistaken for a card number.
_ID_KEY = re.compile(r"(?i)(^|_)(id|ids|sha|sha256|etag|path|at|before|after)$|Id$")
# Arguments that carry what to write or search for, never where: a slash in them is prose.
_CONTENT_KEY = re.compile(r"(?i)(^|_)(text|content|body|query|description|summary|title|"
                          r"values|note|reason)$")
_PATH_KEY = re.compile(r"(?i)(path|file|folder|dir)")
# A value under one of these keys is a secret whatever it looks like.
_SECRET_KEY = re.compile(r"(?i)^(password|passwd|pwd|passcode|secret|client_secret|"
                         r"api[_-]?key|access_token|refresh_token|private_key)$")
WRITE_BACK_NOTE = ("Don't write blanked spots back: change this file or Doc with an edit of "
                   "the parts you can see, never by rewriting it whole.")


class PrivacyConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: str = "privacy-v1"
    enabled: bool = True
    no_send_names: list[str] = Field(default_factory=list)
    no_send_paths: list[str] = Field(default_factory=list)
    no_send_google_ids: list[str] = Field(default_factory=list)
    no_send_title_words: list[str] = Field(default_factory=list)
    redact_tool_results: bool = True


def private_file() -> Path:
    """Your own list (gitignored). EZRA_PRIVACY_FILE overrides it (tests do)."""
    return Path(os.environ.get("EZRA_PRIVACY_FILE") or DATA_DIR / "privacy.yaml")


def _read(path: Path) -> dict[str, Any]:
    return (yaml.safe_load(path.read_text()) or {}) if path.exists() else {}


def load_privacy_config(config_dir: Path = CONFIG_DIR, private: Path | None = None
                        ) -> PrivacyConfig:
    base, mine = _read(config_dir / "privacy.yaml"), _read(private or private_file())
    merged = dict(base)
    for key in ("no_send_names", "no_send_paths", "no_send_google_ids", "no_send_title_words"):
        merged[key] = list(base.get(key) or []) + list(mine.get(key) or [])
    for key in ("enabled", "redact_tool_results"):  # yours can only turn protection on
        if key in mine:
            merged[key] = bool(base.get(key, True)) or bool(mine[key])
    return PrivacyConfig.model_validate(merged)


def _real(pattern: str) -> str:
    """A path or glob with ~ expanded and symlinks in its existing part resolved, case-folded
    (the Mac's disk ignores case, so `Secret.PEM` must match `*.pem`)."""
    return os.path.realpath(os.path.expanduser(pattern)).casefold()


class SendGuard:
    def __init__(self, config: PrivacyConfig | None = None):
        self.config = config or load_privacy_config()
        self._ids = frozenset(self.config.no_send_google_ids)
        self._words = [w.casefold() for w in self.config.no_send_title_words if w.strip()]

    # -- before a call runs ---------------------------------------------------------------

    def path_reason(self, raw: str | Path) -> str | None:
        """Why this local path must not be read, listed or written; None if it may."""
        if not self.config.enabled:
            return None
        try:
            resolved = os.path.realpath(os.path.expanduser(str(raw)))
        except (OSError, ValueError):
            return "the path can't be resolved"
        folded, name = resolved.casefold(), os.path.basename(resolved).casefold()
        for pattern in self.config.no_send_names:
            if fnmatch.fnmatchcase(name, pattern.casefold()):
                return f"{os.path.basename(resolved)} is on your no-send list ({pattern})"
        for pattern in self.config.no_send_paths:
            full = _real(pattern)
            base = _real(pattern.removesuffix("/**").removesuffix("/*"))
            if folded == base or folded.startswith(base.rstrip("/") + "/") \
                    or fnmatch.fnmatchcase(folded, full) or fnmatch.fnmatchcase(folded, base):
                return f"{resolved} is inside a no-send path ({pattern})"
        return None

    def check_call(self, server: str, tool: str, args: dict[str, Any]) -> str | None:
        """A plain-words reason this call must not run, or None.

        Ids: every string argument is compared, whatever it is called, so a new tool can't
        slip a no-send file past by naming its argument differently. Paths: only arguments
        that say where (not what to write), so prose with a slash in it is never refused."""
        if not self.config.enabled:
            return None
        for key, value in args.items():
            strings = _strings(value)
            if any(s in self._ids for s in strings):
                bad = next(s for s in strings if s in self._ids)
                return f"Google file {bad} is on your no-send list"
            if _CONTENT_KEY.search(str(key)):
                continue
            for s in strings:
                looks_like_path = s.startswith(("/", "~/")) and not any(c.isspace() for c in s)
                if _PATH_KEY.search(str(key)) or looks_like_path:
                    reason = self.path_reason(s)
                    if reason:
                        return reason
        return None

    # -- after a call ran -----------------------------------------------------------------

    def _mentions(self, value: Any) -> str | None:
        text = " ".join(_strings(value)).casefold()
        return next((w for w in self._words if w in text), None)

    def _clean(self, value: Any, counts: dict[str, int], key: str | None = None,
               keep_all: bool = False) -> Any:
        if isinstance(value, dict):
            out = {}
            for k, v in value.items():
                if isinstance(v, str) and v and _SECRET_KEY.match(str(k)):
                    counts["blanked"] += 1
                    out[k] = REDACTED
                else:
                    out[k] = self._clean(v, counts, str(k), keep_all)
            return out
        if isinstance(value, list):
            kept = []
            for item in value:
                if not keep_all and isinstance(item, dict | list) and (
                        self._mentions(item) or any(s in self._ids for s in _strings(item))):
                    counts["withheld"] += 1
                    continue
                kept.append(self._clean(item, counts, key, keep_all))
            return kept
        if isinstance(value, str) and self.config.redact_tool_results \
                and not (key and _ID_KEY.search(key)):
            cleaned = redact(value)
            if cleaned != value:
                counts["blanked"] += cleaned.count(REDACTED)
            return cleaned
        return value

    def clean_result(self, server: str, tool: str, text: str, data: Any = None,
                     write: bool = False) -> tuple[str, str | None, Any]:
        """(text safe to show the model, a note on what changed or None, the cleaned data).
        `data` is the parsed result when the tool returned JSON.

        `write`: the result is the receipt of a change the agent just made. Nothing is left
        out of a receipt (Guardian checks the change against it); secrets in it are still
        blanked."""
        if not self.config.enabled:
            return text, None, data
        if data is None:
            try:
                data = json.loads(text)
            except (ValueError, TypeError):
                data = None
        counts = {"blanked": 0, "withheld": 0}
        if isinstance(data, dict | list):
            cleaned = self._clean(data, counts, keep_all=write)
            word = None if write else self._mentions(cleaned)
            if word or (not write and isinstance(cleaned, dict)
                        and any(s in self._ids for s in _strings(cleaned))):
                return ("[withheld: this result is on your no-send list]",
                        "withheld the whole result", None)
            if not any(counts.values()):
                return text, None, data
            out = json.dumps(cleaned, ensure_ascii=False, default=str)
        else:
            if not write and self._mentions(text):
                return ("[withheld: this result is on your no-send list]",
                        "withheld the whole result", None)
            out = redact(text) if self.config.redact_tool_results else text
            counts["blanked"] = out.count(REDACTED) if out != text else 0
            if not counts["blanked"]:
                return text, None, None
            cleaned = None
        parts = []
        if counts["withheld"]:
            parts.append(f"{counts['withheld']} item(s) left out by your no-send list")
        if counts["blanked"]:
            parts.append(f"{counts['blanked']} secret-looking spot(s) blanked. "
                         + WRITE_BACK_NOTE)
        note = "; ".join(parts)
        return f"{out}\n\n[privacy: {note}]", note, cleaned


def _strings(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [s for v in value.values() for s in _strings(v)]
    if isinstance(value, list | tuple):
        return [s for v in value for s in _strings(v)]
    return []
