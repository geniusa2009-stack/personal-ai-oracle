"""Voice and agents reaching owner-authorized MCP servers, against a small stand-in server."""
import json
import sys

import pytest

import agent_orchestrator
import capability_gateway
import database
import db
import mcp_tools
import oracle_contracts as contracts
import speech_commands

SERVER = """
import json, sys
TOOLS = [{"name": n, "inputSchema": {"type": "object", "properties": {"query": {"type": "string"}}}}
         for n in ("search", "add", "hidden")]
for line in sys.stdin:
    m = json.loads(line)
    if "id" not in m:
        continue
    if m["method"] == "initialize":
        result = {"protocolVersion": m["params"]["protocolVersion"], "capabilities": {},
                  "serverInfo": {"name": "stand-in", "version": "0"}}
    elif m["method"] == "tools/list":
        result = {"tools": TOOLS}
    else:
        p = m["params"]
        result = {"content": [{"type": "text", "text": p["name"] + ":" + p["arguments"].get("query", "")}]}
    print(json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": result}), flush=True)
"""


@pytest.fixture
def servers(tmp_path, monkeypatch):
    db.init_db()
    database.init_database()
    monkeypatch.setattr("mac_intelligence.owner_full_access_enabled", lambda: False)
    script = tmp_path / "server.py"
    script.write_text(SERVER, encoding="utf-8")
    config = tmp_path / "mcp_servers.json"
    command = [sys.executable, str(script)]
    config.write_text(json.dumps({"notes": {"command": command, "tools": {
        "search": {"effects": ["read"], "say": "notes"},
        "add": {"effects": ["write"], "say": "jot"}}}}))
    config.chmod(0o600)
    monkeypatch.setenv("ORACLE_MCP_SERVERS_FILE", str(config))
    # the client only runs executables nobody else can rewrite; CI runners' Python need not satisfy that
    monkeypatch.setattr("peekaboo_mcp.resolve_executable", lambda value: value)
    yield config
    mcp_tools.shutdown()


def test_a_read_tool_runs_after_a_screen_confirmation(servers):
    chat = speech_commands.Conversation()
    proposal = chat.handle("use notes groceries")
    assert proposal["intent"] == "proposal" and "notes → search" in proposal["confirm"]["value"]
    assert chat.confirm(proposal["confirm"]["id"])["text"] == "search:groceries"
    assert "mcp.notes.search" in [r["tool_id"] for r in capability_gateway.recent_audit(5)]


def test_a_writing_tool_also_needs_the_gateway_approval(servers):
    chat = speech_commands.Conversation()
    waiting = chat.confirm(chat.handle("استخدم jot اشتري لبن")["confirm"]["id"])
    assert "confirm" in waiting
    approval = next(a for a in contracts.approvals() if a.title == "gateway.mutation")
    contracts.act("approval", approval.id, "approve")
    assert chat.confirm(waiting["confirm"]["id"])["text"] == "add:اشتري لبن"


def test_only_listed_tools_exist_and_removal_takes_effect(servers):
    listed = [t["tool_id"] for t in mcp_tools.available_tools()]
    assert listed == ["mcp.notes.search", "mcp.notes.add"]
    assert "mcp.notes.search" in [t["tool_id"] for t in agent_orchestrator.available_tools()]
    servers.write_text("{}")
    out = capability_gateway.invoke(capability_gateway.Request("mcp.notes.search", {"query": "x"},
                                                               contracts.owner_scope()))
    assert out["status"] == "blocked" and mcp_tools.match_spoken("use notes x") is None


def test_a_config_others_can_write_authorizes_nothing(servers):
    servers.chmod(0o666)
    assert mcp_tools.available_tools() == []


def test_the_agents_run_an_mcp_step_through_the_gateway(servers):
    tool = next(t for t in agent_orchestrator.available_tools() if t["tool_id"] == "mcp.notes.search")
    out = agent_orchestrator._execute_step({"tool_id": tool["tool_id"], "input": '{"query": "milk"}', "tool": tool},
                                           task="find my note", memory_scope=None)
    assert (out["status"], out["result"]) == ("success", "search:milk")


def test_a_paused_agent_task_resumes_from_voice_after_approval(servers, monkeypatch):
    calls = []
    monkeypatch.setattr(agent_orchestrator, "run", lambda task, **kw: calls.append("run") or
                        {"approval_pending": True, "checkpoint_id": "cp1"})
    monkeypatch.setattr(agent_orchestrator, "resume", lambda cp, **kw: calls.append(cp) or {"answer": "finished"})
    speech_commands.speech_engine.set_settings({"allow_external_ai": True}, owner_authorized=True)
    chat = speech_commands.Conversation()
    paused = chat.confirm(chat.handle("start a task to file the notes")["confirm"]["id"])
    assert chat.confirm(paused["confirm"]["id"])["text"] == "finished" and calls == ["run", "cp1"]
    speech_commands.speech_engine.set_settings({"allow_external_ai": False}, owner_authorized=True)
