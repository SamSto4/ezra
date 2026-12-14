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
import unicodedata
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field

from ezra.artifact_creator.hub import MAX_RESULT_CHARS
from ezra.config import CONFIG_DIR, DATA_DIR
from ezra.learner.privacy import REDACTED, redact

# Values under these keys are identifiers the agent needs for its next call (file ids, hashes,
# file names).
# They are never rewritten, so a long number in an id can't be mistaken for a card number.
_ID_KEY = re.compile(r"(?i)(^|_)(id|ids|sha|sha256|etag|path|name|at|before|after)$|Id$")
# Arguments that carry what to write or search for, never where: a slash in them is prose.
_CONTENT_KEY = re.compile(r"(?i)(^|_)(text|content|body|query|description|summary|title|"
                          r"values|note|reason)$")
_PATH_KEY = re.compile(r"(?i)(path|file|folder|dir)")
# A value under one of these keys is a secret whatever it looks like.
_SECRET_KEY = re.compile(r"(?i)^(password|passwd|pwd|passcode|secret|client_secret|"
                         r"api[_-]?key|access_token|refresh_token|private_key)$")
# Committed templates that only show which settings exist. A default pattern such as .env.*
# never hides them; naming one in your own list still does.
TEMPLATE_NAMES = frozenset({".env.example", ".env.sample", ".env.template", ".env.dist"})
_LIST_KEYS = ("no_send_names", "no_send_paths", "no_send_google_ids", "no_send_title_words")
_FLAG_KEYS = ("enabled", "redact_tool_results")
# A table header (CSV, Sheets) that ends in one of these words marks a column of secrets:
# "Password", "db_password", "API key", but not "Secret Santa".
_LABEL = re.compile(r"(?i)^[\w .-]{0,24}?(?<![a-z])(password|passwd|pwd|passcode|pin|secret|"
                    r"token|api[ _-]?key|private[ _-]?key)s?$")
_VALUE = re.compile(r"[^\s\"'`,;:=(){}\[\]<>]{6,}")
_SKIP_DIRS = frozenset({".git", "node_modules", ".venv", "venv", "__pycache__", ".mypy_cache",
                        ".pytest_cache", ".ruff_cache"})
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


class PrivacyConfigError(ValueError):
    """A privacy settings file that would protect less than it says. Ezra stops rather than
    run with it, so a typo never quietly turns protection off."""


def _read(path: Path) -> dict[str, Any]:
    """One settings file, checked: a mapping of known keys, lists of text, yes/no flags.
    A single entry written without a dash (`no_send_names: taxes.pdf`) counts as a list of one."""
    if not path.exists():
        return {}
    try:
        data = yaml.safe_load(path.read_text()) or {}
    except (OSError, yaml.YAMLError) as e:
        raise PrivacyConfigError(f"{path} can't be read: {e}") from None
    if not isinstance(data, dict):
        raise PrivacyConfigError(f"{path} must be `setting: value` lines")
    unknown = sorted(set(data) - set(PrivacyConfig.model_fields))
    if unknown:
        raise PrivacyConfigError(f"{path}: unknown setting {unknown[0]!r}. The settings are: "
                                 + ", ".join(PrivacyConfig.model_fields))
    out = dict(data)
    for key in _LIST_KEYS:
        value = data.get(key)
        if value is None:
            out[key] = []
            continue
        if isinstance(value, str):
            value = [value]
        if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
            raise PrivacyConfigError(f"{path}: {key} must be a list of text entries")
        out[key] = [v.strip() for v in value if v.strip()]
    for key in _FLAG_KEYS:
        if key in data and not isinstance(data[key], bool):
            raise PrivacyConfigError(f"{path}: {key} must be true or false")
    for name in out["no_send_names"]:
        if "/" in name:
            raise PrivacyConfigError(f"{path}: {name!r} in no_send_names has a slash; "
                                     "put folders and paths under no_send_paths")
    out["no_send_paths"] = [_anchored(p, path) for p in out["no_send_paths"]]
    return out


def _anchored(pattern: str, source: Path) -> str:
    """A no_send_paths entry as an absolute pattern. `~` and `$HOME` are expanded, and
    `**/Private/**` means a folder called Private anywhere. Anything else that isn't absolute is
    refused: it would quietly be read against whatever folder Ezra happened to start in."""
    p = os.path.expanduser(os.path.expandvars(pattern))
    if p.startswith("**/"):
        p = "/" + p
    if not p.startswith("/"):
        raise PrivacyConfigError(f"{source}: no_send_paths entry {pattern!r} isn't a full path. "
                                 "Start it with ~/ or /, or write **/name/** for a folder "
                                 "with that name anywhere")
    return p


