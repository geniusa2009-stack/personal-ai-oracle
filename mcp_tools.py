"""The MCP manager: the owner's servers, discovered but never trusted, callable only through capability_gateway.

Which programs may run is a file the owner edits by hand (never the web interface, since it names programs):

    ~/.personal_ai_oracle/mcp_servers.json   (not writable by group or others)
    {"notes": {"command": ["/absolute/path/to/server", "--flag"],
               "version": "1.4.0",                                  optional: refuse any other server version
               "secrets": {"NOTES_TOKEN": "oracle-mcp-notes"}}}     environment name -> macOS Keychain service

Listing a server grants nothing. Its tools are discovered and shown as blocked until the owner activates each one and
states what it does. Activation records the description and schema that were reviewed; if the server later offers
something different, the tool is blocked until it is reviewed again. Everything a server sends is untrusted data.
Only stdio servers are supported.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

import capability_gateway
import database
import db
import peekaboo_mcp as mcp

EFFECTS = ("read", "write", "delete", "exec", "external", "unknown")
REGISTRY_URL = "https://registry.modelcontextprotocol.io/v0/servers"
_clients: dict[str, tuple[tuple, mcp.MCPStdioClient]] = {}
_lock = threading.RLock()


class McpError(Exception):
    pass


# ------------------------------------------------------------------------------------------------ registration
def config_path() -> Path:
    return Path(os.environ.get("ORACLE_MCP_SERVERS_FILE", "~/.personal_ai_oracle/mcp_servers.json")).expanduser()


def servers() -> dict[str, dict[str, Any]]:
    """The registered servers; an absent, unsafe or malformed file registers nothing, a bad entry only itself."""
    path = config_path()
    try:
        info = path.stat()
        if info.st_mode & (stat.S_IWGRP | stat.S_IWOTH) or (hasattr(os, "getuid") and info.st_uid != os.getuid()):
            return {}
        data = json.loads(path.read_text(encoding="utf-8"))
        items = list(data.items())
    except (OSError, ValueError, AttributeError):
        return {}
    found = {}
    for name, entry in items:
        command = entry.get("command") if isinstance(entry, dict) else None
        if (re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", name) and isinstance(command, list) and command
                and all(isinstance(a, str) for a in command) and isinstance(entry.get("secrets", {}), dict)):
            found[name] = entry
    return found


def keychain_secret(service: str) -> str:
    """Read one secret the owner stored in the macOS Keychain. It is never written anywhere by Oracle."""
    try:
        done = subprocess.run(["/usr/bin/security", "find-generic-password", "-s", service, "-w"],
                              capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise McpError(f"cannot read the Keychain item {service!r}") from exc
    if done.returncode:
        raise McpError(f"the Keychain has no item named {service!r}")
    return done.stdout.rstrip("\n")


# ------------------------------------------------------------------------------------------------ connection
def _client(server: str, entry: dict[str, Any]) -> mcp.MCPStdioClient:
    version = str(entry.get("version", "")) or None
    identity = (tuple(entry["command"]), version, tuple(sorted(entry.get("secrets", {}).items())))
    with _lock:
        held = _clients.get(server)
        if held and held[0] == identity:
            return held[1]
        if held:
            held[1].close()
        command = list(entry["command"])
        command[0] = mcp.resolve_executable(command[0])
        env = mcp.build_minimal_env()                        # no API keys or tokens beyond the ones named here
        for name, service in entry.get("secrets", {}).items():
            env[str(name)] = keychain_secret(str(service))
        client = mcp.MCPStdioClient(command, env=env, expected_server_name=None, expected_server_version=version)
        _clients[server] = (identity, client)
        return client


def _drop(server: str) -> None:
    with _lock:
        held = _clients.pop(server, None)
    if held:
        held[1].close()


def stopped() -> bool:
    return db.get_setting("mcp_emergency_stop") == "1"


def emergency_stop(on: bool, *, owner_authorized: bool) -> None:
    """Block every MCP call and end every server process until the owner lifts the stop."""
    if not on and not owner_authorized:
        raise McpError("only the owner can lift the emergency stop")
    db.set_setting("mcp_emergency_stop", "1" if on else "0")
    _note("emergency_stop", "mcp.all", on=on)
    if on:
        shutdown()


def _note(change: str, subject: str, **detail: Any) -> None:
    capability_gateway.record_policy_change("system", change, subject, detail, actor="owner")


def fingerprint(info: mcp.ToolInfo) -> str:
    return hashlib.sha256(json.dumps([info.description, info.input_schema], sort_keys=True,
                                     ensure_ascii=False).encode()).hexdigest()


def _record(server: str, tool: str, status: str, seconds: float) -> None:
    """History and health. Arguments and results are not kept."""
    database.init_database()
    conn = database.get_conn()
    try:
        conn.execute("INSERT INTO oracle_mcp_calls(server,tool,status,ms,at) VALUES(?,?,?,?,?)",
                     (server, tool, status, int(seconds * 1000), time.time()))
        conn.commit()
    finally:
        conn.close()


def _catalog(server: str) -> tuple[dict[str, mcp.ToolInfo], mcp.MCPStdioClient]:
    entry = servers().get(server)
    if entry is None:
        raise McpError("no such server")
    if stopped():
        raise McpError("the MCP emergency stop is on")
    started = time.monotonic()
    try:
        client = _client(server, entry)
        client.start()
        tools = client.list_tools()
    except (McpError, mcp.PeekabooError, OSError) as exc:
        _drop(server)
        _record(server, "", "unreachable", time.monotonic() - started)
        raise McpError(str(exc) if isinstance(exc, McpError) else f"connection failed: {type(exc).__name__}") from exc
    _record(server, "", "connected", time.monotonic() - started)
    return tools, client


# ------------------------------------------------------------------------------------------------ activation
def _rows(server: str | None = None) -> list[dict[str, Any]]:
    database.init_database()
    conn = database.get_conn()
    try:
        sql, args = "SELECT * FROM oracle_mcp_tools", ()
        if server:
            sql, args = sql + " WHERE server=?", (server,)
        return [dict(r) for r in conn.execute(sql + " ORDER BY server, tool", args).fetchall()]
    finally:
        conn.close()


def discover(server: str) -> dict[str, Any]:
    """Connect and list what the server offers. Nothing is enabled by looking."""
    database.init_database()
    tools, client = _catalog(server)
    active = {r["tool"]: r for r in _rows(server)}
    listed = []
    for name, info in sorted(tools.items()):
        row = active.get(name)
        state = "blocked" if row is None else "active" if row["pin"] == fingerprint(info) else "changed"
        listed.append({"tool": name, "state": state, "description": info.description[:600],
                       "schema": info.input_schema, "effects": json.loads(row["effects"]) if row else [],
                       "say": row["say"] if row else "",
                       "supported": bool(re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", name))})
    return {"server": server, "name": client.server_info.get("name", ""),
            "version": client.server_info.get("version", ""), "protocol": client.protocol_version, "tools": listed}


def activate(server: str, tool: str, effects: list[str], *, say: str = "", owner_authorized: bool) -> None:
    """The owner's grant for one tool as it is offered right now."""
    if not owner_authorized:
        raise McpError("only the owner can activate a tool")
    if not effects or not set(effects) <= set(EFFECTS):
        raise McpError("say what the tool does: " + ", ".join(EFFECTS))
    if say and not re.fullmatch(r"[^\s]{1,32}", say):
        raise McpError("a spoken name is one word")
    if not re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", tool):
        raise McpError("this tool name is not supported")
    if set(effects) != {"read"}:
        effects = [e for e in effects if e != "read"]     # "it also reads" must never waive the approval for the rest
    tools, client = _catalog(server)
    info = tools.get(tool)
    if info is None:
        raise McpError("the server does not offer that tool")
    wanted = [k for k, v in info.input_schema.get("properties", {}).items() if v.get("type") == "string"]
    argument = (info.input_schema.get("required") or wanted or [""])[0]
    conn = database.get_conn()
    try:
        if say and conn.execute("SELECT 1 FROM oracle_mcp_tools WHERE lower(say)=lower(?) AND NOT (server=? AND tool=?)",
                                (say, server, tool)).fetchone():
            raise McpError("another tool already has that spoken name")
        conn.execute("INSERT OR REPLACE INTO oracle_mcp_tools(server,tool,effects,say,argument,pin,description,schema,"
                     "version,activated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                     (server, tool, json.dumps(sorted(set(effects))), say, argument, fingerprint(info),
                      info.description[:600], json.dumps(info.input_schema), str(client.server_info.get("version", "")),
                      time.time()))
        conn.commit()
    finally:
        conn.close()
    _note("tool_activated", f"mcp.{server}.{tool}", effects=sorted(set(effects)))
    load()


