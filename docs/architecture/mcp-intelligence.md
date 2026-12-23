# Phase 5: MCP Intelligence

Status: **built and tested against a stand-in server.** No real third-party server is registered.

`mcp_tools.py` is the single MCP manager (Peekaboo keeps its own reviewed allowlist and shares the client).

| Requirement | What exists |
|---|---|
| Registration | Owner-edited `~/.personal_ai_oracle/mcp_servers.json` only; it names programs, so the web page cannot write it |
| Discovery, schema inspection, connection test | "Discover tools" in the MCP view; grants nothing |
| Registry | Search of the official registry; only the search words are sent; no install |
| Activation, per-tool permission | Owner states each tool's effects; anything but read-only needs approval at call time, except that the owner's full-access setting waives it for writing, running and sending (never for delete or unknown) |
| Version pinning, compatibility | Optional server version pin; MCP protocol version checked; reviewed description and schema pinned, a change blocks the tool |
| Credentials | macOS Keychain items named in the file, passed as environment variables, redacted from results |
| Health, history | Connection and call status and time; no arguments or results stored |
| Revocation, emergency stop | Per tool or server; the stop ends server processes and blocks all calls |
| Gateway | Every call goes through `capability_gateway` |

Server text is untrusted: it is shown as such, and the agents' planner only sees what the owner reviewed.

Not done: HTTP (remote) servers, OAuth, installing from the registry, sandboxing server processes (an activated
server runs with the owner's file access), and a test with a real third-party server.