def load_privacy_config(config_dir: Path = CONFIG_DIR, private: Path | None = None
                        ) -> PrivacyConfig:
    base, mine = _read(config_dir / "privacy.yaml"), _read(private or private_file())
    merged = dict(base)
    for key in _LIST_KEYS:
        merged[key] = list(base.get(key) or []) + list(mine.get(key) or [])
    for key in _FLAG_KEYS:  # yours can only turn protection on
        if key in mine:
            merged[key] = bool(base.get(key, True)) or bool(mine[key])
    return PrivacyConfig.model_validate(merged)


def _fold(text: str) -> str:
    """For comparing names: one Unicode form (the Mac may store é as e + accent) and one case
    (the Mac's disk ignores case, so `Secret.PEM` must match `*.pem`)."""
    return unicodedata.normalize("NFC", text).casefold()


def _real(pattern: str) -> str:
    """A path or glob with ~ expanded and symlinks in its existing part resolved, folded."""
    return _fold(os.path.realpath(os.path.expanduser(pattern)))


class SendGuard:
    def __init__(self, config: PrivacyConfig | None = None):
        self.config = config or load_privacy_config()
        self._ids = frozenset(i for i in self.config.no_send_google_ids if i.strip())
        self._words = [_fold(w) for w in self.config.no_send_title_words if w.strip()]
        self._names = [_fold(n) for n in self.config.no_send_names]
        self._copies: list[tuple[str, str]] = []
        self._values: dict[str, list[str]] = {}

    def for_copy(self, copy_root: str | Path, original_root: str | Path) -> SendGuard:
        """This guard for a working copy of a project (Code Joe's worktree). A path inside the
        copy is also checked as the same path inside the original, so a rule written for the
        original project (`~/proj/clients/**`) covers the copy too."""
        guard = SendGuard(self.config)
        guard._copies = [*self._copies, (os.path.realpath(copy_root),
                                         os.path.realpath(os.path.expanduser(original_root)))]
        return guard

    # -- before a call runs ---------------------------------------------------------------

    def path_reason(self, raw: str | Path) -> str | None:
        """Why this local path must not be read, listed or written; None if it may."""
        if not self.config.enabled:
            return None
        try:
            resolved = os.path.realpath(os.path.expanduser(str(raw)))
        except (OSError, ValueError):
            return "the path can't be resolved"
        reason = self._reason(resolved)
        for copy, original in self._copies:
            if reason is None and (resolved == copy or resolved.startswith(copy + os.sep)):
                rel = os.path.relpath(resolved, copy)
                reason = self._reason(os.path.normpath(os.path.join(original, rel)))
        return reason

    def _reason(self, resolved: str) -> str | None:
        folded = _fold(resolved)
        parts = [p for p in folded.split("/") if p]
        for pattern, pat in zip(self.config.no_send_names, self._names, strict=True):
            for i, part in enumerate(parts):  # a listed folder name covers what's inside it
                if i == len(parts) - 1 and part in TEMPLATE_NAMES and part != pat:
                    continue
                if part == pat or fnmatch.fnmatchcase(part, pat):
                    return f"{part} is on your no-send list ({pattern})"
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
        if any(REDACTED in s for s in _strings(args)):
            return (f"it would write a blanked spot ({REDACTED}) back. Change only the parts "
                    "you can see, with an edit")
        for key, value in args.items():
            strings = _strings(value)
            bad = self._listed_id(strings)
            if bad:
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

    def _listed_id(self, strings: list[str]) -> str | None:
        """A no-send Google id found anywhere inside these strings: as the whole value, in a
        pasted link, or dressed up as `./<id>`. Google ids are long and random, so finding one
        inside other text is no accident."""
        return next((i for i in self._ids for s in strings if i in s), None)

    # -- after a call ran -----------------------------------------------------------------

    def scrub(self, text: str, root: str | Path | None = None) -> str:
        """Text a tool printed for the model (test failures, lint output): secrets blanked, and
        any value from a no-send file under `root` blanked too, since a failing test can
        print what it read."""
        if not self.config.enabled or not text:
            return text
        out = redact(text) if self.config.redact_tool_results else text
        for value in self._private_values(root) if root else ():
            out = out.replace(value, REDACTED)
        return out

    def _private_values(self, root: str | Path) -> list[str]:
        """Value-like pieces of the no-send files under `root`: runs of 6+ characters that
        have a digit or are 12+ long (passwords, keys, tokens), longest first."""
        if str(root) in self._values:
            return self._values[str(root)]
        found: set[str] = set()
        for folder, dirs, files in os.walk(root):
            dirs[:] = [d for d in dirs if d not in _SKIP_DIRS]
            for name in files:
                path = os.path.join(folder, name)
                if not self.path_reason(path):
                    continue
                try:
                    with open(path, encoding="utf-8", errors="replace") as fh:
                        text = fh.read(200_000)
                except OSError:
                    continue
                found.update(t for t in _VALUE.findall(text)
                             if len(t) >= 12 or any(c.isdigit() for c in t))
        self._values[str(root)] = sorted(found, key=len, reverse=True)
        return self._values[str(root)]

    def _mentions(self, value: Any) -> str | None:
        text = _fold(" ".join(_strings(value)))
        # at the start of a word: "tax" catches "Taxes 2025" but not "syntax"
        return next((w for w in self._words if re.search(r"(?<!\w)" + re.escape(w), text)),
                    None)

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
        if isinstance(value, list) and value and all(isinstance(r, list) for r in value):
            value = _blank_secret_columns(value, counts)
        if isinstance(value, list):
            kept = []
            for item in value:
                if not keep_all and isinstance(item, dict | list) and (
                        self._mentions(item) or self._listed_id(_strings(item))):
                    counts["withheld"] += 1
                    continue
                kept.append(self._clean(item, counts, key, keep_all))
            return kept
        if isinstance(value, str) and self.config.redact_tool_results \
                and not (key and _ID_KEY.search(key)):
            cleaned = _blank_csv(redact(value))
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
                        and self._listed_id(_strings(cleaned))):
                return ("[withheld: this result is on your no-send list]",
                        "withheld the whole result", None)
            if not any(counts.values()):
                return text, None, data
            out = json.dumps(cleaned, ensure_ascii=False, default=str)
        else:
            if not write and self._mentions(text):
                return ("[withheld: this result is on your no-send list]",
                        "withheld the whole result", None)
            out = _blank_csv(redact(text)) if self.config.redact_tool_results else text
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
        if len(out) > MAX_RESULT_CHARS:  # cleaning re-wrote the result: cut it again
            out = out[:MAX_RESULT_CHARS] + "\n…(cut)"
        return f"{out}\n\n[privacy: {note}]", note, cleaned


