"""Which MCP tools look, change, or need your yes (config/mcp.yaml)."""

from __future__ import annotations

from enum import StrEnum
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field

from ezra.config import CONFIG_DIR

SEP = "__"  # model-facing tool name = "<server>__<tool>"


class ActionClass(StrEnum):
    READ = "read"
    WRITE = "write"
    ASK = "ask"


class ToolRule(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)
    cls: ActionClass = Field(alias="class")
    ask_if: list[str] = Field(default_factory=list)


class VerifySpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tool: str
    id_arg: str
    id_keys: list[str]
    expect_gone: bool = False  # for deletes: verified when the thing is gone or cancelled


class ServerConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["builtin", "http"]
    url: str | None = None
    auth: Literal["google"] | None = None
    enabled: bool = True
    tools: dict[str, ToolRule] = Field(default_factory=dict)
    # "files" (disk check), one spec for every write tool, or a spec per write tool
    verify: Literal["files"] | VerifySpec | dict[str, VerifySpec] | None = None


class McpConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: str
    servers: dict[str, ServerConfig]

    def enabled(self) -> dict[str, ServerConfig]:
        return {n: s for n, s in self.servers.items() if s.enabled}

    def with_google(self, connected: bool) -> McpConfig:
        """Once you've signed in (`ezra google connect`), the Google servers are on without
        editing this file; `ezra google disconnect` turns them off again. A server you
        switched on by hand stays on either way."""
        if not connected:
            return self
        servers = {n: (s.model_copy(update={"enabled": True})
                       if (n == "google" or s.auth == "google") and s.kind == "builtin"
                       else s) for n, s in self.servers.items()}
        return self.model_copy(update={"servers": servers})

    def classify(self, server: str, tool: str, args: dict[str, Any]) -> ActionClass:
        """Unknown servers or tools are ASK (D-009: when unsure, the higher level)."""
        cfg = self.servers.get(server)
        rule = cfg.tools.get(tool) if cfg else None
        if rule is None:
            return ActionClass.ASK
        if rule.cls is not ActionClass.ASK and any(args.get(a) for a in rule.ask_if):
            return ActionClass.ASK
        return rule.cls


def _normalize(raw: dict) -> dict:
    for server in raw.get("servers", {}).values():
        tools = server.get("tools") or {}
        server["tools"] = {k: ({"class": v} if isinstance(v, str) else v) for k, v in tools.items()}
    return raw


def load_mcp_config(config_dir: Path = CONFIG_DIR) -> McpConfig:
    raw = yaml.safe_load((config_dir / "mcp.yaml").read_text()) or {}
    return McpConfig.model_validate(_normalize(raw))


def split_name(name: str) -> tuple[str, str]:
    server, _, tool = name.partition(SEP)
    return server, tool
