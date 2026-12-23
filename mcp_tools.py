"""Third-party MCP servers the owner has authorized, callable only through capability_gateway.

Authorization is a file the owner edits by hand (never the web interface, since it names programs to run):

    ~/.personal_ai_oracle/mcp_servers.json   (not writable by group or others)
    {"notes": {"command": ["/absolute/path/to/server", "--flag"],
               "tools": {"search": {"effects": ["read"], "say": "notes", "description": "Search my notes"}}}}

Only the listed tools exist. ``effects`` (read, write, delete, exec, external, unknown) decides what needs approval.
``say`` is an optional spoken name: "use notes <words>" passes the words to the tool's single string argument.
Each server runs with a minimal environment that carries no API keys or tokens.
"""
from __future__ import annotations

import json
import os
import re
import stat
import threading
from pathlib import Path
from typing import Any

import capability_gateway
import peekaboo_mcp as mcp

_clients: dict[str, mcp.MCPStdioClient] = {}
_lock = threading.Lock()


def config_path() -> Path:
    return Path(os.environ.get("ORACLE_MCP_SERVERS_FILE", "~/.personal_ai_oracle/mcp_servers.json")).expanduser()


def _config() -> dict[str, Any]:
    """The authorized servers; an absent, unsafe or malformed file authorizes nothing."""
    path = config_path()
    try:
        info = path.stat()
        if info.st_mode & (stat.S_IWGRP | stat.S_IWOTH) or (hasattr(os, "getuid") and info.st_uid != os.getuid()):
            return {}
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _client(server: str, command: list[str]) -> mcp.MCPStdioClient:
    with _lock:
        client = _clients.get(server)
        if client is None or client._argv != command:
            client = _clients[server] = mcp.MCPStdioClient(command, expected_server_name=None,
                                                           expected_server_version=None)
        return client


def _handler(server: str, name: str):
    def run(payload: dict[str, Any], scope: str) -> dict[str, Any]:
        tool_id = f"mcp.{server}.{name}"
        entry = _config().get(server)                  # read again: removing a server takes effect at once
        try:
            command, spec = list(entry["command"]), entry["tools"][name]
        except (TypeError, KeyError):
            return {"name": tool_id, "status": "blocked", "result": "this MCP tool is no longer authorized"}
        try:
            command[0] = mcp.resolve_executable(command[0])
            out = _client(server, command).call_tool(
                name, payload, allowed=frozenset(entry["tools"]), mutation=set(spec["effects"]) != {"read"})
        except (mcp.PeekabooError, OSError) as exc:
            return {"name": tool_id, "status": "error", "result": f"MCP server {server}: {type(exc).__name__}"}
        return {"name": tool_id, "status": out.status, "result": out.text or out.detail}

    return run


def load() -> list[tuple[str, str, dict[str, Any]]]:
    """Declare the authorized tools to the gateway and return (server, tool, spec) for each."""
    found = []
    for server, entry in _config().items():
        try:
            tools = dict(entry["tools"])
            if not isinstance(entry["command"], list) or not all(isinstance(a, str) for a in entry["command"]):
                continue
            for name, spec in tools.items():
                capability_gateway.declare_mcp_tool(server, name, set(spec["effects"]), scope="system",
                                                    handler=_handler(server, name))
                found.append((server, name, spec))
        except (TypeError, KeyError, ValueError):
            continue                                    # one bad entry never enables anything
    return found


def available_tools() -> list[dict[str, Any]]:
    """For the agents' planner."""
    return [{"tool_id": f"mcp.{server}.{name}", "id": f"mcp.{server}.{name}", "name": f"{server}: {name}",
             "category": "mcp", "kind": "mcp", "execution_scope": "authorized_mcp_server",
             "description": str(spec.get("description", name))[:300],
             "input_schema": spec.get("input_schema") or {"query": "string"}}
            for server, name, spec in load()]


def match_spoken(text: str) -> tuple[str, dict[str, Any], str] | None:
    """"use notes groceries" / "استخدم notes ..." -> (tool id, arguments, label), only for authorized spoken names."""
    m = re.match(r"\s*(?:use|ask|استخدم|اسأل)\s+(\S+)\s+(.+)", text, flags=re.I)
    if not m:
        return None
    for server, name, spec in load():
        if str(spec.get("say", "")).casefold() == m[1].casefold():
            words = m[2].strip(" .!?؟")
            return f"mcp.{server}.{name}", {str(spec.get("argument", "query")): words}, f"{server} → {name}: {words}"
    return None


def shutdown() -> None:
    with _lock:
        for client in _clients.values():
            client.close()
        _clients.clear()
