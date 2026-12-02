"""Connections to MCP servers, behind a plain (non-async) interface.

The rest of Ezra is synchronous, while the MCP SDK is async. The hub runs the async side in
a background thread (an anyio "blocking portal") and keeps one live session per server, so
an agent loop can call tools one by one without reconnecting.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from contextlib import AsyncExitStack
from dataclasses import dataclass
from typing import Any

import anyio
from anyio.from_thread import start_blocking_portal
from mcp.client.client import Client
from mcp.server.mcpserver import MCPServer

from ezra.artifact_creator.policy import SEP, McpConfig

MAX_RESULT_CHARS = 30_000


class HubError(Exception):
    pass


@dataclass
class ToolResult:
    text: str
    is_error: bool
    data: Any = None  # parsed JSON when the text is JSON


def _result(raw: Any) -> ToolResult:
    parts = [getattr(c, "text", "") for c in (raw.content or [])
             if getattr(c, "type", "") == "text"]
    text = "\n".join(parts)
    try:
        data = json.loads(text)
    except (ValueError, TypeError):
        data = getattr(raw, "structured_content", None)
    if len(text) > MAX_RESULT_CHARS:
        text = text[:MAX_RESULT_CHARS] + "\n…(cut)"
    return ToolResult(text, bool(raw.is_error), data)


class McpHub:
    """`targets` maps a server name to what Client() accepts: an in-process MCPServer, or a
    zero-argument factory returning a transport (for HTTP servers with auth headers)."""

    def __init__(self, config: McpConfig, targets: dict[str, Any | Callable[[], Any]]):
        self.config = config
        self.targets = targets
        self._portal_cm = None
        self._portal = None
        self._clients: dict[str, Client] = {}
        self._tools: list[dict[str, Any]] = []

    # ---- lifecycle -------------------------------------------------------------------
    # The connections are opened AND closed inside one long-lived task (_serve), because
    # anyio requires a context to be exited by the task that entered it. Tool calls run as
    # separate tasks on the same portal, which is fine for an open session.
    def __enter__(self) -> McpHub:
        self._portal_cm = start_blocking_portal()
        self._portal = self._portal_cm.__enter__()
        self._ready = self._portal.call(anyio.Event)
        self._stop = self._portal.call(anyio.Event)
        self._error: BaseException | None = None
        self._serving = self._portal.start_task_soon(self._serve)
        self._portal.call(self._ready.wait)
        if self._error is not None:
            err = self._error
            self.__exit__(None, None, None)
            raise err
        return self

    def __exit__(self, *exc: Any) -> None:
        if self._portal is not None:
            try:
                self._portal.call(self._stop.set)
                self._serving.result(timeout=30)
            except Exception:  # noqa: BLE001 - closing a dead connection must not mask errors
                pass
        if self._portal_cm is not None:
            self._portal_cm.__exit__(None, None, None)
        self._portal = self._portal_cm = None

    async def _serve(self) -> None:
        try:
            async with AsyncExitStack() as stack:
                try:
                    await self._open(stack)
                except BaseException as e:  # noqa: BLE001 - handed back to __enter__
                    self._error = e
                    return
                finally:
                    self._ready.set()
                await self._stop.wait()
        except Exception:  # noqa: BLE001 - errors while closing are not the caller's problem
            pass

    async def _open(self, stack: AsyncExitStack) -> None:
        for name, target in self.targets.items():
            server = target if isinstance(target, MCPServer) else target()
            try:
                client = await stack.enter_async_context(Client(server))
                listed = await client.list_tools()
            except Exception as e:  # noqa: BLE001 - report which server failed, plainly
                raise HubError(f"Couldn't connect to MCP server '{name}': {e}") from e
            self._clients[name] = client
            for t in listed.tools:
                self._tools.append({
                    "name": f"{name}{SEP}{t.name}",
                    "description": (t.description or "")[:1000],
                    "input_schema": t.input_schema or {"type": "object", "properties": {}},
                })

    # ---- use -------------------------------------------------------------------------
    def tool_definitions(self) -> list[dict[str, Any]]:
        return list(self._tools)

    def has_tool(self, server: str, tool: str) -> bool:
        return any(t["name"] == f"{server}{SEP}{tool}" for t in self._tools)

    def call(self, server: str, tool: str, args: dict[str, Any]) -> ToolResult:
        if self._portal is None:
            raise HubError("The MCP hub isn't open")
        client = self._clients.get(server)
        if client is None or not self.has_tool(server, tool):
            return ToolResult(f"Unknown tool {server}{SEP}{tool}", True)

        async def go():
            return await client.call_tool(tool, args)
        try:
            return _result(self._portal.call(go))
        except Exception as e:  # noqa: BLE001 - a broken call becomes a tool error
            return ToolResult(f"The call failed: {e}", True)