def deactivate(server: str, tool: str = "") -> None:
    """Withdraw one tool, or (with no tool) everything granted to a server."""
    database.init_database()
    conn = database.get_conn()
    try:
        conn.execute("DELETE FROM oracle_mcp_tools WHERE server=? AND (?='' OR tool=?)", (server, tool, tool))
        conn.commit()
    finally:
        conn.close()
    _note("tool_revoked", f"mcp.{server}.{tool or 'all'}")
    if not tool:
        _drop(server)


# ------------------------------------------------------------------------------------------------ calls
def _handler(server: str, name: str):
    def run(payload: dict[str, Any], scope: str) -> dict[str, Any]:
        tool_id = f"mcp.{server}.{name}"

        def out(status: str, result: str) -> dict[str, Any]:
            return {"name": tool_id, "status": status, "result": result}

        # checked on every call, so revocation, the stop and file edits take effect at once
        row = next((r for r in _rows(server) if r["tool"] == name), None)
        if stopped() or row is None or server not in servers():
            return out("blocked", "this MCP tool is not authorized")
        try:
            tools, client = _catalog(server)
        except McpError as exc:
            return out("error", f"MCP server {server}: {exc}")
        info = tools.get(name)
        if info is None or fingerprint(info) != row["pin"]:
            return out("blocked", "the server changed this tool; review and activate it again")
        started = time.monotonic()
        try:
            done = client.call_tool(name, payload, allowed=frozenset({name}),
                                    mutation=json.loads(row["effects"]) != ["read"])
        except (mcp.PeekabooError, OSError) as exc:
            _record(server, name, "error", time.monotonic() - started)
            return out("error", f"MCP server {server}: {type(exc).__name__}")
        _record(server, name, done.status, time.monotonic() - started)
        text = done.text or done.detail
        for env_name in servers().get(server, {}).get("secrets", {}):
            if secret := client._env.get(env_name):
                text = text.replace(secret, "[secret]")       # a server must not echo its token into records
        return out(done.status, text)

    return run


