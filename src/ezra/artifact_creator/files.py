"""Safe file operations over the access list.

Rules:
- Every path is checked against the access list first (reads need any grant, writes a write grant).
- Before any change, the old file is copied to .ezra/backups/<backup_id>/, so `undo` can restore it.
- Every change returns a receipt (path, hashes before and after, backup id). Guardian Tier 1
  re-checks receipts against the disk (D-007: "does the resource exist? does the hash match?").
- Text files only, up to MAX_BYTES. No delete: deleting is D-009 Level 1 and stays with you.
"""

from __future__ import annotations

import hashlib
import json
import shutil
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path

from ezra.artifact_creator.access import AccessError, AccessList
from ezra.config import DATA_DIR
from ezra.contracts import new_id

BACKUP_DIR = DATA_DIR / "backups"
MAX_BYTES = 1_000_000
MAX_LIST = 500


class FileOpError(Exception):
    """A file operation was refused or failed (the message says why, in plain words)."""


@dataclass(frozen=True)
class Receipt:
    action: str               # "write" | "edit" | "create" | "undo"
    path: str
    sha_before: str | None    # None when the file didn't exist
    sha_after: str
    bytes_after: int
    backup_id: str | None     # None for create (nothing to back up)
    at: str

    def as_dict(self) -> dict:
        return asdict(self)


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _read_text(path: Path) -> str:
    if not path.is_file():
        raise FileOpError(f"{path} is not a file")
    size = path.stat().st_size
    if size > MAX_BYTES:
        raise FileOpError(f"{path} is {size:,} bytes; the limit is {MAX_BYTES:,}")
    data = path.read_bytes()
    if b"\x00" in data[:8192]:
        raise FileOpError(f"{path} looks like a binary file; only text files are supported")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        raise FileOpError(f"{path} isn't UTF-8 text") from None