def _is_label(cell: Any) -> bool:
    return isinstance(cell, str) and bool(_LABEL.match(cell.strip().strip('"').rstrip(":")))


def _blank_secret_columns(rows: list[list[Any]], counts: dict[str, int]) -> list[list[Any]]:
    """Table rows (a Sheet range): blank the column under a Password-style header, and the
    value next to a password-style label in two-column rows."""
    secret_cols = {i for i, c in enumerate(rows[0]) if _is_label(c)}
    out = [list(rows[0])]
    for row in rows[1:]:
        new = list(row)
        cols = set(secret_cols)
        if len(row) == 2 and _is_label(row[0]):
            cols.add(1)
        for i in cols:
            if i < len(new) and isinstance(new[i], str | int | float) and str(new[i]).strip():
                new[i] = REDACTED
                counts["blanked"] += 1
        out.append(new)
    return out


def _blank_csv(text: str) -> str:
    """CSV or tab-separated text whose header row labels a column as passwords: that column
    is blanked in every row."""
    lines = text.split("\n")
    if len(lines) < 2:
        return text
    sep = "\t" if "\t" in lines[0] else "," if "," in lines[0] else None
    if sep is None:
        return text
    width = len(lines[0].split(sep))
    rows = [ln for ln in lines[1:] if ln.strip()]
    if width < 2 or not rows or any(len(ln.split(sep)) != width for ln in rows):
        return text  # not a table: prose with commas in it
    cols = {i for i, c in enumerate(lines[0].split(sep)) if _is_label(c)}
    if not cols:
        return text
    for n in range(1, len(lines)):
        cells = lines[n].split(sep)
        if len(cells) < 2:
            continue
        for i in cols:
            if i < len(cells) and cells[i].strip():
                cells[i] = REDACTED
        lines[n] = sep.join(cells)
    return "\n".join(lines)


def _strings(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [s for v in value.values() for s in _strings(v)]
    if isinstance(value, list | tuple):
        return [s for v in value for s in _strings(v)]
    return []
