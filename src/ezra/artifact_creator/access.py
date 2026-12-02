"""The file access list: Ezra may only touch files and folders you added here.

Stored in .ezra/access.yaml (gitignored, stays on your Mac). Every path is resolved
(following symlinks) before it is checked, and comparisons ignore case, like macOS.

Some places are never allowed, even inside an allowed folder:
- Ezra's own code, config and data (so it can't edit Guardian's rules or its own limits)
- .git folders, SSH keys, cloud credentials and .env files
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path

import yaml

from ezra.config import DATA_DIR, PROJECT_ROOT

ACCESS_FILE = DATA_DIR / "access.yaml"

# Folder or file names that are never readable or writable (compared case-insensitively).
BLOCKED_NAMES = frozenset({
    ".git", ".ssh", ".gnupg", ".aws", ".azure", ".kube", ".docker", ".netrc",
    ".env", ".npmrc", ".pypirc", "keychains", ".config/gcloud",
})
BLOCKED_SUFFIXES = (".pem", ".key", ".p12", ".pfx", ".keychain", ".keychain-db")


class AccessError(Exception):
    """The path is not on the access list, or is a protected place."""


class Mode(StrEnum):
    READ = "read"     # read only
    WRITE = "write"   # read, edit and create


@dataclass(frozen=True)
class Grant:
    path: Path
    mode: Mode
    is_dir: bool
    added_at: str

    def covers(self, resolved: Path) -> bool:
        if _fold(resolved) == _fold(self.path):
            return True
        return self.is_dir and _is_under(resolved, self.path)


def _fold(p: Path) -> str:
    return str(p).casefold()


def _is_under(child: Path, parent: Path) -> bool:
    c, p = _fold(child), _fold(parent).rstrip("/")
    return c.startswith(p + "/")


def _protected_reason(resolved: Path, ezra_roots: tuple[Path, ...]) -> str | None:
    for root in ezra_roots:
        if _fold(resolved) == _fold(root) or _is_under(resolved, root) or _is_under(root, resolved):
            return "it is (or holds) Ezra's own code or data"
    parts = [p.casefold() for p in resolved.parts]
    for i, part in enumerate(parts):
        pair = "/".join(parts[i:i + 2])
        if part in BLOCKED_NAMES or pair in BLOCKED_NAMES:
            return f"'{resolved.parts[i]}' is a protected place"
        if part.startswith(".env"):
            return "environment files can hold secrets"
    if resolved.name.casefold().endswith(BLOCKED_SUFFIXES):
        return "key and certificate files are protected"
    return None


class AccessList:
    """Load, change and check the access list."""

    def __init__(self, path: Path | str = ACCESS_FILE,
                 ezra_roots: tuple[Path, ...] | None = None):
        self.path = Path(path)
        roots = ezra_roots if ezra_roots is not None else (PROJECT_ROOT, DATA_DIR)
        self.ezra_roots = tuple(Path(r).resolve() for r in roots)
        self._defaults_applied: list[str] = []
        self._grants = self._load()

    # ---- storage -------------------------------------------------------------------
    def _load(self) -> list[Grant]:
        if not self.path.exists():
            return []
        raw = yaml.safe_load(self.path.read_text()) or {}
        self._defaults_applied = [str(d) for d in raw.get("defaults_applied", [])]
        return [Grant(Path(g["path"]), Mode(g["mode"]), bool(g["is_dir"]), str(g["added_at"]))
                for g in raw.get("grants", [])]

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        data = {"version": 1, "grants": [
            {"path": str(g.path), "mode": g.mode.value, "is_dir": g.is_dir, "added_at": g.added_at}
            for g in self._grants]}
        if self._defaults_applied:
            data["defaults_applied"] = self._defaults_applied
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(yaml.safe_dump(data, sort_keys=False))
        tmp.replace(self.path)

    # ---- changes (only you make these, from the CLI or the app) ----------------------
    def grants(self) -> list[Grant]:
        return list(self._grants)

    def add(self, path: Path | str, mode: Mode = Mode.WRITE) -> Grant:
        p = Path(path).expanduser()
        if not p.exists():
            raise AccessError(f"{p} doesn't exist")
        resolved = p.resolve()
        reason = _protected_reason(resolved, self.ezra_roots)
        if reason:
            raise AccessError(f"Can't allow {resolved}: {reason}")
        grant = Grant(resolved, Mode(mode), resolved.is_dir(),
                      datetime.now(UTC).isoformat(timespec="seconds"))
        self._grants = [g for g in self._grants if _fold(g.path) != _fold(resolved)] + [grant]
        self._save()
        return grant

    def apply_default(self, path: Path | str, mode: Mode = Mode.WRITE) -> Grant | None:
        """Grant a default folder once (creating it if needed), e.g. ~/Ezra/projects.
        Remembered in the file, so if you remove it later it stays removed."""
        p = Path(path).expanduser()
        key = str(p)
        if key in self._defaults_applied:
            return None
        p.mkdir(parents=True, exist_ok=True)
        grant = self.add(p, mode)  # saves, after the same protected-place checks
        self._defaults_applied.append(key)
        self._save()
        return grant

    def remove(self, path: Path | str) -> bool:
        target = _fold(Path(path).expanduser().resolve())
        before = len(self._grants)
        self._grants = [g for g in self._grants if _fold(g.path) != target]
        self._save()
        return len(self._grants) < before

    # ---- checks (every file operation goes through these) ----------------------------
    def check(self, path: Path | str, write: bool = False) -> Path:
        """Return the resolved path if allowed, else raise AccessError."""
        p = Path(path).expanduser()
        if not p.is_absolute():
            raise AccessError(f"Use a full path, not {str(path)!r}")
        resolved = p.resolve()
        reason = _protected_reason(resolved, self.ezra_roots)
        if reason:
            raise AccessError(f"{resolved} is off limits: {reason}")
        covering = [g for g in self._grants if g.covers(resolved)]
        if not covering:
            raise AccessError(f"{resolved} is not on your access list")
        if write and not any(g.mode is Mode.WRITE for g in covering):
            raise AccessError(f"{resolved} is read-only on your access list")
        return resolved
