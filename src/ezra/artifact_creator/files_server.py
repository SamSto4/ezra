"""The "ezra-files" MCP server: your allowed files, exposed as MCP tools.

Any MCP client can use it: Ezra's Artifact Creator, and later other apps on your Mac.
Run it with `ezra mcp files` (stdio). Undo and the access list are not tools on purpose:
they stay with you, so an agent can't widen its own access or erase its tracks.
"""

from __future__ import annotations

import json

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from ezra.artifact_creator.files import FileOpError, FileService

INSTRUCTIONS = (
    "Files on the user's Mac that the user allowed. Call list_allowed first. Paths must be "
    "absolute. Read a file before changing it and pass its sha256 as expected_sha. Prefer "
    "edit_file for small changes. There is no delete."
)

# Which tools change things. Artifact Creator uses this to send writes to Guardian first.
WRITE_TOOLS = frozenset({"write_file", "edit_file", "create_file"})


def build_server(service: FileService) -> MCPServer:
    server = MCPServer("ezra-files", instructions=INSTRUCTIONS)

    def run(fn, *args):
        try:
            return fn(*args)
        except FileOpError as e:
            raise ToolError(str(e)) from None

    @server.tool()
    def list_allowed() -> str:
        """List the files and folders the user allowed, with read or write mode."""
        return json.dumps(service.allowed())

    @server.tool()
    def list_folder(path: str) -> str:
        """List one allowed folder (names, kind, size). Protected entries are hidden."""
        return json.dumps(run(service.list_dir, path))

    @server.tool()
    def read_file(path: str) -> str:
        """Read a text file. Returns JSON with the text and its sha256."""
        text, sha = run(service.read, path)
        return json.dumps({"path": path, "sha256": sha, "text": text})

    @server.tool()
    def write_file(path: str, text: str, expected_sha: str) -> str:
        """Replace a whole existing file. expected_sha is the sha256 from read_file."""
        return json.dumps(run(service.write, path, text, expected_sha).as_dict())

    @server.tool()
    def edit_file(path: str, old_text: str, new_text: str, expected_sha: str) -> str:
        """Replace one exact piece of text that appears exactly once in the file."""
        return json.dumps(run(service.edit, path, old_text, new_text, expected_sha).as_dict())

    @server.tool()
    def create_file(path: str, text: str) -> str:
        """Create a new text file inside an allowed folder. Never overwrites."""
        return json.dumps(run(service.create, path, text).as_dict())

    return server


def serve_stdio() -> None:  # pragma: no cover - exercised by hand / by MCP clients
    from ezra.artifact_creator.access import AccessList
    build_server(FileService(AccessList())).run("stdio")