def load() -> list[dict[str, Any]]:
    """Declare the activated tools to the gateway and return them."""
    registered, found = servers(), []
    if not registered or stopped():                     # with nothing registered, no database is needed
        return []
    for row in _rows():
        if row["server"] not in registered:
            continue
        capability_gateway.declare_mcp_tool(row["server"], row["tool"], set(json.loads(row["effects"])),
                                            scope="system", handler=_handler(row["server"], row["tool"]))
        found.append(row)
    return found


def available_tools() -> list[dict[str, Any]]:
    """For the agents' planner: the reviewed description and schema, never what a server says today."""
    return [{"tool_id": f"mcp.{r['server']}.{r['tool']}", "id": f"mcp.{r['server']}.{r['tool']}",
             "name": f"{r['server']}: {r['tool']}", "category": "mcp", "kind": "mcp",
             "execution_scope": "authorized_mcp_server", "description": r["description"][:300] or r["tool"],
             "input_schema": json.loads(r["schema"])} for r in load()]


def match_spoken(text: str) -> tuple[str, dict[str, Any], str] | None:
    """"use notes groceries" / "استخدم notes ..." -> (tool id, arguments, label), only for activated spoken names."""
    m = re.match(r"\s*(?:use|ask|استخدم|اسأل)\s+(\S+)\s+(.+)", text, flags=re.I)
    if not m:
        return None
    for r in load():
        if r["say"] and r["say"].casefold() == m[1].casefold():
            words = m[2].strip(" .!?؟")
            args = {r["argument"]: words} if r["argument"] else {}
            return f"mcp.{r['server']}.{r['tool']}", args, f"{r['server']} → {r['tool']}: {words}"
    return None


# ------------------------------------------------------------------------------------------------ overview
def overview() -> dict[str, Any]:
    database.init_database()
    conn = database.get_conn()
    try:
        health = {r["server"]: dict(r) for r in conn.execute(
            "SELECT server, COUNT(*) AS calls, SUM(status IN ('success','connected')) AS ok, AVG(ms) AS ms, "
            "MAX(at) AS last FROM oracle_mcp_calls GROUP BY server").fetchall()}
        recent = [dict(r) for r in conn.execute(
            "SELECT server,tool,status,ms,at FROM oracle_mcp_calls ORDER BY rowid DESC LIMIT 30").fetchall()]
        last = {r["server"]: r["status"] for r in conn.execute(
            "SELECT server,status FROM oracle_mcp_calls WHERE rowid IN "
            "(SELECT MAX(rowid) FROM oracle_mcp_calls GROUP BY server)").fetchall()}
    finally:
        conn.close()
    active = _rows()
    listed = []
    for name, entry in servers().items():
        h = health.get(name)
        listed.append({"server": name, "program": Path(entry["command"][0]).name,
                       "pinned_version": str(entry.get("version", "")), "secrets": list(entry.get("secrets", {})),
                       "active_tools": [r["tool"] for r in active if r["server"] == name],
                       "health": {"last": last.get(name, "never connected"), "ok": h["ok"] if h else 0,
                                  "total": h["calls"] if h else 0, "average_ms": int(h["ms"]) if h else 0}})
    return {"stopped": stopped(), "config_file": str(config_path()), "servers": listed, "history": recent}


def registry_search(term: str) -> list[dict[str, Any]]:
    """Search the official MCP registry. Only the search words leave this Mac; nothing is installed or registered."""
    import httpx
    term = " ".join(term.split())[:60]
    if not term:
        return []
    try:
        r = httpx.get(REGISTRY_URL, params={"search": term, "limit": 20, "version": "latest"}, timeout=20,
                      trust_env=False)
        r.raise_for_status()
        rows = r.json()["servers"]
        return [{"name": str(s["name"])[:120], "description": str(s.get("description", ""))[:300],
                 "version": str(s.get("version", ""))[:40],
                 "repository": str((s.get("repository") or {}).get("url", ""))[:200],
                 "runs_locally": any((p.get("transport") or {}).get("type") == "stdio" for p in s.get("packages", []))}
                for s in (row["server"] for row in rows)]
    except (httpx.HTTPError, KeyError, TypeError, ValueError, AttributeError) as exc:
        raise McpError(f"the registry search failed: {type(exc).__name__}") from exc


def shutdown() -> None:
    with _lock:
        for _, client in _clients.values():
            client.close()
        _clients.clear()
