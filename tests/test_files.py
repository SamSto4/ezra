"""Artifact Creator files: access list, safe file operations, the ezra-files MCP server."""

import json
import os

import anyio
import pytest
from mcp.client.client import Client

from ezra import cli, core
from ezra.artifact_creator.access import AccessError, AccessList, Grant, Mode
from ezra.artifact_creator.files import FileOpError, FileService, sha256_text
from ezra.artifact_creator.files_server import WRITE_TOOLS, build_server


@pytest.fixture
def home(tmp_path):
    """A fake Mac: Ezra's own folder, a notes folder, a private folder."""
    ezra = tmp_path / "ezra"
    (ezra / "config").mkdir(parents=True)
    (ezra / "config" / "rubric.yaml").write_text("gates: {}\n")
    notes = tmp_path / "notes"
    notes.mkdir()
    (notes / "todo.md").write_text("# Todo\n- buy milk\n")
    (notes / ".env").write_text("SECRET=1\n")
    (notes / ".git").mkdir()
    private = tmp_path / "private"
    private.mkdir()
    (private / "diary.md").write_text("secret\n")
    return tmp_path


@pytest.fixture
def access(home):
    return AccessList(home / "data" / "access.yaml", ezra_roots=(home / "ezra", home / "data"))


@pytest.fixture
def files(access, home):
    access.add(home / "notes")
    return FileService(access, backup_dir=home / "data" / "backups")


# ---- access list ----------------------------------------------------------------------

def test_nothing_is_allowed_by_default(access, home):
    with pytest.raises(AccessError, match="not on your access list"):
        access.check(str(home / "notes" / "todo.md"))


def test_grants_persist_and_cover_children(access, home):
    access.add(home / "notes", Mode.READ)
    again = AccessList(access.path, ezra_roots=access.ezra_roots)
    assert again.check(str(home / "notes" / "todo.md")) == (home / "notes" / "todo.md").resolve()
    with pytest.raises(AccessError, match="read-only"):
        again.check(str(home / "notes" / "todo.md"), write=True)


def test_single_file_grant_does_not_cover_siblings(access, home):
    access.add(home / "private" / "diary.md")
    access.check(str(home / "private" / "diary.md"))
    (home / "private" / "other.md").write_text("x")
    with pytest.raises(AccessError):
        access.check(str(home / "private" / "other.md"))


def test_prefix_lookalike_folder_is_not_covered(access, home):
    access.add(home / "notes")
    (home / "notes-old").mkdir()
    (home / "notes-old" / "a.md").write_text("x")
    with pytest.raises(AccessError):
        access.check(str(home / "notes-old" / "a.md"))


def test_case_differences_are_the_same_path(access, home):
    access.add(home / "notes")
    upper = str(home / "NOTES" / "todo.md")
    # On case-sensitive Linux the file doesn't exist under that name, but the rule still applies.
    assert access.check(upper, write=True)


def test_ezra_own_files_can_never_be_allowed(access, home):
    with pytest.raises(AccessError, match="Ezra's own"):
        access.add(home / "ezra" / "config")
    with pytest.raises(AccessError, match="Ezra's own"):
        access.add(home)  # a folder that holds Ezra
    access._grants.append(Grant(home.resolve(), Mode.WRITE, True, "t"))  # hand-edited file
    with pytest.raises(AccessError, match="Ezra's own"):
        access.check(str(home / "ezra" / "config" / "rubric.yaml"))


def test_secrets_and_git_are_protected_inside_allowed_folders(access, home):
    access.add(home / "notes")
    for name in (".env", ".git", "server.pem"):
        with pytest.raises(AccessError, match="protected|secrets"):
            access.check(str(home / "notes" / name))


def test_symlink_out_of_allowed_folder_is_refused(access, home):
    access.add(home / "notes")
    os.symlink(home / "private" / "diary.md", home / "notes" / "link.md")
    with pytest.raises(AccessError, match="not on your access list"):
        access.check(str(home / "notes" / "link.md"))


def test_relative_paths_are_refused(access, home):
    access.add(home / "notes")
    with pytest.raises(AccessError, match="full path"):
        access.check("notes/todo.md")


def test_remove(access, home):
    access.add(home / "notes")
    assert access.remove(home / "notes") is True
    assert access.remove(home / "notes") is False
    with pytest.raises(AccessError):
        access.check(str(home / "notes" / "todo.md"))


# ---- file operations ------------------------------------------------------------------

def test_read_returns_text_and_hash(files, home):
    text, sha = files.read(str(home / "notes" / "todo.md"))
    assert text.startswith("# Todo") and sha == sha256_text(text)