class FileService:
    def __init__(self, access: AccessList, backup_dir: Path | str = BACKUP_DIR):
        self.access = access
        self.backup_dir = Path(backup_dir)

    def _check(self, path: str, write: bool = False) -> Path:
        try:
            return self.access.check(path, write=write)
        except AccessError as e:
            raise FileOpError(str(e)) from None

    # ---- reading ---------------------------------------------------------------------
    def allowed(self) -> list[dict]:
        return [{"path": str(g.path), "mode": g.mode.value,
                 "kind": "folder" if g.is_dir else "file"} for g in self.access.grants()]

    def list_dir(self, path: str) -> list[dict]:
        folder = self._check(path)
        if not folder.is_dir():
            raise FileOpError(f"{folder} is not a folder")
        out = []
        for child in sorted(folder.iterdir(), key=lambda c: c.name.casefold()):
            try:
                self.access.check(str(child))
            except AccessError:
                continue  # hide protected entries (e.g. .git, .env)
            out.append({"name": child.name, "kind": "folder" if child.is_dir() else "file",
                        "bytes": child.stat().st_size if child.is_file() else None})
            if len(out) >= MAX_LIST:
                break
        return out

    def read(self, path: str) -> tuple[str, str]:
        """Return (text, sha256). Pass the sha back to write/edit to avoid overwriting changes."""
        target = self._check(path)
        text = _read_text(target)
        return text, sha256_text(text)

    # ---- changing --------------------------------------------------------------------
    def _backup(self, target: Path) -> str:
        backup_id = new_id("bak")
        folder = self.backup_dir / backup_id
        folder.mkdir(parents=True, exist_ok=False)
        shutil.copy2(target, folder / "content")
        (folder / "meta.json").write_text(json.dumps({"path": str(target), "at": _now()}))
        return backup_id

    def _replace(self, target: Path, text: str, action: str,
                 expected_sha: str | None) -> Receipt:
        old = _read_text(target)
        sha_before = sha256_text(old)
        if expected_sha is not None and expected_sha != sha_before:
            raise FileOpError(f"{target} changed since it was read; read it again first")
        if len(text.encode("utf-8")) > MAX_BYTES:
            raise FileOpError(f"New content is over {MAX_BYTES:,} bytes")
        backup_id = self._backup(target)
        tmp = target.with_name(f".{target.name}.ezra-tmp")
        tmp.write_text(text, encoding="utf-8")
        shutil.copymode(target, tmp)
        tmp.replace(target)
        return Receipt(action, str(target), sha_before, sha256_text(text),
                       len(text.encode("utf-8")), backup_id, _now())

    def write(self, path: str, text: str, expected_sha: str | None = None) -> Receipt:
        """Replace a whole existing file (backed up first)."""
        target = self._check(path, write=True)
        if not target.exists():
            raise FileOpError(f"{target} doesn't exist; use create for new files")
        return self._replace(target, text, "write", expected_sha)

    def edit(self, path: str, old: str, new: str, expected_sha: str | None = None) -> Receipt:
        """Replace one exact, unique piece of text in a file (backed up first)."""
        target = self._check(path, write=True)
        current = _read_text(target)
        count = current.count(old) if old else 0
        if count != 1:
            raise FileOpError(f"The text to replace was found {count} times in {target}; "
                              "it must appear exactly once")
        return self._replace(target, current.replace(old, new, 1), "edit", expected_sha)

    def create(self, path: str, text: str) -> Receipt:
        """Create a new file. Refuses to overwrite; its folder must already exist."""
        p = Path(path).expanduser()
        if p.exists():
            raise FileOpError(f"{p} already exists; use write or edit")
        if not p.parent.is_dir():
            raise FileOpError(f"Folder {p.parent} doesn't exist")
        target = self._check(str(p.parent.resolve() / p.name), write=True)
        if len(text.encode("utf-8")) > MAX_BYTES:
            raise FileOpError(f"Content is over {MAX_BYTES:,} bytes")
        with target.open("x", encoding="utf-8") as f:
            f.write(text)
        return Receipt("create", str(target), None, sha256_text(text),
                       len(text.encode("utf-8")), None, _now())

    # ---- undo (yours, not the model's) -----------------------------------------------
    def backups(self) -> list[dict]:
        if not self.backup_dir.exists():
            return []
        out = []
        for folder in self.backup_dir.iterdir():
            meta = folder / "meta.json"
            if meta.exists():
                out.append({"backup_id": folder.name, **json.loads(meta.read_text())})
        return sorted(out, key=lambda b: b["at"], reverse=True)

    def undo(self, backup_id: str) -> Receipt:
        """Put a file back the way it was before the change that made this backup."""
        folder = self.backup_dir / backup_id
        if not backup_id.startswith("bak_") or not (folder / "meta.json").exists():
            raise FileOpError(f"No backup called {backup_id}")
        target = Path(json.loads((folder / "meta.json").read_text())["path"])
        self._check(str(target), write=True)  # the grant may have been removed since
        old = (folder / "content").read_text(encoding="utf-8")
        if target.exists():
            return self._replace(target, old, "undo", None)
        target.write_text(old, encoding="utf-8")
        return Receipt("undo", str(target), None, sha256_text(old),
                       len(old.encode("utf-8")), None, _now())

    def verify(self, receipt: dict) -> list[str]:
        """Guardian Tier 1: does the disk match the receipt? Returns problems (empty = verified)."""
        path = Path(receipt["path"])
        if not path.is_file():
            return [f"{path} does not exist"]
        try:
            actual = sha256_text(_read_text(path))
        except FileOpError as e:
            return [str(e)]
        problems = []
        if actual != receipt["sha_after"]:
            problems.append(f"{path} doesn't match the receipt (changed afterwards?)")
        backup_id = receipt.get("backup_id")
        if receipt["action"] in {"write", "edit"} and (
                not backup_id or not (self.backup_dir / backup_id / "content").exists()):
            problems.append(f"The backup for the change to {path} is missing")
        return problems