def test_list_hides_protected_entries(files, home):
    names = [e["name"] for e in files.list_dir(str(home / "notes"))]
    assert names == ["todo.md"]


def test_edit_backs_up_and_undo_restores(files, home):
    path = str(home / "notes" / "todo.md")
    _, sha = files.read(path)
    r = files.edit(path, "- buy milk", "- buy oat milk", expected_sha=sha)
    assert (home / "notes" / "todo.md").read_text() == "# Todo\n- buy oat milk\n"
    assert r.backup_id and r.sha_before == sha and files.verify(r.as_dict()) == []
    files.undo(r.backup_id)
    assert (home / "notes" / "todo.md").read_text() == "# Todo\n- buy milk\n"
    assert {b["backup_id"] for b in files.backups()} >= {r.backup_id}


def test_stale_hash_refuses_to_overwrite(files, home):
    path = str(home / "notes" / "todo.md")
    _, sha = files.read(path)
    (home / "notes" / "todo.md").write_text("changed by you\n")
    with pytest.raises(FileOpError, match="changed since it was read"):
        files.write(path, "new", expected_sha=sha)
    assert (home / "notes" / "todo.md").read_text() == "changed by you\n"


def test_edit_needs_exactly_one_match(files, home):
    with pytest.raises(FileOpError, match="found 0 times"):
        files.edit(str(home / "notes" / "todo.md"), "nope", "x")


def test_create_never_overwrites(files, home):
    r = files.create(str(home / "notes" / "new.md"), "hello")
    assert r.backup_id is None and files.verify(r.as_dict()) == []
    with pytest.raises(FileOpError, match="already exists"):
        files.create(str(home / "notes" / "new.md"), "again")


def test_writes_outside_the_list_are_refused(files, home):
    with pytest.raises(FileOpError, match="not on your access list"):
        files.write(str(home / "private" / "diary.md"), "x")
    with pytest.raises(FileOpError, match="not on your access list"):
        files.create(str(home / "private" / "new.md"), "x")


def test_binary_files_are_refused(files, home):
    (home / "notes" / "img.png").write_bytes(b"\x89PNG\x00\x00")
    with pytest.raises(FileOpError, match="binary"):
        files.read(str(home / "notes" / "img.png"))


def test_verify_catches_later_changes(files, home):
    path = str(home / "notes" / "todo.md")
    r = files.write(path, "v2\n")
    (home / "notes" / "todo.md").write_text("tampered\n")
    assert "doesn't match the receipt" in files.verify(r.as_dict())[0]


# ---- MCP server -----------------------------------------------------------------------

def _call(server, name, args=None):
    async def go():
        async with Client(server) as c:
            if name is None:
                return await c.list_tools()
            return await c.call_tool(name, args or {})
    return anyio.run(go)


def test_mcp_server_lists_tools_without_delete_or_undo(files):
    names = {t.name for t in _call(build_server(files), None).tools}
    assert names == {"list_allowed", "list_folder", "read_file", "write_file", "edit_file",
                     "create_file"}
    assert WRITE_TOOLS <= names


def test_mcp_read_then_edit_round_trip(files, home):
    server = build_server(files)
    path = str(home / "notes" / "todo.md")
    read = json.loads(_call(server, "read_file", {"path": path}).content[0].text)
    res = _call(server, "edit_file", {"path": path, "old_text": "milk", "new_text": "tea",
                                      "expected_sha": read["sha256"]})
    receipt = json.loads(res.content[0].text)
    assert not res.is_error and receipt["action"] == "edit"
    assert (home / "notes" / "todo.md").read_text() == "# Todo\n- buy tea\n"


def test_mcp_errors_are_plain_and_flagged(files, home):
    res = _call(build_server(files), "read_file", {"path": str(home / "private" / "diary.md")})
    assert res.is_error and "not on your access list" in res.content[0].text


# ---- CLI ------------------------------------------------------------------------------

def test_cli_access_and_undo(files, home, monkeypatch, capsys):
    monkeypatch.setattr(core, "open_files", lambda: files)
    assert cli.main(["access", "add", str(home / "private"), "--read-only"]) == cli.EXIT_OK
    assert cli.main(["access"]) == cli.EXIT_OK
    out = capsys.readouterr().out
    assert "read " in out and str((home / "private").resolve()) in out
    r = files.write(str(home / "notes" / "todo.md"), "v2\n")
    assert cli.main(["files"]) == cli.EXIT_OK and r.backup_id in capsys.readouterr().out
    assert cli.main(["files", "undo", r.backup_id]) == cli.EXIT_OK
    assert (home / "notes" / "todo.md").read_text().startswith("# Todo")
    assert cli.main(["access", "add", str(home / "ezra")]) == cli.EXIT_ERROR
